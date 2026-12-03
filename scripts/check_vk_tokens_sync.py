#!/usr/bin/env python3
"""Гейт расхождения env ↔ БД по ЗНАЧЕНИЯМ одноимённых VK-токенов (P288).

Зачем. 03.12 выяснилось, что «аккаунт отозван» — это было **неправдой**: в env
лежало протухшее значение токена ``VALSTAN``, а рабочий токен владельца лежал в
БД (БД — единый источник для роутера, env дополняет его). Скрипты, читающие
``config.runtime.VK_TOKENS`` напрямую, брали мёртвое значение и объявляли
«отозванным» живой аккаунт. Ложь уехала в документы, в коммит и в ответ
владельцу.

Этот гейт ловит **расхождение по значению** одноимённых токенов: если env и БД
говорят разное про одно и то же имя — флаг. Проверка читает только и сравнивает
**отпечатки** ``sha256[:8]``: значения токенов не печатаются никогда — ни в
лог, ни в чат, ни в git (как в ``scripts/check_vk_token.py``).

Что ошибкой **не** считается (решения владельца):

* имя есть только в env — env дополняет БД (``TokenPolicy._user_tokens``);
* имя есть только в БД — например ``MAMA``: решение владельца 03.12, MAMA живёт
  только в БД, в env его не кладём.

Запуск (на боевой машине):

    .\\venv\\Scripts\\python.exe scripts\\check_vk_tokens_sync.py

env-файл берётся из ``SETKA_ENV_FILES`` (как у остальных скриптов стенда), иначе
— ``config/local-stand.env``. Значения секретов не печатаются никогда.

Коды возврата:

* ``0`` — расхождений нет;
* ``1`` — расхождение значений (факт, который надо разбирать);
* ``2`` — **не смог проверить** (БД недоступна, env не загрузился, токенов в env
  нет). «Не смог посмотреть» ≠ «сошлось»: молчаливый ``0`` там, где проверки
  не было, означал бы ложь (тем же правилом живёт ``scripts/pending_gate.py``).
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import sys
from pathlib import Path
from typing import Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def fingerprint(value: str) -> str:
    """Отпечаток значения: ``sha256[:8]`` — как в ``scripts/check_vk_token.py``."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


def _prepare_env() -> str:
    """Подгрузить env-файлы стенда. Возвращает путь файла (без значений).

    Порядок важен: ``config.runtime`` и ``database.connection`` читают
    окружение **при импорте**, поэтому env должен быть подгружен раньше них.
    """
    try:
        from infra.windows.local_env import ENV_FILES_VAR, load_local_env
    except Exception:  # pragma: no cover — не Windows-стенд
        return "(infra.windows.local_env недоступен — берётся только окружение)"

    used = (os.getenv(ENV_FILES_VAR) or "").strip()
    if not used:
        default = REPO_ROOT / "config" / "local-stand.env"
        if default.is_file():
            os.environ[ENV_FILES_VAR] = str(default)
            used = str(default)
    load_local_env()
    return used or "(не задан — берётся только то, что есть в окружении)"


def _env_tokens() -> Dict[str, str]:
    """``{имя: значение}`` из env (``config.runtime.VK_TOKENS``)."""
    from config.runtime import VK_TOKENS

    return {str(name).upper(): str(value) for name, value in (VK_TOKENS or {}).items() if value}


async def _db_tokens() -> Dict[str, str]:
    """``{имя: значение}`` user-токенов из БД (``vk_tokens``, ``community_id IS NULL``).

    Community-токены не сверяются: в env их нет и быть не может — там только
    аккаунтные токены (``VK_TOKEN_*``).
    """
    from sqlalchemy import select

    from database.connection import AsyncSessionLocal
    from database.models import VKToken

    async with AsyncSessionLocal() as session:
        result = await session.execute(select(VKToken).where(VKToken.community_id.is_(None)))
        rows = list(result.scalars())
    return {str(row.name).upper(): str(row.token or "") for row in rows}


def _compare(
    env_tokens: Dict[str, str], db_tokens: Dict[str, str]
) -> Tuple[List[Tuple[str, str, str]], List[str], List[str], List[str]]:
    """Разобрать расхождения.

    Returns:
        ``(расхождения, только_в_env, только_в_бд, без_значения_в_бд)``, где
        расхождение — тройка ``(имя, отпечаток_env, отпечаток_бд)``.

    Строка БД с **пустым** значением не считается расхождением: значения там
    нет — сверять нечего, и пробел закроет env (``_user_tokens`` берёт из БД
    непустые значения, остальные — из env). Такое имя попадает в
    «без значения в БД», а не в «расхождение».
    """
    mismatches: List[Tuple[str, str, str]] = []
    blank_db: List[str] = []
    for name in sorted(set(env_tokens) & set(db_tokens)):
        if not db_tokens[name]:
            blank_db.append(name)
            continue
        env_fp = fingerprint(env_tokens[name])
        db_fp = fingerprint(db_tokens[name])
        if env_fp != db_fp:
            mismatches.append((name, env_fp, db_fp))
    only_env = sorted(set(env_tokens) - set(db_tokens))
    only_db = sorted(set(db_tokens) - set(env_tokens))
    return mismatches, only_env, only_db, blank_db


def _render(
    env_tokens: Dict[str, str],
    db_tokens: Dict[str, str],
    mismatches: List[Tuple[str, str, str]],
    only_env: List[str],
    only_db: List[str],
    blank_db: List[str],
    env_file: str,
) -> str:
    """Человекочитаемый отчёт. Значения токенов не печатаются — только отпечатки."""
    lines: List[str] = []
    lines.append("=== VK-токены: env ↔ БД (гейт P288) ===")
    lines.append(f"env-файл: {env_file}")
    lines.append(f"env-токенов: {len(env_tokens)} · в БД (user): {len(db_tokens)}")
    lines.append("")

    common = sorted(set(env_tokens) & set(db_tokens))
    same = [n for n in common if n not in {m[0] for m in mismatches} and db_tokens.get(n)]
    lines.append(f"совпали по значению ({len(same)}):")
    for name in same:
        lines.append(f"  {name:<12} fp={fingerprint(env_tokens[name])}")
    lines.append("")

    lines.append(f"расхождение значений ({len(mismatches)}):")
    if mismatches:
        for name, env_fp, db_fp in mismatches:
            lines.append(f"  ! {name:<12} env fp={env_fp} / БД fp={db_fp}")
    else:
        lines.append("  —")
    lines.append("")

    lines.append(f"только в env ({len(only_env)}) — не ошибка (env дополняет БД):")
    for name in only_env:
        lines.append(f"  {name:<12} fp={fingerprint(env_tokens[name])}")
    if not only_env:
        lines.append("  —")
    lines.append("")

    lines.append(f"только в БД ({len(only_db)}) — не ошибка (MAMA живёт только в БД):")
    for name in only_db:
        fp = fingerprint(db_tokens[name]) if db_tokens.get(name) else "—"
        lines.append(f"  {name:<12} fp={fp}")
    if not only_db:
        lines.append("  —")
    lines.append("")

    lines.append(f"в БД без значения ({len(blank_db)}) — сверять нечего:")
    for name in blank_db:
        lines.append(f"  {name:<12} (значение в БД пустое)")
    if not blank_db:
        lines.append("  —")
    lines.append("")

    if mismatches:
        lines.append("ИТОГ: РАСХОЖДЕНИЕ — значения одноимённых токенов env и БД разошлись.")
    else:
        lines.append("ИТОГ: расхождений нет.")
    return "\n".join(lines)


async def _run(env_file: str) -> int:
    env_tokens = _env_tokens()
    if not env_tokens:
        print(
            "check-vk-tokens-sync: в env нет ни одного VK-токена — сверять нечего.\n"
            "Проверка НЕ выполнена (код 2): «не смог посмотреть» ≠ «сошлось».",
            file=sys.stderr,
        )
        return 2

    try:
        db_tokens = await _db_tokens()
    except Exception as exc:  # noqa: BLE001 — гейт обязан отличать «не смог» от «сошлось»
        print(
            "check-vk-tokens-sync: БД недоступна (%s: %s).\n"
            "Проверка НЕ выполнена (код 2): «не смог посмотреть» ≠ «сошлось»."
            % (type(exc).__name__, exc),
            file=sys.stderr,
        )
        return 2

    mismatches, only_env, only_db, blank_db = _compare(env_tokens, db_tokens)
    print(_render(env_tokens, db_tokens, mismatches, only_env, only_db, blank_db, env_file))
    return 1 if mismatches else 0


def main() -> int:
    env_file = _prepare_env()
    try:
        return asyncio.run(_run(env_file))
    except Exception as exc:  # noqa: BLE001 — CLI-утилита, а не часть приложения
        print(
            "check-vk-tokens-sync: не смог отработать (%s: %s)" % (type(exc).__name__, exc),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
