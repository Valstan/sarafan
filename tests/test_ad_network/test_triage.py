"""Тесты разбора предложек: три исхода, бан, спорные случаи (modules/ad_network/triage.py)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from database.models import AdNetworkVerdict, AdOutreachBlacklist
from modules.ad_network import dialog as dialog_mod
from modules.ad_network import judge as judge_mod
from modules.ad_network import triage as triage_mod


def _judge(outcome: str, reason: str = "причина", confidence: int = 90):
    """Подставной судья: всегда отвечает заданным исходом."""

    async def _fn(text):
        return {"outcome": outcome, "reason": reason, "confidence": confidence}

    return _fn


@pytest.mark.asyncio
async def test_trash_is_rejected_immediately_with_reason(db_session, request_row):
    """Мусор отклоняется сразу, с видимой причиной, без переписки."""
    request = request_row()
    db_session.add(request)
    await db_session.commit()

    stats = await triage_mod.triage_pending(
        db_session, judge_fn=_judge("trash", "объявление о мебели")
    )
    assert stats["trash"] == 1

    await db_session.refresh(request)
    assert request.status == "skipped"
    assert request.ad_network_state == triage_mod.STATE_TRASH
    assert any("объявление о мебели" in r for r in (request.reasons_json or []))

    verdict = (
        (
            await db_session.execute(
                select(AdNetworkVerdict).where(AdNetworkVerdict.ad_request_id == request.id)
            )
        )
        .scalars()
        .one()
    )
    assert verdict.outcome == judge_mod.OUTCOME_TRASH
    assert verdict.reason == "объявление о мебели"
    assert verdict.source == "agent"


@pytest.mark.asyncio
async def test_regular_post_goes_to_general_rules(db_session, request_row):
    """Обычный пост: агент не вмешивается — по общим правилам."""
    request = request_row(text_snapshot="В нашем саду в субботу праздник")
    db_session.add(request)
    await db_session.commit()

    stats = await triage_mod.triage_pending(
        db_session, judge_fn=_judge("regular", "местная новость")
    )
    assert stats["regular"] == 1

    await db_session.refresh(request)
    assert request.status == "new"  # не отклонён
    assert request.ad_network_state == triage_mod.STATE_REGULAR


@pytest.mark.asyncio
async def test_hold_waits_for_human(db_session, request_row):
    """Сомнение: не отклоняем, не публикуем, не пишем автору — ждёт человека."""
    request = request_row()
    db_session.add(request)
    await db_session.commit()

    stats = await triage_mod.triage_pending(db_session, judge_fn=_judge("hold", "похоже на заявку"))
    assert stats["hold"] == 1

    await db_session.refresh(request)
    assert request.status == "new"
    assert request.ad_network_state == triage_mod.STATE_HOLD

    feed = await triage_mod.hold_feed(db_session)
    assert [i["id"] for i in feed] == [request.id]


@pytest.mark.asyncio
async def test_ad_request_starts_dialogue(db_session, request_row, monkeypatch):
    """Рекламная заявка: не публикуем, а берём автора в переписку."""
    request = request_row(text_snapshot="Хочу разместить рекламу у вас")
    db_session.add(request)
    await db_session.commit()

    started = {}

    async def fake_start(session, req, **kwargs):
        started["client_id"] = kwargs.get("client_id")
        req.ad_network_state = dialog_mod.STATE_DIALOGUE
        await session.commit()
        return {"ok": True, "state": dialog_mod.STATE_DIALOGUE}

    monkeypatch.setattr("modules.ad_network.dialog.start_dialogue", fake_start)

    stats = await triage_mod.triage_pending(
        db_session, judge_fn=_judge("ad_request", "просит размещение")
    )
    assert stats["ad_request"] == 1
    assert stats["dialogue_started"] == 1
    assert started["client_id"] is not None

    await db_session.refresh(request)
    assert request.ad_network_state == dialog_mod.STATE_DIALOGUE
    assert request.client_id is not None


@pytest.mark.asyncio
async def test_triage_is_idempotent(db_session, request_row):
    """Повторный прогон не судит уже разобранную заявку (каждая проверка — платный вызов)."""
    request = request_row()
    db_session.add(request)
    await db_session.commit()

    calls = {"n": 0}

    async def counting_judge(text):
        calls["n"] += 1
        return {"outcome": "trash", "reason": "мусор", "confidence": 90}

    await triage_mod.triage_pending(db_session, judge_fn=counting_judge)
    await triage_mod.triage_pending(db_session, judge_fn=counting_judge)
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_banned_author_does_not_reach_judge(db_session, request_row):
    """Автор в бане: его новые предложки до разбора не доходят."""
    request = request_row(author_vk_id=777, signer_id=777, peer_id=777)
    db_session.add(request)
    await db_session.commit()
    db_session.add(
        AdOutreachBlacklist(
            vk_user_id=777,
            reason="мусорщик",
            until=datetime.utcnow() + timedelta(days=3),
        )
    )
    await db_session.commit()

    calls = {"n": 0}

    async def counting_judge(text):
        calls["n"] += 1
        return {"outcome": "trash", "reason": "мусор", "confidence": 90}

    stats = await triage_mod.triage_pending(db_session, judge_fn=counting_judge)
    assert calls["n"] == 0
    assert stats["banned"] == 1

    await db_session.refresh(request)
    assert request.ad_network_state is None  # не разбирали вообще


@pytest.mark.asyncio
async def test_expired_ban_lets_author_through(db_session, request_row):
    """Срок бана истёк — автор снова попадает в разбор."""
    request = request_row(author_vk_id=778, signer_id=778, peer_id=778)
    db_session.add(request)
    await db_session.commit()
    db_session.add(
        AdOutreachBlacklist(
            vk_user_id=778,
            reason="мусорщик",
            until=datetime.utcnow() - timedelta(days=1),
        )
    )
    await db_session.commit()

    stats = await triage_mod.triage_pending(db_session, judge_fn=_judge("regular", "ок"))
    assert stats["banned"] == 0
    assert stats["regular"] == 1


@pytest.mark.asyncio
async def test_repeated_trash_bans_author_for_a_week(db_session, request_row):
    """Три мусорных отклонения от автора — бан на неделю (срок, не навсегда)."""
    for i in range(3):
        db_session.add(
            request_row(vk_post_id=100 + i, author_vk_id=999, signer_id=999, peer_id=999)
        )
    await db_session.commit()

    stats = await triage_mod.triage_pending(db_session, judge_fn=_judge("trash", "мусор"))
    assert stats["trash"] == 3

    ban = await db_session.get(AdOutreachBlacklist, 999)
    assert ban is not None
    assert ban.until is not None
    delta = ban.until - datetime.utcnow()
    assert timedelta(days=6) < delta <= timedelta(days=7)


@pytest.mark.asyncio
async def test_ban_never_touches_the_community(db_session, request_row):
    """Бан — про автора: сообщество, где предложен пост, не банится никогда."""
    for i in range(3):
        db_session.add(
            request_row(
                vk_post_id=200 + i,
                author_vk_id=-555,
                signer_id=None,
                peer_id=-555,
                community_vk_id=-100,
            )
        )
    await db_session.commit()

    await triage_mod.triage_pending(db_session, judge_fn=_judge("trash", "мусор"))

    assert await db_session.get(AdOutreachBlacklist, -100) is None
    assert await db_session.get(AdOutreachBlacklist, -555) is not None


@pytest.mark.asyncio
async def test_triage_skips_terminal_statuses(db_session, request_row):
    """Решение человека (skipped/published) разбор не переигрывает."""
    request = request_row(status="skipped")
    db_session.add(request)
    await db_session.commit()

    calls = {"n": 0}

    async def counting_judge(text):
        calls["n"] += 1
        return {"outcome": "trash", "reason": "мусор", "confidence": 90}

    stats = await triage_mod.triage_pending(db_session, judge_fn=counting_judge)
    assert calls["n"] == 0
    assert stats["checked"] == 0  # до разбора такая заявка не доходит вовсе


@pytest.mark.asyncio
async def test_no_verdict_keeps_request_untouched(db_session, request_row):
    """Движок не ответил — заявка ждёт, а не отклоняется."""
    request = request_row()
    db_session.add(request)
    await db_session.commit()

    async def silent_judge(text):
        return None

    stats = await triage_mod.triage_pending(db_session, judge_fn=silent_judge)
    assert stats["no_verdict"] == 1

    await db_session.refresh(request)
    assert request.ad_network_state is None
    assert request.status == "new"


@pytest.mark.asyncio
async def test_pending_requests_are_oldest_first(db_session, request_row):
    """Backlog важнее свежего: старые предложки идут первыми."""
    old = request_row(vk_post_id=1)
    old.detected_at = datetime.utcnow() - timedelta(days=3)
    new = request_row(vk_post_id=2)
    new.detected_at = datetime.utcnow()
    db_session.add_all([old, new])
    await db_session.commit()

    rows = await triage_mod.pending_requests(db_session)
    assert [r.vk_post_id for r in rows] == [1, 2]


@pytest.mark.asyncio
async def test_hold_feed_shows_one_row_per_request(db_session, request_row):
    """Вердиктов у заявки может быть несколько — в ленте строка одна."""
    request = request_row(ad_network_state=triage_mod.STATE_HOLD)
    db_session.add(request)
    await db_session.commit()
    for outcome in ("trash", "hold"):
        db_session.add(
            AdNetworkVerdict(
                ad_request_id=request.id,
                outcome=outcome,
                reason="причина",
                source="agent" if outcome == "trash" else "operator",
            )
        )
    await db_session.commit()

    feed = await triage_mod.hold_feed(db_session)
    assert len(feed) == 1
    assert feed[0]["verdict"]["outcome"] == "hold"  # последний вердикт


@pytest.mark.asyncio
async def test_triage_stats_counts_states(db_session, request_row):
    db_session.add(request_row(vk_post_id=1, ad_network_state=triage_mod.STATE_HOLD))
    db_session.add(request_row(vk_post_id=2, ad_network_state=triage_mod.STATE_TRASH))
    db_session.add(request_row(vk_post_id=3))
    await db_session.commit()

    stats = await triage_mod.triage_stats(db_session)
    assert stats["by_state"]["hold"] == 1
    assert stats["by_state"]["trash"] == 1
    assert stats["by_state"]["pending"] == 1
    assert stats["total"] == 3
