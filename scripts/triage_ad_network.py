#!/usr/bin/env python3
"""Разбор накопившихся предложенных постов сети (промт КАРМАНА #282).

Владелец не успевает отсматривать предложку. Этот скрипт — ручной запуск того
же разбора, который идёт по расписанию (``beat``: ``triage-ad-network``):
берёт накопившиеся предложки, судит их нейросетью по файлу правил
(``rules/ad_network.md``) и разводит по исходам — рекламная заявка уходит в
переписку с автором, мусор отклоняется сразу, обычный пост идёт по общим
правилам, спорное ждёт человека.

**Каждая предложка — платный вызов модели**, поэтому по умолчанию берётся
порция (``--limit``), а старые идут первыми: backlog важнее свежего.

Команды:

    python scripts/triage_ad_network.py --run 30     # разобрать накопившиеся
    python scripts/triage_ad_network.py --dry-run 30  # только вердикты, ничего не пишем
    python scripts/triage_ad_network.py --pending 30  # показать, что ждёт разбора
    python scripts/triage_ad_network.py --stats       # сводка по разбору
    python scripts/triage_ad_network.py --dialogs 20  # шаг переписки по диалогам
    python scripts/triage_ad_network.py --rules       # состояние файла правил

**Прогон на боевой базе трогает данные** (ставит вердикты, отклоняет мусор,
начинает переписку с авторами), поэтому на проде он идёт по расписанию, а не
руками.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# noqa: F401 — импорт регистрирует модели в SQLAlchemy-registry.
from database import models  # noqa: F401,E402
from database.connection import AsyncSessionLocal  # noqa: E402
from modules.ad_network import dialog as dialog_mod  # noqa: E402
from modules.ad_network import rules as rules_mod  # noqa: E402
from modules.ad_network import triage as triage_mod  # noqa: E402


async def _run(limit: int) -> None:
    async with AsyncSessionLocal() as session:
        stats = await triage_mod.triage_pending(session, limit=limit)
    print(json.dumps(stats, ensure_ascii=False, indent=2))


async def _dry_run(limit: int) -> None:
    """Холстой разбор: только вердикты, ничего не пишем (ни в базу, ни автору).

    Единственный безопасный способ примерить разбор на боевой базе: ни одного
    изменения, ни одного сообщения живому человеку.
    """
    async with AsyncSessionLocal() as session:
        rows = await triage_mod.pending_requests(session, limit=limit)
        out = []
        for request in rows:
            result = await triage_mod.triage_request(session, request, dry_run=True)
            out.append(
                {
                    "id": request.id,
                    "community": request.community_name,
                    "author": request.author_name,
                    "text": (request.text_snapshot or "")[:400],
                    "outcome": result.get("outcome"),
                    "reason": result.get("reason"),
                    "confidence": result.get("confidence"),
                    "skipped": result.get("skipped"),
                }
            )
    print(json.dumps(out, ensure_ascii=False, indent=2))


async def _pending(limit: int) -> None:
    async with AsyncSessionLocal() as session:
        rows = await triage_mod.pending_requests(session, limit=limit)
        out = [
            {
                "id": r.id,
                "community": r.community_name,
                "author": r.author_name,
                "detected_at": r.detected_at.isoformat() if r.detected_at else None,
                "text": (r.text_snapshot or "")[:300],
            }
            for r in rows
        ]
    print(json.dumps(out, ensure_ascii=False, indent=2))


async def _stats() -> None:
    async with AsyncSessionLocal() as session:
        out = await triage_mod.triage_stats(session)
    out["rules"] = rules_mod.learned_rules_state()
    out["learned_file"] = str(rules_mod.get_learned_rules_path())
    print(json.dumps(out, ensure_ascii=False, indent=2))


async def _dialogs(limit: int) -> None:
    async with AsyncSessionLocal() as session:
        out = await dialog_mod.run_pending_dialogues(session, limit=limit)
    print(json.dumps(out, ensure_ascii=False, indent=2))


def _rules() -> None:
    base = rules_mod.load_base_rules()
    learned = rules_mod.load_learned_rules()
    print(
        json.dumps(
            {
                "base_chars": len(base),
                "base_version": rules_mod.rules_version(base),
                "learned_file": str(rules_mod.get_learned_rules_path()),
                "learned": learned,
                "state": rules_mod.learned_rules_state(),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Разбор предложенных постов рекламной сети")
    ap.add_argument("--run", type=int, metavar="N", help="разобрать N накопившихся предложек")
    ap.add_argument(
        "--dry-run",
        type=int,
        metavar="N",
        help="холстой разбор: только вердикты, без записи в базу и без сообщений автору",
    )
    ap.add_argument("--pending", type=int, metavar="N", help="показать N предложек, ждущих разбора")
    ap.add_argument("--dialogs", type=int, metavar="N", help="шаг переписки по N диалогам")
    ap.add_argument("--stats", action="store_true", help="сводка по разбору")
    ap.add_argument("--rules", action="store_true", help="состояние файла правил")
    args = ap.parse_args()

    if args.run:
        asyncio.run(_run(int(args.run)))
    elif args.dry_run:
        asyncio.run(_dry_run(int(args.dry_run)))
    elif args.pending:
        asyncio.run(_pending(int(args.pending)))
    elif args.dialogs:
        asyncio.run(_dialogs(int(args.dialogs)))
    elif args.stats:
        asyncio.run(_stats())
    elif args.rules:
        _rules()
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
