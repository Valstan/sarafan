"""Тесты переписки с автором рекламной заявки (modules/ad_network/dialog.py).

**Про имя функции.** Нейросетевой путь теперь зовётся ``neural_decide_reply``:
``decide_reply`` — переключатель (``AD_NETWORK_ENGINE``), и его тесты лежат
отдельно (``test_algo_engine.py``). Здесь — поведение нейросетевого агента:
разбор ответа, отказ движка, ход диалога по шагам.
"""

from __future__ import annotations

import pytest

from config import ad_landing
from modules.ad_network import dialog as dialog_mod


def _sent_ok():
    async def _send(group_id, peer_id, text):
        _send.sent.append((group_id, peer_id, text))
        return {"success": True, "vk_message_id": 42}

    _send.sent = []
    return _send


def test_offer_text_prices_come_from_landing(request_row):
    """Цены в переписке берутся из лендинга — единственного места с ценами."""
    text = dialog_mod.build_offer_text(request_row())
    assert f"{ad_landing.PRICE_SINGLE_RUB} ₽" in text
    assert f"{ad_landing.PRICE_FLOOR_RUB} ₽" in text
    assert f"{ad_landing.PIN_PRICE_RUB} ₽" in text
    assert f"{ad_landing.UNLIMITED_PRICE_RUB} ₽" in text
    assert dialog_mod.services_link() in text


def test_price_block_lists_packages(request_row):
    text = dialog_mod.price_block()
    for pkg in ad_landing.PACKAGES:
        assert pkg["title"] in text
        assert f"{pkg['price']} ₽" in text


def test_offer_text_has_no_invented_prices(request_row):
    """Ни одна цифра, кроме прайса, в текст не попадает."""
    text = dialog_mod.price_block()
    allowed = {
        str(ad_landing.PRICE_SINGLE_RUB),
        str(ad_landing.PRICE_FLOOR_RUB),
        str(ad_landing.PIN_PRICE_RUB),
        str(ad_landing.UNLIMITED_PRICE_RUB),
        str(ad_landing.DISCOUNT_STEP_POSTS),
        str(ad_landing.DISCOUNT_STEP_PCT),
        str(ad_landing.DISCOUNT_MONTH_CAP_PCT),
        str(ad_landing.REGULAR_PCT),
    }
    for pkg in ad_landing.PACKAGES:
        allowed.add(str(pkg["price"]))
    for chunk in text.replace("₽", " ").split():
        if chunk.isdigit():
            assert chunk in allowed, f"в прайс-блоке появилась число {chunk}"


@pytest.mark.asyncio
async def test_start_dialogue_sends_offer_and_logs_it(db_session, request_row):
    request = request_row()
    db_session.add(request)
    await db_session.commit()

    send = _sent_ok()
    result = await dialog_mod.start_dialogue(db_session, request, send=send)

    assert result["ok"] is True
    assert request.ad_network_state == dialog_mod.STATE_DIALOGUE
    assert request.status == "contacted"
    assert len(send.sent) == 1

    messages = await dialog_mod.dialog_messages(db_session, request.id)
    assert len(messages) == 1
    assert messages[0]["direction"] == "out"
    assert "оплатить" in messages[0]["body"].lower()


@pytest.mark.asyncio
async def test_start_dialogue_after_auto_greeting_does_not_write_twice(db_session, request_row):
    """Авто-приветствие уже поздоровалось — второго сообщения подряд не шлём."""
    from datetime import datetime

    request = request_row(greeting_sent_at=datetime.utcnow())
    db_session.add(request)
    await db_session.commit()

    send = _sent_ok()
    result = await dialog_mod.start_dialogue(db_session, request, send=send)

    assert result["ok"] is True
    assert result["skipped"] == "already_greeted"
    assert send.sent == []
    assert request.ad_network_state == dialog_mod.STATE_DIALOGUE


@pytest.mark.asyncio
async def test_start_dialogue_without_permission_goes_to_hold(db_session, request_row):
    """VK не дал написать первым — заявка ждёт человека, а не «продолжает молча»."""

    async def _deny(group_id, peer_id, text):
        return {"success": False, "error": "901", "personal_deeplink": "https://vk.com/im?sel=1"}

    request = request_row()
    db_session.add(request)
    await db_session.commit()

    result = await dialog_mod.start_dialogue(db_session, request, send=_deny)
    assert result["ok"] is False
    assert result["reason"] == "cannot_write_first"
    assert request.ad_network_state == dialog_mod.STATE_PENDING


@pytest.mark.asyncio
async def test_decide_reply_parses_verdict(monkeypatch):
    monkeypatch.setattr(
        "modules.classifier.headless.chat",
        lambda **kwargs: {
            "ok": True,
            "content": '{"decision": "pays", "reply": "Отлично, оформим."}',
        },
    )
    out = await dialog_mod.neural_decide_reply("Готов оплатить, какие сроки?")
    assert out["decision"] == dialog_mod.DECISION_PAYS
    assert out["reply"] == "Отлично, оформим."


@pytest.mark.asyncio
async def test_decide_reply_unknown_decision_is_none(monkeypatch):
    monkeypatch.setattr(
        "modules.classifier.headless.chat",
        lambda **kwargs: {"ok": True, "content": '{"decision": "maybe", "reply": "..."}'},
    )
    assert await dialog_mod.neural_decide_reply("да") is None


@pytest.mark.asyncio
async def test_decide_reply_engine_failure_is_none(monkeypatch):
    """Отказ движка — не отказ автору: агент молчит."""
    monkeypatch.setattr(
        "modules.classifier.headless.chat",
        lambda **kwargs: {"ok": False, "reason": "accounts_exhausted"},
    )
    assert await dialog_mod.neural_decide_reply("да") is None


@pytest.mark.asyncio
async def test_step_answers_and_waits(db_session, request_row, monkeypatch):
    """Ответ «ещё вопрос» — агент отвечает и продолжает ждать."""
    # Переписку ведёт нейросетевой агент: тест — про его поведение.
    monkeypatch.setenv("AD_NETWORK_ENGINE", "neural")
    request = request_row()
    request.ad_network_state = dialog_mod.STATE_DIALOGUE
    db_session.add(request)
    await db_session.commit()

    monkeypatch.setattr(
        "modules.classifier.headless.chat",
        lambda **kwargs: {
            "ok": True,
            "content": '{"decision": "continue", "reply": "Цена поста — 350 рублей."}',
        },
    )
    send = _sent_ok()

    def _history(group_id, peer_id, count):
        return [{"out": False, "text": "Сколько стоит?", "date": 1000}]

    result = await dialog_mod.step(db_session, request, fetch_history=_history, send=send)

    assert result["decision"] == dialog_mod.DECISION_CONTINUE
    assert result["answered"] is True
    assert request.ad_network_state == dialog_mod.STATE_DIALOGUE
    assert len(send.sent) == 1
    assert "350" in send.sent[0][2]

    messages = await dialog_mod.dialog_messages(db_session, request.id)
    directions = [m["direction"] for m in messages]
    assert directions == ["in", "out"]


@pytest.mark.asyncio
async def test_step_concludes_pays(db_session, request_row, monkeypatch):
    monkeypatch.setenv("AD_NETWORK_ENGINE", "neural")
    request = request_row()
    request.ad_network_state = dialog_mod.STATE_DIALOGUE
    db_session.add(request)
    await db_session.commit()

    monkeypatch.setattr(
        "modules.classifier.headless.chat",
        lambda **kwargs: {
            "ok": True,
            "content": '{"decision": "pays", "reply": "Принято."}',
        },
    )

    def _history(group_id, peer_id, count):
        return [{"out": False, "text": "Готов оплатить 350 рублей", "date": 1001}]

    result = await dialog_mod.step(db_session, request, fetch_history=_history, send=_sent_ok())

    assert result["decision"] == dialog_mod.DECISION_PAYS
    assert request.ad_network_state == dialog_mod.STATE_PAYS
    assert request.ad_network_decided_at is not None


@pytest.mark.asyncio
async def test_step_concludes_declines(db_session, request_row, monkeypatch):
    monkeypatch.setenv("AD_NETWORK_ENGINE", "neural")
    request = request_row()
    request.ad_network_state = dialog_mod.STATE_DIALOGUE
    db_session.add(request)
    await db_session.commit()

    monkeypatch.setattr(
        "modules.classifier.headless.chat",
        lambda **kwargs: {
            "ok": True,
            "content": '{"decision": "declines", "reply": "Понял, спасибо."}',
        },
    )

    def _history(group_id, peer_id, count):
        return [{"out": False, "text": "Бесплатно можно?", "date": 1002}]

    result = await dialog_mod.step(db_session, request, fetch_history=_history, send=_sent_ok())

    assert result["decision"] == dialog_mod.DECISION_DECLINES
    assert request.ad_network_state == dialog_mod.STATE_DECLINES
    assert request.status == "skipped"


@pytest.mark.asyncio
async def test_step_without_new_messages_does_nothing(db_session, request_row, monkeypatch):
    monkeypatch.setenv("AD_NETWORK_ENGINE", "neural")
    request = request_row()
    request.ad_network_state = dialog_mod.STATE_DIALOGUE
    db_session.add(request)
    await db_session.commit()

    calls = {"n": 0}

    def fake_chat(**kwargs):
        calls["n"] += 1
        return {"ok": True, "content": '{"decision": "pays", "reply": ""}'}

    monkeypatch.setattr("modules.classifier.headless.chat", fake_chat)

    def _history(group_id, peer_id, count):
        return []

    result = await dialog_mod.step(db_session, request, fetch_history=_history, send=_sent_ok())
    assert calls["n"] == 0
    assert result["new_messages"] == 0


@pytest.mark.asyncio
async def test_incoming_messages_are_deduplicated(db_session, request_row):
    request = request_row()
    db_session.add(request)
    await db_session.commit()

    history = [{"out": False, "text": "Привет", "date": 10}]
    first = await dialog_mod.sync_incoming(db_session, request, history)
    second = await dialog_mod.sync_incoming(db_session, request, history)

    assert len(first) == 1
    assert len(second) == 0
    messages = await dialog_mod.dialog_messages(db_session, request.id)
    assert len(messages) == 1
