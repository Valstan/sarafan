#!/usr/bin/env python3
"""Перепроверка доноров района: «свой район или не его» (P229).

**Что это.** Разбор по ``modules/region_locality.py``: у каждого донора района
определяется, чей он район — по городу сообщества (VK), а при неизвестном городе
— по названию. Вердикта три: «свой», «не его» (с названием настоящего района)
и «не знаю» (город неизвестен — решение за человеком).

**Зачем.** 28.11 владелец увидел в ленте Опаринского района публикацию из
чужого района: группа «Стрельский сельский Дом Культуры» стояла в пуле
``oparino``, а её город — «Стрелка», **Вадский район, Нижегородская область**.
Проверка по названию её пропускала («Стрельский» похож на «Стрельская»);
проверка по городу — нет.

**Что делает.** Ничего не пишет по умолчанию — только считает и печатает. С
``--apply`` выключает (``is_active=False`` + ``disabled_reason``) те строки,
где вердикт «не его». «Не знаю» не выключается никогда: «не знаю» ≠ «чужая».

Запуск (на боевой машине, где живёт env и VK-токен)::

    .\\venv\\Scripts\\python.exe scripts\\audit_region_donors.py --region-code oparino,mi
    .\\venv\\Scripts\\python.exe scripts\\audit_region_donors.py --region-code oparino --apply

    --region-code КОДЫ   что разбирать (через запятую; по умолчанию — все активные)
    --json               вывод в JSON
    --apply              выключить доноров с вердиктом «не его»
    --reason ПРИЧИНА     disabled_reason для выключаемых (по умолчанию not_local_region)
    --include-inactive   разбирать и выключенные сообщества
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from modules.region_locality import VERDICT_FOREIGN, VERDICT_OWN  # noqa: E402

#: Причина для выключенного донора чужого района.
REASON_NOT_LOCAL = "not_local_region"

#: Машинный файл с окружением локального стенда (в git не едет). На боевой
#: машине переменные приходят из env-файла сервиса, и этот шаг не нужен.
LOCAL_ENV_PATH = Path(__file__).resolve().parent.parent / "config" / "local-stand.env"


def _load_local_env() -> None:
    """Подставить локальный env, если переменных в окружении нет."""
    import os

    if os.getenv("DATABASE_URL"):
        return
    if not LOCAL_ENV_PATH.exists():
        return
    for raw in LOCAL_ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


_load_local_env()

_VERDICT_LABEL = {
    VERDICT_OWN: "свой",
    VERDICT_FOREIGN: "не его",
    "unknown": "не знаю",
}


async def _api_call(session: Any) -> Any:
    """VK-клиент с живым READ-токеном (или ``None``, если токенов нет)."""
    try:
        from modules.vk_monitor.vk_client import VKClient
        from modules.vk_token_router import pick_healthy_read_token

        candidate = await pick_healthy_read_token(session)
    except Exception as exc:  # noqa: BLE001 — без VK вердиктов не будет
        print("! VK-токен недоступен: %s" % exc, file=sys.stderr)
        return None
    if not candidate:
        print("! VK-токен недоступен — вердикты только по названию", file=sys.stderr)
        return None
    return VKClient(token=candidate.token).api_call


async def _run(
    region_codes: List[str],
    *,
    apply: bool,
    reason: str,
    include_inactive: bool,
) -> Dict[str, Any]:
    from sqlalchemy import select

    from database.connection import AsyncSessionLocal
    from database.models import Community
    from modules.region_locality import audit_region_donors

    async with AsyncSessionLocal() as session:
        api_call = await _api_call(session)
        report = await audit_region_donors(
            session,
            api_call,
            region_codes,
            only_active=not include_inactive,
        )
        written: List[Dict[str, Any]] = []
        if apply:
            foreign_ids = [
                int(e["row_id"])
                for block in report.get("regions", {}).values()
                for e in block.get("entries", [])
                if e.get("verdict") == VERDICT_FOREIGN
            ]
            if foreign_ids:
                now = datetime.utcnow()
                rows = list(
                    (await session.execute(select(Community).where(Community.id.in_(foreign_ids))))
                    .scalars()
                    .all()
                )
                for row in rows:
                    row.is_active = False
                    row.disabled_at = now
                    row.disabled_reason = reason
                    written.append(
                        {
                            "row_id": int(row.id),
                            "vk_id": abs(int(row.vk_id or 0)),
                            "name": str(row.name or ""),
                        }
                    )
                await session.commit()
        return {"report": report, "written": written}


def _print_text(report: Dict[str, Any], written: List[Dict[str, Any]]) -> None:
    for code, block in (report.get("regions") or {}).items():
        counts = block.get("counts") or {}
        print(
            "=" * 100
            + "\n%s — %s (наш район: %s / %s)"
            % (
                code,
                block.get("region_name"),
                block.get("own_raion") or "?",
                block.get("own_oblast") or "?",
            )
        )
        print(
            "   свой: %d, не его: %d, не знаю: %d"
            % (counts.get("own", 0), counts.get("foreign", 0), counts.get("unknown", 0))
        )
        for e in block.get("entries", []):
            if e.get("verdict") == VERDICT_OWN:
                continue
            print(
                "   [%-7s] id=%-6d vk=%-12d %-9s %-34s | %s"
                % (
                    _VERDICT_LABEL.get(e.get("verdict"), e.get("verdict")),
                    e["row_id"],
                    e["vk_id"],
                    e["category"],
                    (e.get("name") or "")[:34],
                    e.get("reason") or "",
                )
            )
    if written:
        print("\n[WRITTEN] выключено: %d" % len(written))
        for w in written:
            print("  id=%-6d vk=%-12d %s" % (w["row_id"], w["vk_id"], w["name"][:60]))
    else:
        print("\n[DRY-RUN] ничего не записано (для записи — --apply)")


async def _all_region_codes() -> List[str]:
    from sqlalchemy import select

    from database.connection import AsyncSessionLocal
    from database.models import Region

    async with AsyncSessionLocal() as session:
        rows = (
            (await session.execute(select(Region.code).where(Region.is_active.is_(True))))
            .scalars()
            .all()
        )
    return [str(r) for r in rows]


def main() -> int:
    ap = argparse.ArgumentParser(description="Перепроверка доноров: свой район или не его")
    ap.add_argument("--region-code", default="", help="коды регионов через запятую")
    ap.add_argument("--json", action="store_true", help="вывод в JSON")
    ap.add_argument("--apply", action="store_true", help="выключить доноров «не его»")
    ap.add_argument("--reason", default=REASON_NOT_LOCAL, help="disabled_reason")
    ap.add_argument("--include-inactive", action="store_true", help="и выключенные")
    args = ap.parse_args()

    codes = [c.strip() for c in (args.region_code or "").split(",") if c.strip()]
    if not codes:
        codes = asyncio.run(_all_region_codes())

    try:
        result = asyncio.run(
            _run(
                codes,
                apply=args.apply,
                reason=args.reason,
                include_inactive=args.include_inactive,
            )
        )
    except Exception as exc:  # noqa: BLE001 — CLI-утилита
        print("FATAL: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    else:
        _print_text(result["report"], result["written"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
