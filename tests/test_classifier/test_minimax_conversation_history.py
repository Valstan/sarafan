"""Отказ MiniMax «диалог не сохранился» — свой класс, повтор и никакой оплаты (P280).

**Что это за отказ.** CLI отвечает: «Conversation history could not be safely
updated. Please retry.» — модель при этом **отработала** (в журнале есть
``outputTokens`` и ``totalTokens``), а упал сам CLI, не сумев записать историю
диалога. Отказ **повторяемый**: свежая сессия чинит испорченное состояние.

**Почему это отдельный класс, а не ``engine_failed``.** Общий класс отправлял
чанк в **платный DeepSeek** (ADR-0015) — то есть мы платили за отказ, который
лечится бесплатным повтором. Замер 02.12: 15:52:23 (``ad_judge``, 17,5 с) и
17:29:37 (``headless``, 20 постов, 47 с) — два таких отказа за день.

**Что здесь стережётся.**

1. Отказ узнаётся по тексту детали и получает **своё** имя класса.
2. Движок делает **один** повтор со сбросом состояния CLI — ровно как при сбое
   по памяти: виновато состояние диалога, а не аккаунт.
3. Повтор делается **внутри той же аренды слота**, поэтому потолок жизни слота
   обязан пережить обе попытки (иначе слот протухнет посреди повтора и в это
   окно влезет ещё один вызов — P277).
4. За такой отказ **не платим**: повтор уже отработал внутри движка (решение
   владельца 02.12: «не платить, лечить повтором»).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from modules import minimax_capacity as capacity
from modules import minimax_engine as mx

HISTORY_ERROR = "Conversation history could not be safely updated. Please retry."


def _area(tmp_path: Path, *, junk_bytes: int = 0) -> mx.MinimaxAccount:
    """Рабочая область с токен-стором и (по желанию) мусором в состоянии."""
    root = tmp_path / "work"
    auth = root / "data" / "auth" / "prod" / "en" / "mcode-public" / "auth.json"
    auth.parent.mkdir(parents=True, exist_ok=True)
    auth.write_text(json.dumps({"schemaVersion": 1, "records": {}}), encoding="utf-8")
    (root / "config").mkdir(parents=True, exist_ok=True)
    if junk_bytes:
        junk = root / "data" / "v2" / "sessions" / "s1"
        junk.mkdir(parents=True, exist_ok=True)
        (junk / "session.log").write_bytes(b"x" * junk_bytes)
    return mx.MinimaxAccount(name="work", root=root, email="a@example.com")


def _fake_proc(returncode: int, stdout: str = "", stderr: str = ""):
    class _Proc:
        def __init__(self):
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    return _Proc()


def _history_payload(message: str = HISTORY_ERROR) -> str:
    """Ответ CLI: модель отработала, но история диалога не сохранилась."""
    return json.dumps(
        {
            "type": "exec.result",
            "status": "failed",
            "error": {"message": message},
            "usage": {"outputTokens": 195, "totalTokens": 1200},
        }
    )


def _ok_payload() -> str:
    return json.dumps(
        {"type": "exec.result", "status": "succeeded", "output": '{"verdicts": []}'}
    )


def test_history_failure_has_its_own_reason():
    """Отказ «диалог не сохранился» — не общий ``engine_failed``."""
    assert mx._classify_failure(HISTORY_ERROR) == "conversation_history"
    assert mx.REASON_CONVERSATION_HISTORY == "conversation_history"
    # Остальные классы не должны потеряться из-за нового маркера.
    assert mx._classify_failure("insufficient balance") == "quota_exhausted"
    assert mx._classify_failure("Sign in to MiniMax") == "auth_expired"
    assert mx._classify_failure("JavaScript heap out of memory") == "engine_oom"


def test_history_failure_is_retried_once_after_state_reset(tmp_path, monkeypatch):
    """Первый вызов — «диалог не сохранился»: сброс состояния и **один** повтор."""
    monkeypatch.setenv(mx.ENV_CLI, sys.executable)
    monkeypatch.setenv(capacity.ENV_ENABLED, "0")
    account = _area(tmp_path, junk_bytes=1024)
    junk = account.data_dir / "v2" / "sessions" / "s1" / "session.log"
    calls = []

    def _run(cmd, **kwargs):
        calls.append(cmd)
        if len(calls) == 1:
            return _fake_proc(1, stdout=_history_payload())
        return _fake_proc(0, stdout=_ok_payload())

    monkeypatch.setattr(subprocess, "run", _run)

    ok, _content, _details = mx.run_classification(
        account, system="S", user="U", task="T"
    )

    assert ok is True, "после сброса состояния повтор должен удаться"
    assert len(calls) == 2, "повтор ровно один"
    assert not junk.exists(), "перед повтором состояние CLI должно быть сброшено"


def test_history_failure_is_not_retried_twice(tmp_path, monkeypatch):
    """Повтор не помог — второй раз не повторяем: отказ уходит вверх."""
    monkeypatch.setenv(mx.ENV_CLI, sys.executable)
    monkeypatch.setenv(capacity.ENV_ENABLED, "0")
    calls = []

    def _run(cmd, **kwargs):
        calls.append(cmd)
        return _fake_proc(1, stdout=_history_payload())

    monkeypatch.setattr(subprocess, "run", _run)

    ok, _content, details = mx.run_classification(
        _area(tmp_path), system="S", user="U", task="T"
    )

    assert ok is False
    assert len(calls) == 2, "повтор ровно один — дальше это уже не лечится"
    assert details.get("reason") == "conversation_history"
    assert HISTORY_ERROR[:40] in str(details.get("detail") or "")


def test_history_failure_in_stderr_is_also_recognised(tmp_path, monkeypatch):
    """Текст может прийти в stderr, а не в JSON-ответе."""
    monkeypatch.setenv(mx.ENV_CLI, sys.executable)
    monkeypatch.setenv(capacity.ENV_ENABLED, "0")
    calls = []

    def _run(cmd, **kwargs):
        calls.append(cmd)
        if len(calls) == 1:
            return _fake_proc(1, stderr=HISTORY_ERROR)
        return _fake_proc(0, stdout=_ok_payload())

    monkeypatch.setattr(subprocess, "run", _run)

    ok, _content, _details = mx.run_classification(
        _area(tmp_path), system="S", user="U", task="T"
    )

    assert ok is True
    assert len(calls) == 2


def test_self_healed_reasons_are_not_paid_for():
    """Отказ, который движок чинит сам, — в списке «не платим»."""
    assert mx.REASON_CONVERSATION_HISTORY in mx.SELF_HEALED_REASONS


def test_slot_ttl_covers_two_attempts(monkeypatch):
    """Потолок жизни слота переживает **две** попытки вызова.

    Повтор делается внутри той же аренды: потолок, посчитанный на одну
    попытку, протухал бы посреди повтора, и в это окно влез бы ещё один
    вызов — ровно та неразобранность, ради которой починка ёмкости и делалась.
    """
    monkeypatch.setenv("MINIMAX_PUBLISH_TIMEOUT", "300")
    monkeypatch.delenv(capacity.ENV_SLOT_TTL_SECONDS, raising=False)

    one = capacity.slot_ttl_seconds(attempts=1)
    two = capacity.slot_ttl_seconds(attempts=2)

    per_attempt = capacity.call_timeout_seconds() + capacity.CALL_ATTEMPT_OVERHEAD_SECONDS
    assert one >= per_attempt + capacity.SLOT_TTL_MARGIN_SECONDS
    assert two >= 2 * per_attempt + capacity.SLOT_TTL_MARGIN_SECONDS
    assert two > one


def test_slot_ttl_uses_the_call_timeout_of_this_call(monkeypatch):
    """Потолок считается от потолка **этой** попытки, а не только общего."""
    monkeypatch.setenv("MINIMAX_PUBLISH_TIMEOUT", "300")
    monkeypatch.delenv(capacity.ENV_SLOT_TTL_SECONDS, raising=False)

    ttl = capacity.slot_ttl_seconds(attempts=2, call_timeout=600)

    assert ttl >= 2 * (600 + capacity.CALL_ATTEMPT_OVERHEAD_SECONDS) + capacity.SLOT_TTL_MARGIN_SECONDS
