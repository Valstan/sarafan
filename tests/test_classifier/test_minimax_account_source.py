"""Выбор источника аккаунтов MiniMax: Карман, резерв и откат (15.12.2026).

Три проверки:

1. **Карман — источник по умолчанию**, локальный пул — резерв.
2. **Рычаг отката на диске** (`<рабочая область>/source-override.txt`) сильнее
   переменной окружения и срабатывает **без перезапуска воркеров**: откат —
   одна строка в файле.
3. Откат возвращает движок на локальный пул **и не ходит в Карман вовсе** —
   то есть работает при любом состоянии вендора (даже когда Карман не
   отвечает или отдаёт честную пустоту).
"""

from __future__ import annotations

import json

from modules import karman_minimax as km
from modules import minimax_engine as mx


def _lease_env(monkeypatch):
    monkeypatch.setenv(km.ENV_API_URL, "https://karman.invalid/api/minimax")
    monkeypatch.setenv(km.ENV_TOKEN, "room-token")


def _account(tmp_path, name, email="54@id45d.myjino.ru", karman_id=None):
    root = tmp_path / name
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "profile.json").write_text(
        json.dumps({"email": email, "karman_account_id": karman_id}), encoding="utf-8"
    )
    return root


def _pool_ready(monkeypatch, tmp_path):
    """Локальный пул «включён как источник» — так, как в прод-окружении.

    Готовность пула задаётся **явно**: подменяем `_pool_enabled`, потому что
    настоящий пул на машине разработчика (модуль пула импортируется и каталог
    существует) — это случайное обстоятельство, а не условие теста. Без
    подмены тест проходил на Windows (кэш модуля был прогрет чужим тестом) и
    падал на Linux, где модуля пула нет: тест проверяет порядок выбора
    источника, а не наличие пула.
    """
    monkeypatch.setenv("MINIMAX_LOCAL_POOL", str(tmp_path / "pool"))
    (tmp_path / "pool").mkdir(parents=True, exist_ok=True)
    (tmp_path / "pool" / "pool.json").write_text(
        json.dumps({"cards": [], "summary": {}}), encoding="utf-8"
    )
    monkeypatch.setattr(mx, "_pool_enabled", lambda: True)


def test_source_defaults_to_karman_with_local_reserve(monkeypatch, tmp_path):
    _lease_env(monkeypatch)
    monkeypatch.setenv(mx.ENV_ACCOUNTS_DIR, str(tmp_path))
    monkeypatch.delenv(mx.ENV_ACCOUNT_SOURCE, raising=False)
    monkeypatch.delenv(mx.ENV_SOURCE_OVERRIDE_FILE, raising=False)

    assert mx._account_source() == "karman_then_local"


def test_disk_lever_overrides_environment(monkeypatch, tmp_path):
    """Рычаг на диске сильнее переменной окружения — откат без перезапуска."""
    _lease_env(monkeypatch)
    monkeypatch.setenv(mx.ENV_ACCOUNTS_DIR, str(tmp_path))
    monkeypatch.setenv(mx.ENV_ACCOUNT_SOURCE, "karman")
    lever = tmp_path / "source-override.txt"
    lever.write_text("local_pool\n", encoding="utf-8")
    monkeypatch.setenv(mx.ENV_SOURCE_OVERRIDE_FILE, str(lever))

    assert mx._account_source() == "local_pool"


def test_rollback_to_local_pool_does_not_call_karman(monkeypatch, tmp_path):
    """Откат: локальный пул, а в Карман не идём ни разу."""
    _lease_env(monkeypatch)
    _pool_ready(monkeypatch, tmp_path)
    _account(tmp_path, "acc5", email="54@id45d.myjino.ru")
    monkeypatch.setenv(mx.ENV_ACCOUNTS_DIR, str(tmp_path))
    monkeypatch.setattr(mx, "record_usage", lambda *a, **k: None)

    lever = tmp_path / "source-override.txt"
    lever.write_text("local_pool", encoding="utf-8")
    monkeypatch.setenv(mx.ENV_SOURCE_OVERRIDE_FILE, str(lever))

    def _never(*a, **k):
        raise AssertionError("при откате в Карман не ходим")

    monkeypatch.setattr(km, "take_account", _never)

    called = {}

    def _local(accounts, **kwargs):
        called["local"] = True
        return {"ok": True, "content": "{}", "source": mx.SOURCE_LOCAL_POOL}

    monkeypatch.setattr(mx, "_chat_local_pool", _local)
    monkeypatch.setattr(mx, "_chat_leased", _never)

    result = mx.chat(system="S", user="U", posts=1)

    assert result["ok"] is True
    assert called.get("local") is True


def test_karman_first_then_reserve(monkeypatch, tmp_path):
    """Карман — первый; при честной пустоте — резерв (локальный пул)."""
    _lease_env(monkeypatch)
    _pool_ready(monkeypatch, tmp_path)
    _account(tmp_path, "acc5", email="54@id45d.myjino.ru")
    monkeypatch.setenv(mx.ENV_ACCOUNTS_DIR, str(tmp_path))
    monkeypatch.setattr(mx, "record_usage", lambda *a, **k: None)
    lever = tmp_path / "source-override.txt"
    lever.write_text("karman_then_local", encoding="utf-8")
    monkeypatch.setenv(mx.ENV_SOURCE_OVERRIDE_FILE, str(lever))

    order = []

    def _leased(accounts, **kwargs):
        order.append("karman")
        return {"ok": False, "reason": "accounts_exhausted", "detail": "у Кармана нет аккаунтов"}

    def _local(accounts, **kwargs):
        order.append("local")
        return {"ok": True, "content": "{}", "source": mx.SOURCE_LOCAL_POOL}

    monkeypatch.setattr(mx, "_chat_leased", _leased)
    monkeypatch.setattr(mx, "_chat_local_pool", _local)

    result = mx.chat(system="S", user="U", posts=1)

    assert result["ok"] is True
    assert order == ["karman", "local"]


def test_lease_writes_source_into_usage_journal(monkeypatch, tmp_path):
    """В журнале расхода видно, что аккаунт взят у Кармана (и какой это id)."""
    _lease_env(monkeypatch)
    _account(tmp_path, "acc5", email="54@id45d.myjino.ru", karman_id=67)
    monkeypatch.setenv(mx.ENV_ACCOUNTS_DIR, str(tmp_path))
    rows = []

    def _record(account, **kwargs):
        rows.append(kwargs)

    monkeypatch.setattr(mx, "record_usage", _record)
    monkeypatch.setattr(mx, "_ensure_points", lambda account: True)
    monkeypatch.setattr(mx, "_report_activation_once", lambda account: None)
    monkeypatch.setattr(
        mx,
        "run_classification",
        lambda account, **kwargs: (True, "{}", {"model": "MiniMax-M3.1-Flash", "usage": {}}),
    )
    # Рабочая область: аккаунт, который Карман уже выдал (karman_id = 67).
    leased = mx.MinimaxAccount(
        name="acc5", root=tmp_path / "acc5", email="54@id45d.myjino.ru", karman_id=67
    )
    monkeypatch.setattr(mx, "_work_area_account", lambda accounts: leased)

    mx._chat_leased([], system="S", user="U", posts=1)

    assert rows, "журнал расхода не записан"
    assert rows[0].get("source") == mx.SOURCE_KARMAN_LEASE
    assert str(rows[0].get("pool_account")) == "67"
