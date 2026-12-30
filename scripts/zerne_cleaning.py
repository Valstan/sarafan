#!/usr/bin/env python3
"""Собрать очередь чистки меток ZernoSP: где сеть уверенно спорит с вердиктом.

Запуск на боевой машине:

    .\\venv\\Scripts\\python.exe scripts\\zerne_cleaning.py --top 2000

Пишет ``classifier_run/zerne/cleaning_queue.json`` (путь — env
``ZERNE_CLEANING_QUEUE``). Оператор разбирает очередь в ленте
``/classifier`` в режиме «чистка меток».
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
if not (_ROOT / "config").is_dir():
    _ROOT = Path.cwd()
sys.path.insert(0, str(_ROOT))

from modules.classifier.zerne.cleaning import (  # noqa: E402
    DEFAULT_MIN_CONFIDENCE,
    build_candidates,
    save_queue,
)
from modules.classifier.zerne.corpus import fetch_labeled  # noqa: E402
from modules.classifier.zerne.sortpost import ZernoSP  # noqa: E402
from modules.prod_env import load_env_files  # noqa: E402
from scripts.zerne_train import attach_duplicate_context  # noqa: E402


async def build(args: argparse.Namespace) -> Dict[str, Any]:
    load_env_files([Path(args.env_file)])
    import database.models  # noqa: F401,E402
    from database.connection import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        posts = await fetch_labeled(session, limit=args.limit)
    if not posts:
        raise SystemExit("ЗЕРНО: корпус пуст — чистить нечего. Проверь DATABASE_URL и --limit.")
    attach_duplicate_context(posts)
    net = ZernoSP.load(Path(args.model) if args.model else None)
    if net is None:
        raise SystemExit("ЗЕРНО: модель ZernoSP не найдена — очередь строить не на чем.")

    skipped_operator = 0
    skipped_reviewed = 0
    pool = []
    for post in posts:
        if not args.include_operator and post.source == "operator":
            skipped_operator += 1
            continue
        if not args.include_reviewed and post.reviewed_at is not None:
            skipped_reviewed += 1
            continue
        pool.append(post)
    items = build_candidates(
        pool,
        net,
        min_confidence=args.min_confidence,
        max_items=args.top,
    )
    meta = {
        "corpus": len(posts),
        "pool": len(pool),
        "skipped_operator": skipped_operator,
        "skipped_reviewed": skipped_reviewed,
        "min_confidence": args.min_confidence,
        "top": args.top,
        "candidates": len(items),
        "action": sum(1 for item in items if item["reason"] == "action"),
        "theme": sum(1 for item in items if item["reason"] == "theme"),
    }
    target = save_queue(items, Path(args.output) if args.output else None, meta=meta)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "queue": str(target),
        "meta": meta,
        "items": items,
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="очередь чистки меток ZernoSP")
    ap.add_argument("--limit", type=int, default=500000, help="сколько вердиктов взять")
    ap.add_argument(
        "--min-confidence",
        type=float,
        default=DEFAULT_MIN_CONFIDENCE,
        help="минимальная уверенность ZernoSP для кандидата (по умолчанию 0.8)",
    )
    ap.add_argument("--top", type=int, default=2000, help="сколько кандидатов в очередь")
    ap.add_argument("--model", default="", help="модель ZernoSP (по умолчанию активная)")
    ap.add_argument("--output", default="", help="куда писать очередь")
    ap.add_argument("--report", default="", help="куда писать JSON-отчёт")
    ap.add_argument("--include-reviewed", action="store_true", help="не пропускать проверенные")
    ap.add_argument(
        "--include-operator", action="store_true", help="не пропускать правки оператора"
    )
    ap.add_argument("--env-file", default=str(_ROOT / "config" / "local-stand.env"))
    args = ap.parse_args(argv)
    report = asyncio.run(build(args))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.report:
        target = Path(args.report)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
