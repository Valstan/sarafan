#!/usr/bin/env python3
"""Завести community-ключ новой группы в БД (``vk_tokens``) и проверить его.

Значение ключа **не передаётся аргументом и не печатается**: скрипт читает его
из файла (путь — аргумент), проверяет живым запросом к VK, пишет строку в БД и
удаляет файл. Наружу — только маска.

Порядок (это то, что делает владелец после создания группы):

1. владелец кладёт значение ключа в файл ``temp/comm_token_<код>.txt``;
2. ``python scripts/add_community_token.py temp/comm_token_<код>.txt <group_id>``;
3. значение ключа в чат не высылается — наружу уходит только маска и права.

``<group_id>`` — положительный id группы из VK (без минуса). Имя строки в БД:
``COMM_<group_id>``.

**Запись в боевую базу — гейт #025:** скрипт пишет в базу, к которой подключено
приложение (``DATABASE_URL``); на боевой машине это боевая база, поэтому запуск
это прод-операция.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

#: Корень репозитория — без него скрипт из ``scripts/`` не видит проектные
#: модули (``database``, ``config``).
REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

#: VK через локальный прокси отдаёт SSLEOFError — api.vk.com идёт напрямую.
os.environ.setdefault("NO_PROXY", "api.vk.com,127.0.0.1,localhost")
os.environ.setdefault("no_proxy", os.environ["NO_PROXY"])

from infra.windows.local_env import load_local_env  # noqa: E402

load_local_env()  # noqa: E402

from sqlalchemy import select  # noqa: E402

from database.connection import AsyncSessionLocal  # noqa: E402
from database.models import VKToken  # noqa: E402

VK_API_VERSION = "5.199"


def mask(value: str) -> str:
    """Маска значения ключа: наружу — только «начало…конец»."""
    value = (value or "").strip()
    if len(value) <= 16:
        return "<короткий>"
    return value[:7] + "..." + value[-4:]


def fingerprint(value: str) -> str:
    """Отпечаток значения ключа (``sha256[:8]``) — для сверки без утечки."""
    import hashlib

    return hashlib.sha256((value or "").strip().encode("utf-8")).hexdigest()[:8]


def api(method: str, token: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Один вызов VK. Ошибка ВК — исключение (значение токена в текст не идёт)."""
    url = "https://api.vk.com/method/%s?access_token=%s&v=%s" % (
        method,
        urllib.parse.quote(token),
        VK_API_VERSION,
    )
    if params:
        url += "&" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=40) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_permissions(payload: Dict[str, Any]) -> List[str]:
    """Права ключа из ``groups.getTokenPermissions`` — ВК отдаёт их по-разному."""
    raw = (payload.get("response") or {}).get("permissions") or {}
    if isinstance(raw, dict):
        return sorted(raw.keys())
    out: List[str] = []
    for item in raw or []:
        if isinstance(item, dict):
            out.append(str(item.get("name") or item.get("type") or list(item.keys())[0]))
        else:
            out.append(str(item))
    return sorted(out)


async def add_token(token_file: str, community_id: int, *, delete_file: bool = True) -> int:
    """Прочитать ключ из файла, проверить его в VK и записать в ``vk_tokens``."""
    path = Path(token_file)
    if not path.exists():
        print("FATAL: нет файла с ключом: %s" % path, file=sys.stderr)
        return 2
    token = path.read_text(encoding="utf-8").strip()
    if not token:
        print("пустой файл токена", file=sys.stderr)
        return 2

    # 1. Проверка живым запросом VK.
    perms_payload = api("groups.getTokenPermissions", token)
    if "error" in perms_payload:
        print(
            "ключ не прошёл проверку VK: код %s" % perms_payload["error"].get("error_code"),
            file=sys.stderr,
        )
        if delete_file:
            path.unlink(missing_ok=True)
        return 2
    perms = parse_permissions(perms_payload)

    group_payload = api(
        "groups.getById",
        token,
        {"group_id": str(community_id), "fields": "name,screen_name,type,activity,wall"},
    )
    if "error" in group_payload:
        print(
            "ключ не видит свою группу: код %s" % group_payload["error"].get("error_code"),
            file=sys.stderr,
        )
        if delete_file:
            path.unlink(missing_ok=True)
        return 2
    groups = (group_payload.get("response") or {}).get("groups") or []
    if not groups:
        print("ключ не видит свою группу: ответ без групп", file=sys.stderr)
        if delete_file:
            path.unlink(missing_ok=True)
        return 2
    group = groups[0]

    print("ключ: %s (sha256[:8] = %s)" % (mask(token), fingerprint(token)))
    print("права VK: %s" % ", ".join(perms))
    print(
        "группа:   %s (id %s, %s, %s)"
        % (group.get("name"), group.get("id"), group.get("screen_name"), group.get("activity"))
    )

    # 2. Запись в БД (идемпотентно: существующая строка обновляется).
    name = "COMM_%d" % abs(community_id)
    async with AsyncSessionLocal() as session:
        row = (
            await session.execute(select(VKToken).where(VKToken.name == name))
        ).scalar_one_or_none()
        if row is None:
            row = VKToken(name=name)
            session.add(row)
            action = "создана"
        else:
            action = "обновлена"
        row.token = token
        row.community_id = abs(community_id)
        row.is_active = True
        row.validation_status = "valid"
        row.error_message = None
        row.disabled_until = None
        row.consecutive_errors = 0
        row.usage_type = "post"
        row.permissions = perms
        row.user_info = {
            "group_id": abs(community_id),
            "name": group.get("name"),
            "screen_name": group.get("screen_name"),
            "type": group.get("type"),
            "activity": group.get("activity"),
        }
        await session.commit()
        print("БД: строка %s %s (community_id=%s, active=True)" % (name, action, row.community_id))

    if delete_file:
        path.unlink(missing_ok=True)
        print("файл с ключом удалён")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Завести community-ключ группы в БД (значение — только из файла)"
    )
    parser.add_argument(
        "token_file", help="файл со значением ключа, напр. temp/comm_token_<код>.txt"
    )
    parser.add_argument("community_id", type=int, help="положительный id группы из VK")
    parser.add_argument(
        "--keep-file",
        action="store_true",
        help="не удалять файл с ключом после записи (по умолчанию удаляется)",
    )
    args = parser.parse_args()
    return asyncio.run(
        add_token(args.token_file, args.community_id, delete_file=not args.keep_file)
    )


if __name__ == "__main__":
    raise SystemExit(main())
