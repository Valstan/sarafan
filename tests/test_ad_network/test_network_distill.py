"""Тесты обучения сети на правках оператора (modules/ad_network/distill.py)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from database.models import AdNetworkRule, AdNetworkVerdict
from modules.ad_network import distill as distill_mod
from modules.ad_network import rules as rules_mod


async def _seed_correction(db_session, request, *, agent="trash", operator="regular"):
    db_session.add(
        AdNetworkVerdict(
            ad_request_id=request.id,
            outcome=agent,
            reason="так решила машина",
            confidence=80,
            source="agent",
            created_at=datetime.utcnow(),
        )
    )
    db_session.add(
        AdNetworkVerdict(
            ad_request_id=request.id,
            outcome=operator,
            reason="так решил оператор",
            confidence=None,
            source="operator",
            created_at=datetime.utcnow(),
        )
    )
    await db_session.commit()


@pytest.mark.asyncio
async def test_fetch_corrections_pairs_agent_and_operator(db_session, request_row):
    request = request_row()
    db_session.add(request)
    await db_session.commit()
    await _seed_correction(db_session, request)

    corrections = await distill_mod.fetch_corrections(db_session)
    assert len(corrections) == 1
    assert corrections[0]["agent_outcome"] == "trash"
    assert corrections[0]["operator_outcome"] == "regular"
    assert corrections[0]["post_text"]


@pytest.mark.asyncio
async def test_agreement_is_not_a_correction(db_session, request_row):
    """Согласие оператора с машиной правилом не рождает."""
    request = request_row()
    db_session.add(request)
    await db_session.commit()
    await _seed_correction(db_session, request, agent="trash", operator="trash")

    assert await distill_mod.fetch_corrections(db_session) == []


def test_dominant_group_picks_the_most_frequent_pair():
    corrections = [
        {"agent_outcome": "trash", "operator_outcome": "regular"},
        {"agent_outcome": "trash", "operator_outcome": "regular"},
        {"agent_outcome": "hold", "operator_outcome": "trash"},
    ]
    group = distill_mod.dominant_group(corrections)
    assert len(group) == 2
    assert group[0]["operator_outcome"] == "regular"


def test_parse_proposals_rejects_retelling():
    """Правило, пересказывающее конкретный пост, — не обобщение."""
    post = "Куплю диван, отдам заберу сам, звоните по номеру 8-900-000-00-00"
    payload = {
        "proposals": [
            {"rule_text": f"Пост «{post}» — мусор", "rationale": "частный случай"},
            {"rule_text": "Предложения с пристройством животных — мусор", "rationale": "признак"},
        ]
    }
    proposals, rejected = distill_mod.parse_proposals(payload, [{"post_text": post}])
    assert len(proposals) == 1
    assert "животных" in proposals[0]["rule_text"]
    assert rejected  # пересказ отброшен


def test_parse_proposals_needs_proposals_list():
    proposals, rejected = distill_mod.parse_proposals({"proposals": "нет"}, [])
    assert proposals == []
    assert rejected


@pytest.mark.asyncio
async def test_distill_without_material_returns_not_enough(db_session):
    out = await distill_mod.distill(db_session)
    assert out["ok"] is True
    assert out["reason"] == "not-enough-material"
    assert out["proposals"] == []


@pytest.mark.asyncio
async def test_distill_proposes_rule_and_writes_proposed_marker(
    db_session, request_row, tmp_path, monkeypatch
):
    """Новое правило попадает в файл правил — и остаётся на согласовании."""
    path = tmp_path / "learned.md"
    monkeypatch.setenv("AD_NETWORK_LEARNED_RULES_PATH", str(path))

    for i in range(3):
        request = request_row(vk_post_id=300 + i)
        db_session.add(request)
        await db_session.commit()
        await _seed_correction(db_session, request)

    monkeypatch.setattr(
        "modules.classifier.headless.chat",
        lambda **kwargs: {
            "ok": True,
            "content": '{"proposals": [{"rule_text": "Предложения о продаже мебели — мусор", '
            '"rationale": "повторяется"}]}',
        },
    )

    out = await distill_mod.distill(db_session)
    assert out["ok"] is True
    assert out["reason"] == "distilled"
    assert len(out["proposals"]) == 1

    body = path.read_text(encoding="utf-8")
    assert "[proposed]" in body
    assert "мебели" in body

    # В промпт предложенное правило НЕ идёт — до решения человека.
    effective = rules_mod.render_effective_rules(
        base="БАЗА", learned=rules_mod.load_learned_rules(path)
    )
    assert "мебели" not in effective

    rows = (await db_session.execute(_all_rules())).scalars().all()
    assert len(rows) == 1
    assert rows[0].status == rules_mod.STATUS_PROPOSED


def _all_rules():
    from sqlalchemy import select

    return select(AdNetworkRule)


@pytest.mark.asyncio
async def test_approve_rule_flips_marker_and_applies(db_session, tmp_path, monkeypatch):
    """Принятое правило попадает в файл как [approved] и начинает действовать."""
    path = tmp_path / "learned.md"
    monkeypatch.setenv("AD_NETWORK_LEARNED_RULES_PATH", str(path))

    recorded = await distill_mod.record_proposals(
        db_session,
        [{"rule_text": "Предложения о продаже мебели — мусор", "rationale": "повторяется"}],
    )
    assert recorded["recorded"] == 1

    row = (await db_session.execute(_all_rules())).scalars().one()
    assert row.status == rules_mod.STATUS_PROPOSED

    out = await distill_mod.decide_rule(db_session, int(row.id), status=rules_mod.STATUS_APPROVED)
    assert out["ok"] is True
    assert out["file_updated"] is True

    body = path.read_text(encoding="utf-8")
    assert "[approved]" in body

    effective = rules_mod.render_effective_rules(
        base="БАЗА", learned=rules_mod.load_learned_rules(path)
    )
    assert "мебели" in effective


@pytest.mark.asyncio
async def test_record_proposals_dedups(db_session, tmp_path, monkeypatch):
    path = tmp_path / "learned.md"
    monkeypatch.setenv("AD_NETWORK_LEARNED_RULES_PATH", str(path))
    proposal = [{"rule_text": "Предложения о продаже мебели — мусор"}]

    first = await distill_mod.record_proposals(db_session, proposal)
    second = await distill_mod.record_proposals(db_session, proposal)

    assert first["recorded"] == 1
    assert second["recorded"] == 0
    assert second["skipped_existing"] == 1


@pytest.mark.asyncio
async def test_operator_rule_is_approved_immediately(db_session, tmp_path, monkeypatch):
    """Правило руками оператора — сразу в деле и в файле."""
    path = tmp_path / "learned.md"
    monkeypatch.setenv("AD_NETWORK_LEARNED_RULES_PATH", str(path))

    out = await distill_mod.add_operator_rule(db_session, "Заявки от сетевых агентств — hold")
    assert out["ok"] is True

    body = path.read_text(encoding="utf-8")
    assert "[approved]" in body
    effective = rules_mod.render_effective_rules(
        base="БАЗА", learned=rules_mod.load_learned_rules(path)
    )
    assert "агентств" in effective


@pytest.mark.asyncio
async def test_rejected_rule_leaves_prompt(db_session, tmp_path, monkeypatch):
    path = tmp_path / "learned.md"
    monkeypatch.setenv("AD_NETWORK_LEARNED_RULES_PATH", str(path))
    await distill_mod.record_proposals(
        db_session, [{"rule_text": "Предложения о продаже мебели — мусор"}]
    )
    row = (await db_session.execute(_all_rules())).scalars().one()
    await distill_mod.decide_rule(db_session, int(row.id), status=rules_mod.STATUS_REJECTED)

    effective = rules_mod.render_effective_rules(
        base="БАЗА", learned=rules_mod.load_learned_rules(path)
    )
    assert "мебели" not in effective


@pytest.mark.asyncio
async def test_old_corrections_are_not_used(db_session, request_row):
    """Правки старше окна в обобщение не идут."""
    request = request_row()
    db_session.add(request)
    await db_session.commit()
    db_session.add(
        AdNetworkVerdict(
            ad_request_id=request.id,
            outcome="regular",
            source="operator",
            created_at=datetime.utcnow() - timedelta(days=90),
        )
    )
    db_session.add(
        AdNetworkVerdict(
            ad_request_id=request.id,
            outcome="trash",
            source="agent",
            created_at=datetime.utcnow() - timedelta(days=90),
        )
    )
    await db_session.commit()

    assert await distill_mod.fetch_corrections(db_session, days=30) == []
