"""Модуль устойчивого клиента к вендору (`modules/minimax_failover.py`).

**Что проверяем.** Модуль лежит на боевой машине, а не в репозитории, поэтому
главное свойство — **мягкая деградация**: если общего модуля нет (CI на
Linux, другой стенд), движок должен работать как раньше, а не падать и не
решать, что «канал мёртв».
"""

from __future__ import annotations

from pathlib import Path

import pytest

from modules import minimax_failover


def test_module_path_follows_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Путь к общему модулю задаётся переменной окружения (как у модуля пула)."""
    monkeypatch.setenv(minimax_failover.ENV_MODULE_PATH, r"C:\nonexistent\minimax_failover.py")
    assert minimax_failover.module_path() == Path(r"C:\nonexistent\minimax_failover.py")


def test_missing_module_degrades_gracefully(monkeypatch: pytest.MonkeyPatch) -> None:
    """Нет общего модуля ⇒ ``available()`` — False, и это **видно**."""
    monkeypatch.setattr(minimax_failover, "_module", None)
    monkeypatch.setattr(minimax_failover, "_module_error", "")
    monkeypatch.setenv(minimax_failover.ENV_MODULE_PATH, r"C:\nonexistent\minimax_failover.py")
    assert minimax_failover.available() is False
    assert "не найден" in minimax_failover.last_error()


def test_channel_alive_without_module_does_not_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Проверка канала без модуля — это «не смогли проверить», а не «мёртв».

    Иначе движок ждал бы помощи там, где помощи не нужно.
    """
    monkeypatch.setattr(minimax_failover, "_module", None)
    monkeypatch.setattr(minimax_failover, "_module_error", "нет модуля")
    monkeypatch.setenv(minimax_failover.ENV_MODULE_PATH, r"C:\nonexistent\minimax_failover.py")
    alive, why = minimax_failover.channel_alive()
    assert alive is True
    assert "недоступна" in why


def test_channel_alive_returns_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    """Функция возвращает пару ``(жив, пояснение)`` — как её ждёт движок."""
    monkeypatch.setattr(minimax_failover, "module", lambda: object())
    monkeypatch.setattr(
        minimax_failover,
        "channel_alive",
        lambda *a, **k: (True, "канал жив"),
    )
    alive, why = minimax_failover.channel_alive()
    assert alive is True
    assert why == "канал жив"


def test_resolve_ips_returns_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """Резолв отдаёт список строк (пустой — если модуля или ответа нет)."""
    monkeypatch.setattr(minimax_failover, "_module", None)
    monkeypatch.setenv(minimax_failover.ENV_MODULE_PATH, r"C:\nonexistent\minimax_failover.py")
    assert minimax_failover.resolve_ips("agent.minimax.io") == []
