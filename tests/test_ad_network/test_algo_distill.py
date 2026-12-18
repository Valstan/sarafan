"""Тесты алгоритмической дистилляции (modules/ad_network/algo_distill.py).

**Что здесь проверяется.** Пока движок недоступен, нейросетевой дистиллятор молчит
и правила перестают пополняться: сеть учится только вручную. Алгоритмическая
дистилляция closes этот круг — правки оператора разбираются детерминированно, и
машина предлагает **правку веса сигнала**, а не новое текстовое правило.

Петля обучения проверяется целиком: правка → предложение → «принято» человеком →
вес сигнала в следующем разборе другой.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from database.models import AdNetworkVerdict
from modules.ad_network import algo_distill
from modules.ad_network import distill as distill_mod
from modules.ad_network import rules as rules_mod


async def _seed_correction(db_session, request, *, text, agent="trash", operator="regular"):
    """Правка оператора: машина решила «trash», человек исправил на «regular»."""
    request.text_snapshot = text
    db_session.add(
        AdNetworkVerdict(
            ad_request_id=request.id,
            outcome=agent,
            reason="так решила машина",
            confidence=80,
            source="algorithm",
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


def test_proposal_lowers_weight_of_the_guilty_signal():
    """Сигнал-виновник — тот, чей исход совпал с решением машины."""
    group = [
        {
            "agent_outcome": "trash",
            "operator_outcome": "regular",
            "post_text": "Доброе утро",
        }
        for _ in range(3)
    ]
    signal_set = algo_distill.signals_mod.load_signal_set()
    assert signal_set is not None
    proposals = algo_distill.propose_from_group(group, signal_set)
    assert proposals
    rule_text = proposals[0]["rule_text"]
    assert rule_text.startswith("[algo] signal=trash.greeting weight=")
    assert "weight=2" in rule_text
    assert proposals[0]["evidence"]["corrections"] == 3


def test_proposal_needs_repeated_corrections():
    """Одна правка — не образец: правило не предлагается."""
    group = [{"agent_outcome": "trash", "operator_outcome": "regular", "post_text": "Доброе утро"}]
    signal_set = algo_distill.signals_mod.load_signal_set()
    assert signal_set is not None
    assert algo_distill.propose_from_group(group, signal_set) == []


def test_proposal_without_signal_matches_is_empty():
    """Нет сигнала, который привёл к решению, — предложения нет."""
    group = [
        {
            "agent_outcome": "trash",
            "operator_outcome": "regular",
            "post_text": "Текст без единого известного признака",
        }
        for _ in range(5)
    ]
    signal_set = algo_distill.signals_mod.load_signal_set()
    assert signal_set is not None
    assert algo_distill.propose_from_group(group, signal_set) == []


@pytest.mark.asyncio
async def test_propose_without_material_says_so(db_session):
    """Правок мало — обобщать нечего, и это не ошибка."""
    out = await algo_distill.propose(db_session)
    assert out["ok"] is True
    assert out["reason"] == "not-enough-material"
    assert out["proposals"] == []


@pytest.mark.asyncio
async def test_distill_in_algo_mode_does_not_call_the_engine(
    db_session, request_row, tmp_path, monkeypatch
):
    """Ключевое свойство режима «алгоритм»: движок не зовётся вовсе."""
    monkeypatch.setenv("AD_NETWORK_ENGINE", "algo")
    learned = tmp_path / "learned.md"
    monkeypatch.setenv("AD_NETWORK_LEARNED_RULES_PATH", str(learned))

    def _boom(**kwargs):
        raise AssertionError("движок не должен зваться в режиме algo")

    monkeypatch.setattr("modules.classifier.headless.chat", _boom)

    for _ in range(3):
        request = request_row()
        db_session.add(request)
        await db_session.commit()
        await _seed_correction(db_session, request, text="Доброе утро")

    out = await distill_mod.distill(db_session)

    assert out["ok"] is True
    assert out["reason"] == "distilled"
    assert out["proposals"]
    # Формат ``recorded`` — тот же, что у нейросетевой ветки.
    assert out["recorded"]["recorded"] == 1
    # Предложение попало в файл правил — но со статусом «на согласовании».
    text = learned.read_text(encoding="utf-8")
    assert "[proposed]" in text
    assert "[algo] signal=trash.greeting" in text


@pytest.mark.asyncio
async def test_approved_proposal_changes_the_signal_weight(
    db_session, request_row, tmp_path, monkeypatch
):
    """Петля обучения целиком: правка → предложение → «принято» → другой вес."""
    monkeypatch.setenv("AD_NETWORK_ENGINE", "algo")
    learned = tmp_path / "learned.md"
    monkeypatch.setenv("AD_NETWORK_LEARNED_RULES_PATH", str(learned))

    for _ in range(3):
        request = request_row()
        db_session.add(request)
        await db_session.commit()
        await _seed_correction(db_session, request, text="Доброе утро")

    out = await distill_mod.distill(db_session)
    assert out["proposals"]

    from sqlalchemy import select

    from database.models import AdNetworkRule

    rule = (
        (await db_session.execute(select(AdNetworkRule).order_by(AdNetworkRule.id.desc())))
        .scalars()
        .first()
    )
    assert rule is not None
    assert rule.status == rules_mod.STATUS_PROPOSED

    # Пока предложение не принято — вес не меняется.
    assert rules_mod.parse_algo_overrides(rules_mod.load_learned_rules(learned)) == []

    decided = await distill_mod.decide_rule(db_session, rule.id, status=rules_mod.STATUS_APPROVED)
    assert decided["ok"] is True

    overrides = rules_mod.parse_algo_overrides(rules_mod.load_learned_rules(learned))
    assert overrides
    assert overrides[0]["signal"] == "trash.greeting"
    assert overrides[0]["weight"] == 2
