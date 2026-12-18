"""Тесты переключателя движка разбора предложек (modules/ad_network/engine.py).

**Что здесь проверяется.** Продажа рекламы не должна вставать из-за чужого сбоя:
пока движок недоступен, разбор и переписку ведёт алгоритм. Переключатель один на
оба разговора — судья и переписка, — иначе половина продажи работала бы на одном
движке, а половина на другом.
"""

from __future__ import annotations

import pytest

from modules.ad_network import dialog as dialog_mod
from modules.ad_network import engine as engine_mod
from modules.ad_network import judge as judge_mod


def test_default_engine_is_algo(monkeypatch):
    """По умолчанию — алгоритм: движок может быть недоступен, работа — не должна."""
    monkeypatch.delenv(engine_mod.ENV_ENGINE, raising=False)
    assert engine_mod.engine() == engine_mod.ENGINE_ALGO
    assert engine_mod.neural_enabled() is False


def test_unknown_engine_falls_back_to_algo(monkeypatch):
    """Неизвестное значение — не ошибка конфигурации, а повод не звать нейросеть."""
    monkeypatch.setenv(engine_mod.ENV_ENGINE, "что-то ещё")
    assert engine_mod.engine() == engine_mod.ENGINE_ALGO
    assert engine_mod.neural_enabled() is False


@pytest.mark.parametrize("value", ["neural", "auto"])
def test_neural_modes_enable_neural(monkeypatch, value):
    monkeypatch.setenv(engine_mod.ENV_ENGINE, value)
    assert engine_mod.engine() == value
    assert engine_mod.neural_enabled() is True


@pytest.mark.asyncio
async def test_judge_in_algo_mode_does_not_call_engine(monkeypatch):
    """Режим «алгоритм»: движок не зовётся вовсе."""
    monkeypatch.setenv(engine_mod.ENV_ENGINE, "algo")

    def _boom(**kwargs):
        raise AssertionError("движок не должен зваться в режиме algo")

    monkeypatch.setattr("modules.classifier.headless.chat", _boom)
    verdict = await judge_mod.judge("Хочу разместить рекламу у вас")
    assert verdict is not None
    assert verdict["source"] == "algorithm"


@pytest.mark.asyncio
async def test_judge_in_neural_mode_calls_engine(monkeypatch):
    """Режим «нейросеть»: судья прежний, ответ разбирается как раньше."""
    monkeypatch.setenv(engine_mod.ENV_ENGINE, "neural")
    monkeypatch.setattr(
        "modules.classifier.headless.chat",
        lambda **kwargs: {
            "ok": True,
            "content": '{"outcome": "trash", "reason": "мусор", "confidence": 90}',
        },
    )
    verdict = await judge_mod.judge("Хочу разместить рекламу у вас")
    assert verdict["outcome"] == "trash"


@pytest.mark.asyncio
async def test_judge_in_auto_mode_falls_back_to_algo(monkeypatch):
    """Режим «авто»: движок не ответил — решает алгоритм, а не тишина."""
    monkeypatch.setenv(engine_mod.ENV_ENGINE, "auto")
    monkeypatch.setattr(
        "modules.classifier.headless.chat",
        lambda **kwargs: {"ok": False, "reason": "accounts_exhausted"},
    )
    verdict = await judge_mod.judge("Хочу разместить рекламу у вас")
    assert verdict is not None
    assert verdict["source"] == "algorithm"


@pytest.mark.asyncio
async def test_dialog_in_algo_mode_does_not_call_engine(monkeypatch):
    """Переписка — тот же переключатель: в режиме «алгоритм» движок не зовётся."""
    monkeypatch.setenv(engine_mod.ENV_ENGINE, "algo")

    def _boom(**kwargs):
        raise AssertionError("движок не должен зваться в режиме algo")

    monkeypatch.setattr("modules.classifier.headless.chat", _boom)
    out = await dialog_mod.decide_reply("Сколько стоит размещение?")
    assert out is not None
    assert out["decision"] == dialog_mod.DECISION_CONTINUE


@pytest.mark.asyncio
async def test_dialog_in_neural_mode_calls_engine(monkeypatch):
    monkeypatch.setenv(engine_mod.ENV_ENGINE, "neural")
    monkeypatch.setattr(
        "modules.classifier.headless.chat",
        lambda **kwargs: {
            "ok": True,
            "content": '{"decision": "pays", "reply": "Отлично, оформим."}',
        },
    )
    out = await dialog_mod.decide_reply("Готов оплатить")
    assert out["decision"] == dialog_mod.DECISION_PAYS
    assert out["reply"] == "Отлично, оформим."
