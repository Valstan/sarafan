"""Тесты алгоритмического судьи разбора предложек (modules/ad_network/algo_judge.py).

**Что здесь проверяется.** Пока движок недоступен, разбор ведёт алгоритм. Три
свойства, без которых работа не годится:

1. вердикт **не хуже** нейросетевого по классу (заявка / мусор / обычный пост);
2. сомнение уходит человеку (``hold``), а не решается машиной;
3. отказ (нет файла сигналов) — это **нет вердикта**, а не «всё мусор».
"""

from __future__ import annotations

import pytest

from modules.ad_network import algo_judge
from modules.ad_network import algo_signals as signals_mod


@pytest.mark.asyncio
async def test_ad_request_is_recognized():
    """Заявка на размещение рекламы — прямой сигнал заявки."""
    verdict = await algo_judge.judge("Хочу разместить рекламу у вас, сколько стоит?")
    assert verdict is not None
    assert verdict["outcome"] == algo_judge.OUTCOME_AD_REQUEST
    assert verdict["source"] == algo_judge.SOURCE


@pytest.mark.asyncio
async def test_furniture_advert_is_trash():
    """Объявление о мебели в рекламной сети — мусор (порог сети строже ленты)."""
    verdict = await algo_judge.judge("Продам диван")
    assert verdict is not None
    assert verdict["outcome"] == algo_judge.OUTCOME_TRASH


@pytest.mark.asyncio
async def test_post_about_our_district_is_regular():
    """Пост с фактом о нашем районе — обычный, а не мусор."""
    verdict = await algo_judge.judge("Поздравляем жителей Слободского района!")
    assert verdict is not None
    assert verdict["outcome"] == algo_judge.OUTCOME_REGULAR


@pytest.mark.asyncio
async def test_uncertain_post_goes_to_hold():
    """Признаки не дотягивают — вопрос человеку, а не догадка машины."""
    verdict = await algo_judge.judge("89161234567")
    assert verdict is not None
    assert verdict["outcome"] == algo_judge.OUTCOME_HOLD
    assert verdict["confidence"] < algo_judge.MIN_CONFIDENCE


@pytest.mark.asyncio
async def test_empty_text_has_no_verdict():
    assert await algo_judge.judge("   ") is None


@pytest.mark.asyncio
async def test_without_signal_file_there_is_no_verdict(tmp_path, monkeypatch):
    """Нет файла сигналов — вердикта нет: предложка ждёт и попадёт в разбор снова."""
    monkeypatch.setenv(signals_mod.ENV_SIGNALS_PATH, str(tmp_path / "нет.json"))
    monkeypatch.setattr(signals_mod, "get_rules_dir", lambda: tmp_path)
    assert await algo_judge.judge("Хочу разместить рекламу у вас") is None


@pytest.mark.asyncio
async def test_approved_learned_rule_changes_the_verdict(tmp_path, monkeypatch):
    """Принятое правило меняет вес сигнала — и вердикт меняется следом."""
    learned = tmp_path / "learned.md"
    monkeypatch.setenv("AD_NETWORK_LEARNED_RULES_PATH", str(learned))

    before = await algo_judge.judge("Продам диван")
    assert before["outcome"] == algo_judge.OUTCOME_TRASH

    learned.write_text(
        "1. [approved] (id=1) [algo] signal=trash.furniture weight=0 reason=мебель стала обычной\n",
        encoding="utf-8",
    )
    after = await algo_judge.judge("Продам диван")
    assert after["outcome"] != algo_judge.OUTCOME_TRASH


def test_decide_reports_scores_and_version():
    """Вердикт помнит, по чему вынесен: исходы, веса и отпечаток набора."""
    signal_set = signals_mod.load_signal_set()
    assert signal_set is not None
    verdict = algo_judge.decide("Хочу разместить рекламу у вас", signal_set)
    assert verdict["rules_version"] == signal_set.version
    assert set(verdict["scores"]) == set(signals_mod.OUTCOMES)
    assert verdict["reason"]
