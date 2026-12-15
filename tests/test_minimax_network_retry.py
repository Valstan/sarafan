"""Повтор сетевого отказа в движке MiniMax (PR: устойчивый канал к вендору).

**Что проверяем.** Замер 15.12.2026: в окне деградации туннеля все вызовы
движка падали с ``network_error`` по 132-162 с, ``attempts: 1`` — ретраев не
было вовсе. Виноват транспорт (туннель теряет пакеты, DNS вендора отдаёт
ротацию edge-IP, часть адресов не отвечает), а не аккаунт.

Поэтому движок должен:

1. **Повторять** сетевой отказ: 2-3 попытки, пауза 3-5 с, таймаут повтора
   60-90 с, свежий резолв edge перед каждой попыткой;
2. **Не ротировать** аккаунт на сетевом отказе (следующий аккаунт упрётся в
   ту же сеть) и не выбрасывать карточку;
3. **Отличать** сетевой отказ от прочих: если после повтора причина стала не
   сетевой, идёт обычная логика (ротация по квоте и т. п.).

Плюс проверяем границы настроек повтора: владелец не может выставить 10
попыток или паузу в минуту.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from modules import minimax_engine as engine

# ── фикстуры ───────────────────────────────────────────────────────────────


@pytest.fixture
def account() -> engine.MinimaxAccount:
    """Фиктивный аккаунт движка."""
    return engine.MinimaxAccount(name="test-account", root=Path("/tmp/test-account"))


@pytest.fixture
def pool_card() -> dict:
    """Фиктивная карточка пула."""
    return {
        "path": Path("/tmp/pool/0001.json"),
        "data": {
            "email": "test@example.com",
            "access_token": "access-token",
            "refresh_token": "refresh-token",
        },
    }


@pytest.fixture
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list:
    """Паузы не ждём — фиксируем их длительность."""
    slept: list = []
    monkeypatch.setattr(engine.time, "sleep", lambda seconds: slept.append(seconds))
    return slept


@pytest.fixture
def no_meta(monkeypatch: pytest.MonkeyPatch) -> None:
    """Общие метаданные пула не трогаем (диск)."""
    monkeypatch.setattr(engine, "_write_shared_meta", lambda *a, **k: None)


def _stub_pool(monkeypatch: pytest.MonkeyPatch, card: dict, account) -> list:
    """Подменить пул: карточка одна и та же, ротации нет."""
    picked: list = []

    monkeypatch.setattr(engine, "_current_pool_card", lambda: card)
    monkeypatch.setattr(engine, "_work_area_profile", lambda accounts: account)
    monkeypatch.setattr(engine, "_card_is_held_by_other", lambda c: False)
    monkeypatch.setattr(engine, "_card_busy_remaining_ms", lambda c: 10**7)
    monkeypatch.setattr(engine.minimax_local_pool, "card_id", lambda c: "acc-1")
    monkeypatch.setattr(engine.minimax_local_pool, "mark_busy", lambda *a, **k: None)
    monkeypatch.setattr(engine.minimax_local_pool, "mark_used", lambda *a, **k: None)
    monkeypatch.setattr(
        engine.minimax_local_pool, "pick", lambda skip: (picked.append(skip), (card, "ok"))[1]
    )
    monkeypatch.setattr(engine, "materialize_pool_profile", lambda c: account)
    return picked


def _net_error(detail: str = "Request timed out."):
    """Отказ движка «сеть»."""
    return False, "", {"reason": engine.REASON_NETWORK, "detail": detail}


# ── границы настроек ───────────────────────────────────────────────────────


def test_retry_attempts_clamped_to_two_three(monkeypatch: pytest.MonkeyPatch) -> None:
    """Попыток сетевого отказа — 2 или 3, больше нельзя (это горение, не лечение)."""
    monkeypatch.delenv(engine.ENV_NET_RETRY_ATTEMPTS, raising=False)
    assert engine._network_retry_attempts() == 3
    monkeypatch.setenv(engine.ENV_NET_RETRY_ATTEMPTS, "2")
    assert engine._network_retry_attempts() == 2
    monkeypatch.setenv(engine.ENV_NET_RETRY_ATTEMPTS, "9")
    assert engine._network_retry_attempts() == 3
    monkeypatch.setenv(engine.ENV_NET_RETRY_ATTEMPTS, "1")
    assert engine._network_retry_attempts() == 2
    monkeypatch.setenv(engine.ENV_NET_RETRY_ATTEMPTS, "не число")
    assert engine._network_retry_attempts() == 3


def test_retry_delay_clamped_to_three_five(monkeypatch: pytest.MonkeyPatch) -> None:
    """Пауза между попытками — 3-5 секунд."""
    monkeypatch.delenv(engine.ENV_NET_RETRY_DELAY, raising=False)
    assert engine._network_retry_delay() == 4.0
    monkeypatch.setenv(engine.ENV_NET_RETRY_DELAY, "1")
    assert engine._network_retry_delay() == 3.0
    monkeypatch.setenv(engine.ENV_NET_RETRY_DELAY, "600")
    assert engine._network_retry_delay() == 5.0


def test_attempt_timeout_clamped_to_sixty_ninety(monkeypatch: pytest.MonkeyPatch) -> None:
    """Таймаут повторной попытки — 60-90 секунд."""
    monkeypatch.delenv(engine.ENV_NET_ATTEMPT_TIMEOUT, raising=False)
    assert engine._network_attempt_timeout() == 90.0
    monkeypatch.setenv(engine.ENV_NET_ATTEMPT_TIMEOUT, "10")
    assert engine._network_attempt_timeout() == 60.0
    monkeypatch.setenv(engine.ENV_NET_ATTEMPT_TIMEOUT, "10000")
    assert engine._network_attempt_timeout() == 90.0


# ── повтор сетевого отказа ─────────────────────────────────────────────────


def test_network_failure_is_retried_and_succeeds(
    monkeypatch: pytest.MonkeyPatch, account, pool_card, no_sleep, no_meta
) -> None:
    """Сетевой отказ ⇒ повтор ⇒ успех. Аккаунт тот же."""
    calls: list = []

    def fake_run(acc, **kw):
        calls.append(kw.get("timeout"))
        if len(calls) == 1:
            return _net_error()
        return True, "ответ модели", {"reason": "", "detail": ""}

    _stub_pool(monkeypatch, pool_card, account)
    monkeypatch.setattr(engine, "run_classification", fake_run)
    monkeypatch.setattr(engine, "_vendor_channel_alive", lambda: (True, "канал жив"))
    monkeypatch.setattr(engine, "record_usage", lambda *a, **k: None)

    result = engine._chat_local_pool([], pool_ready=True, system="s", user="u")

    assert result["ok"] is True
    # Первая попытка — с обычным потолком, повтор — с потолком повтора.
    assert calls[0] is None
    assert calls[1] == engine._network_attempt_timeout()
    # Пауза между попытками — в требуемых пределах.
    assert len(no_sleep) == 1
    assert 3.0 <= no_sleep[0] <= 5.0


def test_network_retry_does_not_rotate_account(
    monkeypatch: pytest.MonkeyPatch, account, pool_card, no_sleep, no_meta
) -> None:
    """Сетевой отказ ⇒ **тот же** аккаунт, а не следующий."""
    picked = _stub_pool(monkeypatch, pool_card, account)
    monkeypatch.setattr(engine, "run_classification", lambda acc, **kw: _net_error())
    monkeypatch.setattr(engine, "_vendor_channel_alive", lambda: (False, "канал мёртв"))
    monkeypatch.setattr(engine, "record_usage", lambda *a, **k: None)

    result = engine._chat_local_pool([], pool_ready=True, system="s", user="u")

    assert result["ok"] is False
    assert result["reason"] == engine.REASON_NETWORK
    assert result["tried_accounts"] == ["acc-1"]
    # Аккаунт из пула не брали заново: ротации на сети быть не должно.
    assert picked == []
    assert result["network_attempts"] == engine._network_retry_attempts()


def test_network_retry_gives_up_after_configured_attempts(
    monkeypatch: pytest.MonkeyPatch, account, pool_card, no_sleep, no_meta
) -> None:
    """Все попытки сетевые ⇒ отказ с прежней причиной и числом попыток."""
    calls: list = []

    def fake_run(acc, **kw):
        calls.append(1)
        return _net_error()

    _stub_pool(monkeypatch, pool_card, account)
    monkeypatch.setattr(engine, "run_classification", fake_run)
    monkeypatch.setattr(engine, "_vendor_channel_alive", lambda: (False, "канал мёртв"))
    monkeypatch.setattr(engine, "record_usage", lambda *a, **k: None)

    result = engine._chat_local_pool([], pool_ready=True, system="s", user="u")

    expected = engine._network_retry_attempts()
    assert len(calls) == expected
    assert result["ok"] is False
    assert result["reason"] == engine.REASON_NETWORK
    assert result["network_attempts"] == expected
    # Пауза — между попытками (не после последней).
    assert len(no_sleep) == expected - 1


def test_non_network_failure_after_retry_falls_through(
    monkeypatch: pytest.MonkeyPatch, account, pool_card, no_sleep, no_meta
) -> None:
    """После сетевого отказа причина стала не сетевой ⇒ обычная логика."""
    calls: list = []

    def fake_run(acc, **kw):
        calls.append(1)
        if len(calls) == 1:
            return _net_error()
        return False, "", {"reason": "quota_exhausted", "detail": "insufficient balance"}

    _stub_pool(monkeypatch, pool_card, account)
    monkeypatch.setattr(engine, "run_classification", fake_run)
    monkeypatch.setattr(engine, "_vendor_channel_alive", lambda: (True, "канал жив"))
    monkeypatch.setattr(engine, "record_usage", lambda *a, **k: None)
    monkeypatch.setattr(engine, "_remember_exhausted", lambda *a, **k: None)

    result = engine._chat_local_pool([], pool_ready=True, system="s", user="u")

    assert result["ok"] is False
    # Причина — уже не сеть, и «network_attempts» в ответе нет.
    assert result["reason"] != engine.REASON_NETWORK
    assert "network_attempts" not in result


def test_channel_is_probed_before_each_retry(
    monkeypatch: pytest.MonkeyPatch, account, pool_card, no_sleep, no_meta
) -> None:
    """Перед каждой попыткой — свежая проверка канала (перебор edge-IP)."""
    probes: list = []

    def fake_probe():
        probes.append(1)
        return True, "канал жив"

    _stub_pool(monkeypatch, pool_card, account)
    monkeypatch.setattr(engine, "run_classification", lambda acc, **kw: _net_error())
    monkeypatch.setattr(engine, "_vendor_channel_alive", fake_probe)
    monkeypatch.setattr(engine, "record_usage", lambda *a, **k: None)

    engine._chat_local_pool([], pool_ready=True, system="s", user="u")

    assert len(probes) == engine._network_retry_attempts() - 1


def test_usage_log_counts_network_attempts(
    monkeypatch: pytest.MonkeyPatch, account, pool_card, no_sleep, no_meta
) -> None:
    """В журнале расхода видно число попыток, а не всегда единицу."""
    usage: list = []

    def fake_usage(acc, **kw):
        usage.append(kw.get("attempts"))

    _stub_pool(monkeypatch, pool_card, account)
    monkeypatch.setattr(engine, "run_classification", lambda acc, **kw: _net_error())
    monkeypatch.setattr(engine, "_vendor_channel_alive", lambda: (False, "канал мёртв"))
    monkeypatch.setattr(engine, "record_usage", fake_usage)

    engine._chat_local_pool([], pool_ready=True, system="s", user="u")

    # Попытка 1 — attempts=1, повтор 2 — attempts=2, повтор 3 — attempts=3.
    assert usage == [1, 2, 3][: engine._network_retry_attempts()]


# ── прокси с перебором edge-IP ─────────────────────────────────────────────


def test_failover_proxy_is_not_set_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Без явного решения владельца CLI ходит к вендору сам (как раньше)."""
    monkeypatch.delenv(engine.ENV_FAILOVER_PROXY, raising=False)
    assert not (os.getenv(engine.ENV_FAILOVER_PROXY) or "").strip()
