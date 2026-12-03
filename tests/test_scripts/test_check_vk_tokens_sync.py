"""Гейт env ↔ БД по значениям VK-токенов (P288): контракт кодов возврата.

**Что держит этот тест.** Гейт — про «не смог посмотреть» ≠ «сошлось»:

* ``0`` — значения одноимённых токенов env и БД совпали;
* ``1`` — разошлись (факт, который надо разбирать);
* ``2`` — проверка **не выполнена**: БД недоступна или env не загрузился.

Молчаливый ``0`` там, где проверки не было, означал бы ложь: именно так ложь
«токен отозван» и доехала до владельца 03.12 (протухшее значение в env при
живом значении в БД). Поэтому «не смог» — отдельный код, а не «сошлось».

И второе: **значения токенов не печатаются нигде** — только отпечатки
``sha256[:8]``. Секрет в выводе уезжает потом в тикет и в чат.

Проверка идёт через сам скрипт (``scripts/check_vk_tokens_sync.py``): тест
проверяет поведение, а не устройство.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import check_vk_tokens_sync as gate  # noqa: E402

ENV_VALSTAN = "secret-env-value-valstan"
ENV_VITA = "secret-env-value-vita"
DB_VALSTAN = "secret-db-value-valstan"
DB_VITA = "secret-db-value-vita"


def _run(monkeypatch, capsys, env_tokens, db_tokens=None, db_error=None) -> tuple[int, str]:
    """Прогнать гейт с подставленными env и БД. Возвращает ``(код, вывод)``."""
    monkeypatch.setattr(gate, "_env_tokens", lambda: dict(env_tokens))

    async def _fake_db():
        if db_error is not None:
            raise db_error
        return dict(db_tokens or {})

    monkeypatch.setattr(gate, "_db_tokens", _fake_db)
    code = asyncio.run(gate._run("(тест)"))
    return code, capsys.readouterr().out


class TestExitCodes:
    def test_zero_when_values_match(self, monkeypatch, capsys) -> None:
        """Совпадение значений — код 0."""
        code, out = _run(
            monkeypatch,
            capsys,
            {"VALSTAN": ENV_VALSTAN, "VITA": ENV_VITA},
            {"VALSTAN": ENV_VALSTAN, "VITA": ENV_VITA},
        )
        assert code == 0
        assert "расхождений нет" in out

    def test_one_on_divergence(self, monkeypatch, capsys) -> None:
        """Протухшее значение в env при живом в БД — код 1."""
        code, out = _run(
            monkeypatch,
            capsys,
            {"VALSTAN": ENV_VALSTAN, "VITA": ENV_VITA},
            {"VALSTAN": DB_VALSTAN, "VITA": ENV_VITA},
        )
        assert code == 1
        assert "РАСХОЖДЕНИЕ" in out
        assert "VALSTAN" in out

    def test_two_when_db_unavailable(self, monkeypatch, capsys) -> None:
        """БД недоступна — код 2, а не 0 («не смог посмотреть» ≠ «сошлось»)."""
        code, out = _run(
            monkeypatch,
            capsys,
            {"VALSTAN": ENV_VALSTAN},
            db_error=RuntimeError("connection refused"),
        )
        assert code == 2
        assert "РАСХОЖДЕНИЕ" not in out

    def test_two_when_env_has_no_tokens(self, monkeypatch, capsys) -> None:
        """В env нет ни одного токена — сверять нечего, проверка не выполнена."""
        code, out = _run(monkeypatch, capsys, {}, {"VALSTAN": DB_VALSTAN})
        assert code == 2
        assert "ИТОГ" not in out


class TestNonErrors:
    def test_name_only_in_db_is_not_an_error(self, monkeypatch, capsys) -> None:
        """MAMA живёт только в БД (решение владельца 03.12) — это не расхождение."""
        code, out = _run(
            monkeypatch,
            capsys,
            {"VALSTAN": ENV_VALSTAN},
            {"VALSTAN": ENV_VALSTAN, "MAMA": "secret-db-value-mama"},
        )
        assert code == 0
        assert "MAMA" in out
        assert "только в БД" in out

    def test_name_only_in_env_is_not_an_error(self, monkeypatch, capsys) -> None:
        """Имя только в env — env дополняет БД, это не расхождение."""
        code, out = _run(
            monkeypatch,
            capsys,
            {"VALSTAN": ENV_VALSTAN, "OLGA": "secret-env-value-olga"},
            {"VALSTAN": ENV_VALSTAN},
        )
        assert code == 0
        assert "только в env" in out

    def test_blank_db_value_is_not_a_divergence(self, monkeypatch, capsys) -> None:
        """В БД значение пустое — сверять нечего, пробел закроет env."""
        code, out = _run(
            monkeypatch,
            capsys,
            {"VALSTAN": ENV_VALSTAN},
            {"VALSTAN": "", "VITA": ENV_VITA},
        )
        assert code == 0
        assert "без значения" in out
        assert "РАСХОЖДЕНИЕ" not in out


class TestNoSecretsInOutput:
    def test_report_has_fingerprints_not_values(self, monkeypatch, capsys) -> None:
        """В отчёте — только отпечатки; сами значения не печатаются нигде."""
        code, out = _run(
            monkeypatch,
            capsys,
            {"VALSTAN": ENV_VALSTAN, "VITA": ENV_VITA},
            {"VALSTAN": DB_VALSTAN, "VITA": ENV_VITA, "MAMA": "secret-db-value-mama"},
        )
        assert code == 1
        for secret in (ENV_VALSTAN, ENV_VITA, DB_VALSTAN, "secret-db-value-mama"):
            assert secret not in out
        # Отпечатки — на месте: по ним значение отличить можно, а раскрыть нет.
        assert gate.fingerprint(DB_VALSTAN) in out
        assert gate.fingerprint(ENV_VALSTAN) in out

    def test_fingerprint_is_stable_and_short(self) -> None:
        """Отпечаток — sha256[:8]: стабильный, короткий, без самого значения."""
        fp = gate.fingerprint(ENV_VALSTAN)
        assert len(fp) == 8
        assert fp == gate.fingerprint(ENV_VALSTAN)
        assert ENV_VALSTAN not in fp
