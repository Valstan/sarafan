"""Тесты алгоритмической переписки (modules/ad_network/algo_dialog.py).

**Что здесь проверяется.** Автор задавал вопрос и получал тишину, а диалог висел.
Алгоритм отвечает по сигналам, но рамки прежние: цены — только из прайса, срок
выхода не обещаем, спорное уходит в ``continue`` (не отказываем человеку и не
записываем оплату, которой не было).
"""

from __future__ import annotations

import pytest

from config import ad_landing
from modules.ad_network import algo_dialog


@pytest.mark.asyncio
async def test_ready_to_pay_is_recognized():
    """«Готов оплатить» — решение «оплачивает»."""
    out = await algo_dialog.decide_reply("Готов оплатить")
    assert out is not None
    assert out["decision"] == algo_dialog.DECISION_PAYS


@pytest.mark.asyncio
async def test_too_expensive_is_a_refusal():
    """«Дорого» — отказ, а не «продолжаем разговор»."""
    out = await algo_dialog.decide_reply("Дорого, не надо")
    assert out is not None
    assert out["decision"] == algo_dialog.DECISION_DECLINES


@pytest.mark.asyncio
async def test_price_question_gets_price_from_landing():
    """Вопрос о цене — ответ из прайса, а не из головы."""
    out = await algo_dialog.decide_reply("Сколько стоит размещение?")
    assert out is not None
    assert out["decision"] == algo_dialog.DECISION_CONTINUE
    assert "Условия и цены" in out["reply"]
    assert str(ad_landing.SINGLE_SERVICES[0]["price"]).split()[0] in out["reply"]


@pytest.mark.asyncio
async def test_payment_question_gets_payment_details():
    """Вопрос об оплате — реквизиты из лендинга."""
    out = await algo_dialog.decide_reply("Как оплатить?")
    assert out is not None
    assert out["decision"] == algo_dialog.DECISION_CONTINUE
    assert "Оплата переводом" in out["reply"]


@pytest.mark.asyncio
async def test_contradiction_is_not_a_decision():
    """И «готов оплатить», и «дорого» — спорно: уточняем, а не выбираем."""
    out = await algo_dialog.decide_reply("Готов оплатить, но дорого")
    assert out is not None
    assert out["decision"] == algo_dialog.DECISION_CONTINUE
    assert out["reply"]


@pytest.mark.asyncio
async def test_unknown_answer_asks_for_details():
    """Непонятный ответ — просим недостающее, не выдумываем."""
    out = await algo_dialog.decide_reply("да")
    assert out is not None
    assert out["decision"] == algo_dialog.DECISION_CONTINUE
    assert out["reply"]


@pytest.mark.asyncio
async def test_without_signal_file_agent_stays_silent(tmp_path, monkeypatch):
    """Нет файла сигналов — агент молчит и ждёт: выдуманный ответ хуже паузы."""
    monkeypatch.setenv(algo_dialog.ENV_DIALOG_SIGNALS_PATH, str(tmp_path / "нет-такого.json"))
    assert await algo_dialog.decide_reply("Готов оплатить") is None


@pytest.mark.asyncio
async def test_empty_message_has_no_decision():
    assert await algo_dialog.decide_reply("  ") is None
