"""Tests доменного ядра классификатора (источник = свод­ки, ключ = lip)."""

from __future__ import annotations

import pytest

from database.models_extended import CollectedPostAudit
from modules.classifier import service
from modules.classifier.schema import ClassifierVerdict
from tests.test_classifier.conftest import _cand, seed_run


async def _seed_audit(db_session, *, lip, region="mi", decision="kept", reason=None, text="t"):
    db_session.add(
        CollectedPostAudit(
            lip=lip,
            region_code=region,
            post_text=text,
            post_url=f"https://vk.com/wall{lip}",
            has_media=False,
            decision=decision,
            drop_reason=reason,
        )
    )
    await db_session.commit()


# ───────── fetch_pending ─────────


@pytest.mark.asyncio
async def test_pending_flattens_dedups_excludes_classified(db_session):
    # две свод­ки, пост L1 в обеих (дедуп), плюс L2, L3
    await seed_run(db_session, candidates=[_cand("1_10"), _cand("1_20")], days_ago=0)
    await seed_run(db_session, candidates=[_cand("1_10"), _cand("1_30")], days_ago=1)
    # L2 уже классифицирован → исключить
    await service.record_verdicts(
        db_session, [ClassifierVerdict(lip="1_20", theme="t", region_code="mi", text="x")]
    )
    out = await service.fetch_pending(db_session, limit=10)
    lips = {p["lip"] for p in out}
    assert lips == {"1_10", "1_30"}  # 1_20 классифицирован, 1_10 не задублирован


@pytest.mark.asyncio
async def test_pending_region_filter(db_session):
    await seed_run(db_session, region_code="mi", candidates=[_cand("1_10")])
    await seed_run(db_session, region_code="vp", candidates=[_cand("2_10")])
    out = await service.fetch_pending(db_session, region_codes=["mi"], limit=10)
    assert {p["lip"] for p in out} == {"1_10"}
    assert out[0]["region_code"] == "mi"


@pytest.mark.asyncio
async def test_pending_window_excludes_old(db_session):
    await seed_run(db_session, candidates=[_cand("1_10")], days_ago=30)  # вне окна (7 дней)
    out = await service.fetch_pending(db_session, limit=10, days=7)
    assert out == []


# ───────── record_verdicts ─────────


@pytest.mark.asyncio
async def test_record_uses_echo_snapshot(db_session):
    out = await service.record_verdicts(
        db_session,
        [
            ClassifierVerdict(
                lip="1_10",
                theme="novost",
                action="publish",
                region_code="mi",
                text="дождь",
                url="https://vk.com/x",
            )
        ],
    )
    assert out == {"recorded": 1, "skipped_existing": 0, "skipped_missing": 0}
    feed = await service.review_feed(db_session)
    assert feed[0]["lip"] == "1_10"
    assert feed[0]["post_text"] == "дождь"
    assert feed[0]["region_code"] == "mi"


@pytest.mark.asyncio
async def test_record_falls_back_to_svodka_snapshot(db_session):
    # вердикт без эха региона/текста → добираем из свод­ки
    await seed_run(db_session, region_code="mi", candidates=[_cand("1_10", text="из свод­ки")])
    out = await service.record_verdicts(
        db_session, [ClassifierVerdict(lip="1_10", theme="t")], region_codes_fallback=["mi"]
    )
    assert out["recorded"] == 1
    feed = await service.review_feed(db_session)
    assert feed[0]["region_code"] == "mi" and feed[0]["post_text"] == "из свод­ки"


@pytest.mark.asyncio
async def test_record_skips_when_no_region(db_session):
    # нет эха региона и нет в свод­ках → пропуск (region NOT NULL)
    out = await service.record_verdicts(db_session, [ClassifierVerdict(lip="9_99", theme="t")])
    assert out == {"recorded": 0, "skipped_existing": 0, "skipped_missing": 1}


@pytest.mark.asyncio
async def test_record_idempotent(db_session):
    v = ClassifierVerdict(lip="1_10", theme="novost", region_code="mi", text="a")
    await service.record_verdicts(db_session, [v])
    second = await service.record_verdicts(
        db_session, [ClassifierVerdict(lip="1_10", theme="reklama", region_code="mi", text="a")]
    )
    assert second["recorded"] == 0 and second["skipped_existing"] == 1


@pytest.mark.asyncio
async def test_record_headless_feeds_zerne_online(db_session, monkeypatch):
    """Новый вердикт headless сразу уходит в онлайн-обучение ЗЕРНО (после commit)."""
    from modules.classifier.zerne import hook as zerne_hook

    called = {}
    monkeypatch.setattr(
        zerne_hook,
        "learn_from_verdicts",
        lambda samples, **kwargs: called.setdefault("samples", list(samples)),
    )
    out = await service.record_verdicts(
        db_session,
        [
            ClassifierVerdict(
                lip="1_10",
                theme="новости",
                action="publish",
                region_code="mi",
                text="дождь в городе",
            )
        ],
        source="headless",
    )
    assert out["recorded"] == 1
    assert called["samples"] == [
        ("дождь в городе", "publish", "новости", {"region": "mi", "lip": "1_10"})
    ]


# ───────── реакции + agree-rate ─────────


async def _one(db_session, *, theme="novost", action="publish", merge=False):
    v = ClassifierVerdict(
        lip="1_10",
        theme=theme,
        action=action,
        split=merge,
        confidence=70,
        region_code="mi",
        text="t",
    )
    await service.record_verdicts(db_session, [v])
    feed = await service.review_feed(db_session)
    return feed[0]["id"]


@pytest.mark.asyncio
async def test_agree_all_applicable_types(db_session):
    cid = await _one(db_session, merge=True)
    out = await service.agree_all(db_session, cid)
    assert set(out["agreed_types"]) == {"theme", "action", "merge"}
    stats = await service.agree_rate_stats(db_session)
    assert stats["by_type"]["theme"]["agree_rate"] == 1.0
    assert stats["by_type"]["merge"]["agree"] == 1


@pytest.mark.asyncio
async def test_agree_skips_merge_when_no_signal(db_session):
    cid = await _one(db_session, merge=False)
    out = await service.agree_all(db_session, cid)
    assert set(out["agreed_types"]) == {"theme", "action"}
    assert (await service.agree_rate_stats(db_session))["by_type"]["merge"]["total"] == 0


async def _seed_dictionary(db_session, *names):
    from database.models_extended import ClassifierTheme

    for i, n in enumerate(names, 1):
        db_session.add(ClassifierTheme(name=n, position=i))
    await db_session.commit()


@pytest.mark.asyncio
async def test_themes_list_canon_first_and_leftovers(db_session):
    await _seed_dictionary(db_session, "новости", "спорт")
    await service.record_verdicts(
        db_session,
        [
            ClassifierVerdict(lip="1_10", theme="новости", region_code="mi", text="a"),
            ClassifierVerdict(lip="1_20", theme="новости", region_code="mi", text="b"),
            ClassifierVerdict(lip="1_30", theme="novost", region_code="mi", text="c"),
        ],
    )
    themes = await service.themes_list(db_session)
    # канон первым (по position), даже с меньшим счётчиком; остаток novost — canon:false
    assert [(t["theme"], t["count"], t["canon"]) for t in themes] == [
        ("новости", 2, True),
        ("спорт", 0, True),
        ("novost", 1, False),
    ]


@pytest.mark.asyncio
async def test_delete_theme_reassigns_posts_and_corrections(db_session):
    await _seed_dictionary(db_session, "новости")
    await service.record_verdicts(
        db_session,
        [
            ClassifierVerdict(lip="1_10", theme="novost", region_code="mi", text="a"),
            ClassifierVerdict(lip="1_20", theme="novost", region_code="mi", text="b"),
        ],
    )
    feed = await service.review_feed(db_session)
    await service.correct(db_session, feed[0]["id"], verdict_type="theme", operator_value="novost")
    # слить не-каноническую novost в каноническую «новости»
    out = await service.delete_theme(db_session, "novost", "новости")
    assert out["ok"] is True and out["moved"] == 2
    themes = await service.themes_list(db_session)
    assert [(t["theme"], t["count"]) for t in themes] == [("новости", 2)]
    # правка оператора тоже переехала
    from sqlalchemy import select as sa_select

    from database.models_extended import ClassificationCorrection

    vals = (
        (await db_session.execute(sa_select(ClassificationCorrection.operator_value)))
        .scalars()
        .all()
    )
    assert "novost" not in vals and "новости" in vals


@pytest.mark.asyncio
async def test_delete_theme_requires_canonical_target(db_session):
    await _seed_dictionary(db_session, "новости")
    out = await service.delete_theme(db_session, "новости", "нету-такой")
    assert out["ok"] is False and out["error"] == "target_not_in_dictionary"


@pytest.mark.asyncio
async def test_add_theme_dedup(db_session):
    assert (await service.add_theme(db_session, "научпоп"))["ok"] is True
    assert (await service.add_theme(db_session, "научпоп"))["error"] == "exists"
    assert (await service.add_theme(db_session, "  "))["error"] == "empty_name"


@pytest.mark.asyncio
async def test_correction_and_rate(db_session):
    cid = await _one(db_session)
    await service.correct(db_session, cid, verdict_type="theme", operator_value="sport")
    stats = await service.agree_rate_stats(db_session)
    assert stats["by_type"]["theme"] == {"agree": 0, "correct": 1, "total": 1, "agree_rate": 0.0}


@pytest.mark.asyncio
async def test_reaction_last_wins(db_session):
    cid = await _one(db_session)
    await service.correct(db_session, cid, verdict_type="action", operator_value="delete")
    await service.agree_all(db_session, cid)  # перезапишет action на agree
    stats = await service.agree_rate_stats(db_session)
    assert stats["by_type"]["action"]["agree"] == 1
    assert stats["by_type"]["action"]["correct"] == 0


@pytest.mark.asyncio
async def test_correct_unknown_type_rejected(db_session):
    cid = await _one(db_session)
    out = await service.correct(db_session, cid, verdict_type="bogus", operator_value="x")
    assert out["ok"] is False


@pytest.mark.asyncio
async def test_feed_only_unreviewed(db_session):
    cid = await _one(db_session)
    assert len(await service.review_feed(db_session, only_unreviewed=True)) == 1
    await service.agree_all(db_session, cid)
    assert len(await service.review_feed(db_session, only_unreviewed=True)) == 0
    assert len(await service.review_feed(db_session, only_unreviewed=False)) == 1


@pytest.mark.asyncio
async def test_feed_stays_until_finalized(db_session):
    # Правка НЕ убирает пост из ленты (можно внести составной вердикт).
    cid = await _one(db_session)
    await service.correct(db_session, cid, verdict_type="theme", operator_value="sport")
    assert len(await service.review_feed(db_session, only_unreviewed=True)) == 1  # ещё в ленте
    await service.finalize(db_session, cid)
    assert len(await service.review_feed(db_session, only_unreviewed=True)) == 0  # ушёл


@pytest.mark.asyncio
async def test_finalize_auto_agrees_untouched(db_session):
    # Поправили тему; finalize → action получает agree, тема остаётся correct.
    cid = await _one(db_session)
    await service.correct(db_session, cid, verdict_type="theme", operator_value="sport")
    out = await service.finalize(db_session, cid)
    assert out["auto_agreed_types"] == ["action"]  # тема не трогается, merge нет сигнала
    stats = await service.agree_rate_stats(db_session)
    assert stats["by_type"]["theme"]["correct"] == 1
    assert stats["by_type"]["action"]["agree"] == 1


@pytest.mark.asyncio
async def test_fetch_pending_prefers_audit_source(db_session):
    # Аудит сбора (ADR-0004) имеет приоритет над журналом курации и несёт решение фильтра.
    await _seed_audit(
        db_session, lip="1_10", decision="dropped", reason="advertisement", text="продам"
    )
    out = await service.fetch_pending(db_session, region_codes=["mi"], limit=10)
    assert {p["lip"] for p in out} == {"1_10"}
    assert out[0]["decision"] == "dropped"
    assert out[0]["drop_reason"] == "advertisement"


@pytest.mark.asyncio
async def test_fetch_pending_falls_back_to_curation(db_session):
    # Нет аудита → источник = журнал курации (переходный период).
    await seed_run(db_session, region_code="mi", candidates=[_cand("1_10")])
    out = await service.fetch_pending(db_session, region_codes=["mi"], limit=10)
    assert {p["lip"] for p in out} == {"1_10"}


@pytest.mark.asyncio
async def test_review_feed_attaches_filter_decision(db_session):
    await _seed_audit(db_session, lip="1_20", decision="dropped", reason="advertisement", text="x")
    await service.record_verdicts(
        db_session, [ClassifierVerdict(lip="1_20", theme="reklama", region_code="mi", text="x")]
    )
    feed = await service.review_feed(db_session, region_code="mi")
    item = next(i for i in feed if i["lip"] == "1_20")
    assert item["filter_decision"] == "dropped"
    assert item["filter_reason"] == "advertisement"


@pytest.mark.asyncio
async def test_correct_matching_ai_counts_as_agree(db_session):
    # Клик «→ публиковать» на посте, где ИИ уже publish → согласие, не ложная правка.
    cid = await _one(db_session, action="publish")
    out = await service.correct(db_session, cid, verdict_type="action", operator_value="publish")
    assert out["outcome"] == "agree"
    stats = await service.agree_rate_stats(db_session)
    assert stats["by_type"]["action"] == {"agree": 1, "correct": 0, "total": 1, "agree_rate": 1.0}


# ───────── fair regional batch + health (мультирегион 2026-07-16) ─────────


@pytest.mark.asyncio
async def test_pending_grouped_by_region_fair_share(db_session):
    # backlog: 3 поста region A, 3 поста region B, лимит 4 → по 2 каждому,
    # батч блоками по региону (не чересполосица).
    for i in range(3):
        await _seed_audit(db_session, lip=f"1_{i}", region="bal")
        await _seed_audit(db_session, lip=f"2_{i}", region="mi")
    out = await service.fetch_pending(db_session, limit=4)
    regions = [p["region_code"] for p in out]
    assert regions == ["bal", "bal", "mi", "mi"]


@pytest.mark.asyncio
async def test_pending_round_robin_no_starvation(db_session):
    # 10 постов региона-гиганта против 1 поста малого — малый не голодает.
    for i in range(10):
        await _seed_audit(db_session, lip=f"3_{i}", region="tatarstan_obl")
    await _seed_audit(db_session, lip="4_1", region="tuzha")
    out = await service.fetch_pending(db_session, limit=5)
    regions = [p["region_code"] for p in out]
    assert "tuzha" in regions
    assert regions == sorted(regions)  # блоками по региону


# ───────── бестекстовые не занимают батч (замер прода 2026-09-10) ─────────
# Пост без текста headless не судит и вердикта не пишет, поэтому он «свеж» всё
# окно. Будучи kept, он стоит в голове очереди района на каждом прогоне: на
# проде 123–179 мест из 200, а отсеянные посты с текстом не помещались.


@pytest.mark.asyncio
async def test_text_only_textless_do_not_consume_the_limit(db_session):
    # Форма прода: kept без текста впереди, отсеянные с текстом за ними.
    for i in range(3):
        await _seed_audit(db_session, lip=f"6_{i}", decision="kept", text="")
        await _seed_audit(db_session, lip=f"7_{i}", decision="dropped", reason="advertisement")
    out = await service.fetch_pending(db_session, limit=3, text_only=True)
    assert sorted(p["lip"] for p in out) == ["7_0", "7_1", "7_2"]


@pytest.mark.asyncio
async def test_text_only_uses_the_engine_definition_of_text(db_session):
    # Пробелы — не текст ровно так же, как для has_text движка: иначе пост
    # прошёл бы сюда и всё равно был бы пропущен движком, заняв место.
    await _seed_audit(db_session, lip="8_1", text="   \n ")
    await _seed_audit(db_session, lip="8_2", text="новость")
    out = await service.fetch_pending(db_session, limit=10, text_only=True)
    assert [p["lip"] for p in out] == ["8_2"]


@pytest.mark.asyncio
async def test_default_pending_still_offers_textless(db_session):
    # /api/classifier/pending (облачная рутина) смотрела вложения через
    # media-прокси — ей бестекстовые по-прежнему отдаются.
    await _seed_audit(db_session, lip="9_1", text="")
    out = await service.fetch_pending(db_session, limit=10)
    assert [p["lip"] for p in out] == ["9_1"]


@pytest.mark.asyncio
async def test_health_stats_backlog_and_throughput(db_session):
    await _seed_audit(db_session, lip="5_1", region="mi")
    await _seed_audit(db_session, lip="5_2", region="mi")
    await _seed_audit(db_session, lip="5_3", region="vp")
    await service.record_verdicts(
        db_session, [ClassifierVerdict(lip="5_1", theme="t", region_code="mi", text="x")]
    )
    out = await service.health_stats(db_session)
    assert out["collected_in_window"] == 3
    assert out["classified_in_window"] == 1
    assert out["backlog"] == 2
    assert out["backlog_by_region"] == {"mi": 1, "vp": 1}
    assert out["verdicts_24h"] == 1
    assert out["verdicts_24h_by_region"] == {"mi": 1}
    assert out["coverage_pct"] == pytest.approx(33.3, abs=0.1)
    assert out["last_verdict_at"] is not None


@pytest.mark.asyncio
async def test_review_feed_cleaning_follows_queue_order(db_session, monkeypatch):
    for lip, action in (("1_10", "delete"), ("1_20", "publish")):
        await service.record_verdicts(
            db_session,
            [
                ClassifierVerdict(
                    lip=lip,
                    theme="новости",
                    action=action,
                    region_code="mi",
                    text=f"текст {lip}",
                )
            ],
        )
    from modules.classifier.zerne import cleaning

    monkeypatch.setattr(cleaning, "load_queue", lambda *a, **k: [{"lip": "1_20"}, {"lip": "1_10"}])
    feed = await service.review_feed(db_session, sort="cleaning", limit=10)
    assert [item["lip"] for item in feed] == ["1_20", "1_10"]


@pytest.mark.asyncio
async def test_review_feed_zerne_check_uncertain_first(db_session, monkeypatch):
    from database.models_extended import ContentClassification

    monkeypatch.setattr(service, "_attach_zerne_suggestions", lambda items: None)
    for lip, confidence in (("1_1", 95), ("1_2", 40), ("1_3", 90)):
        db_session.add(
            ContentClassification(
                lip=lip,
                region_code="mi",
                post_text=f"текст {lip}",
                source="zerne",
                model="ZernoSP",
                verdict={"action": "publish", "theme": "новости"},
                confidence=confidence,
            )
        )
    await db_session.commit()

    feed = await service.review_feed(db_session, sort="zerne_check", limit=2)
    assert feed[0]["lip"] == "1_2"
    assert len(feed) == 2
