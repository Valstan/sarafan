#!/usr/bin/env python3
"""Обучение ZernoCV — локальной микросети LLM-стадии конвейера сайтов.

Данные — ``conveyor_deliveries``: вердикты LLM (accept/reject + section),
текст поста берётся из ``content_classifications`` / ``collected_post_audit`` /
``verdict.text``. Строки ``stale``/``dup`` не метки содержания и не идут в
корпус. Разрез по времени: последние ``--holdout-fraction`` записей — проверка.

Запуск:
    .\\venv\\Scripts\\python.exe scripts\\zerne_conveyor_train.py
        --report logs\\zerne_conveyor_report.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
if not (_ROOT / "config").is_dir():
    _ROOT = Path.cwd()
sys.path.insert(0, str(_ROOT))

from modules.classifier.zerne.conveyor import (  # noqa: E402
    DEFAULT_BUCKETS,
    HEAD_ACTION,
    HEAD_SECTION,
    NO_SECTION,
    ConveyorNet,
)
from modules.conveyor.section_hints import section_hints  # noqa: E402
from modules.prod_env import load_env_files  # noqa: E402

SQL = """
SELECT d.site, d.lip, d.status, d.reason, d.verdict, d.created_at,
       cl.post_text AS class_text, cl.verdict->>'theme' AS class_theme,
       cl.region_code AS class_region, a.post_text AS audit_text,
       a.theme AS theme, a.region_code AS audit_region, a.media AS media
FROM conveyor_deliveries d
LEFT JOIN collected_post_audit a ON a.lip = d.lip
LEFT JOIN LATERAL (
    SELECT cc.post_text, cc.verdict, cc.region_code FROM content_classifications cc
    WHERE cc.lip = d.lip AND cc.post_text IS NOT NULL
    ORDER BY cc.created_at DESC LIMIT 1
) cl ON true
WHERE (d.status IN ('delivered','failed','held') AND d.verdict->>'action' = 'accept')
   OR (d.status = 'rejected' AND (d.verdict->>'action' = 'reject'
       OR d.reason LIKE 'llm_reject%' OR d.reason LIKE 'manual_reject%'))
"""


def _label(row: Dict[str, Any]) -> Optional[str]:
    """accept/reject по строке журнала; None — не метка содержания."""
    status = str(row.get("status") or "")
    verdict = row.get("verdict") or {}
    action = str(verdict.get("action") or "").strip().lower()
    reason = str(row.get("reason") or "")
    if status == "rejected":
        if action == "reject" or reason.startswith(("llm_reject", "manual_reject")):
            return "reject"
        return None
    if status in ("delivered", "failed", "held") and action == "accept":
        return "accept"
    return None


def _row_text(row: Dict[str, Any]) -> str:
    verdict = row.get("verdict") or {}
    text = row.get("class_text") or row.get("audit_text") or verdict.get("text") or ""
    return str(text).strip()


def _row_context(row: Dict[str, Any]) -> Dict[str, Any]:
    lip = str(row.get("lip") or "")
    return {
        "site": str(row.get("site") or "").strip().lower(),
        "theme": str(row.get("theme") or row.get("class_theme") or "").strip().lower(),
        "owner": lip.split("_")[0] if lip else "",
        "region": str(row.get("audit_region") or row.get("class_region") or "").strip().lower(),
        "sp_action": row.get("_sp_action") or "",
        "sp_theme": row.get("_sp_theme") or "",
        "section_hints": section_hints(str(row.get("_text") or ""), str(row.get("site") or "")),
        "media": row.get("media") or [],
    }


def _row_section(row: Dict[str, Any]) -> str:
    verdict = row.get("verdict") or {}
    return str(verdict.get("section") or "").strip().lower()


async def _load_rows(limit: int = 0) -> List[Dict[str, Any]]:
    from sqlalchemy import text  # noqa: E402

    import database.models  # noqa: F401,E402
    from database.connection import AsyncSessionLocal  # noqa: E402

    async with AsyncSessionLocal() as session:
        result = await session.execute(text(SQL))
        raw = [dict(r) for r in result.mappings().all()]
    seen: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for row in raw:
        key = (str(row.get("site") or ""), str(row.get("lip") or ""))
        if key in seen:
            continue
        label = _label(row)
        if label is None:
            continue
        text = _row_text(row)
        if len(text) < 20:
            continue
        row["_label"] = label
        row["_text"] = text
        row["_section"] = _row_section(row) if label == "accept" else ""
        seen[key] = row
        if limit and len(seen) >= limit:
            break
    rows = list(seen.values())
    rows.sort(key=lambda r: r.get("created_at") or datetime.min)
    return rows


def _attach_zernesp_features(rows: Sequence[Dict[str, Any]]) -> None:
    """Добавить признак «что думает ZernoSP о посте» (если модель есть)."""
    try:
        from modules.classifier.zerne.sortpost import ZernoSP

        net = ZernoSP.load()
    except Exception:  # noqa: BLE001 — признак необязателен
        net = None
    if net is None:
        return
    for row in rows:
        context = _row_context(row)
        try:
            suggestion = net.assess(
                row["_text"],
                {
                    "region": context.get("region") or "mi",
                    "owner": context.get("owner") or "",
                    "lip": str(row.get("lip") or ""),
                },
            )
        except Exception:  # noqa: BLE001
            continue
        row["_sp_action"] = str(suggestion.get("action") or "")
        row["_sp_theme"] = str(suggestion.get("theme") or "")


def _split(
    rows: Sequence[Dict[str, Any]], fraction: float
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    if not rows:
        return [], []
    cut = max(1, int(len(rows) * (1.0 - max(0.0, min(0.9, fraction)))))
    return list(rows[:cut]), list(rows[cut:])


def _train_model(rows: Sequence[Dict[str, Any]], args: argparse.Namespace) -> ConveyorNet:
    net = ConveyorNet(buckets=args.buckets or DEFAULT_BUCKETS, loss=args.loss)
    for name in ("accept", "reject"):
        net.add_class(HEAD_ACTION, name)
    # Классы рубрик — только по обучающей выборке.
    for row in rows:
        if row["_label"] != "accept":
            continue
        site = str(row.get("site") or "").strip().lower()
        slug = row.get("_section") or NO_SECTION
        net.add_class(HEAD_SECTION, f"{site}:{slug}")
    rng = random.Random(42)
    order = list(range(len(rows)))
    accept_weights = getattr(args, "site_accept_weights", {}) or {}
    for _epoch in range(max(1, args.epochs)):
        rng.shuffle(order)
        for index in order:
            row = rows[index]
            site = str(row.get("site") or "").strip().lower()
            if row["_label"] == "reject":
                weight = args.reject_weight
            else:
                weight = accept_weights.get(site, 1.0)
            net.train_example(
                row["_text"],
                row["_label"],
                row.get("_section") or "",
                context=_row_context(row),
                alpha=args.alpha,
                weight=weight,
            )
    return net


def _evaluate(net: ConveyorNet, rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    total = 0
    action_ok = 0
    section_total = 0
    section_ok = 0
    per_site: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        total += 1
        site = str(row.get("site") or "")
        decision = net.decide(row["_text"], _row_context(row))
        ok = decision["action"] == row["_label"]
        action_ok += int(ok)
        bucket = per_site.setdefault(
            site, {"total": 0, "action_ok": 0, "section_total": 0, "section_ok": 0}
        )
        bucket["total"] += 1
        bucket["action_ok"] += int(ok)
        if row["_label"] == "accept" and decision["action"] == "accept":
            section_total += 1
            bucket["section_total"] += 1
            if decision["section"] == (row.get("_section") or ""):
                section_ok += 1
                bucket["section_ok"] += 1
    for bucket in per_site.values():
        bucket["action_accuracy"] = (
            round(bucket["action_ok"] / bucket["total"], 4) if bucket["total"] else 0.0
        )
        bucket["section_accuracy"] = (
            round(bucket["section_ok"] / bucket["section_total"], 4)
            if bucket["section_total"]
            else 0.0
        )
    return {
        "total": total,
        "action_accuracy": round(action_ok / total, 4) if total else 0.0,
        "section_total": section_total,
        "section_accuracy": round(section_ok / section_total, 4) if section_total else 0.0,
        "per_site": per_site,
    }


async def run(args: argparse.Namespace) -> Dict[str, Any]:
    load_env_files([Path(args.env_file)])
    rows = await _load_rows(args.limit)
    if not rows:
        raise SystemExit("ZernoCV: корпус пуст — проверь БД и SQL")
    _attach_zernesp_features(rows)
    train_rows, holdout_rows = _split(rows, args.holdout_fraction)
    if not holdout_rows:
        raise SystemExit("ZernoCV: проверочная выборка пуста — уменьши --holdout-fraction")
    started = time.perf_counter()
    eval_net = _train_model(train_rows, args)
    report_eval = _evaluate(eval_net, holdout_rows)
    report_eval["train_rows"] = len(train_rows)
    report_eval["holdout_rows"] = len(holdout_rows)
    report_eval["action_classes"] = list(eval_net.heads[HEAD_ACTION].classes)
    report_eval["section_classes"] = len(eval_net.heads[HEAD_SECTION].classes)
    # Финальная модель — на всём корпусе (проверка уже снята).
    final_net = _train_model(rows, args)
    final_net.stats.update(
        {
            "action_accuracy": report_eval["action_accuracy"],
            "section_accuracy": report_eval["section_accuracy"],
            "trained_at": datetime.now(timezone.utc).isoformat(),
            "rows": len(rows),
        }
    )
    model_path = None
    if not args.no_save:
        model_path = final_net.save(Path(args.model) if args.model else None)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "corpus": {
            "total": len(rows),
            "train": len(train_rows),
            "holdout": len(holdout_rows),
            "by_site_action": {
                f"{site}:{action}": count
                for (site, action), count in sorted(
                    Counter((r.get("site"), r["_label"]) for r in rows).items()
                )
            },
        },
        "eval": report_eval,
        "train_seconds": round(time.perf_counter() - started, 2),
        "model": {
            "path": str(model_path) if model_path else "",
            "bytes": model_path.stat().st_size if model_path else 0,
            "buckets": final_net.buckets,
        },
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="обучение ZernoCV (конвейер сайтов)")
    ap.add_argument("--limit", type=int, default=0, help="сколько строк взять (0 — все)")
    ap.add_argument("--epochs", type=int, default=10)
    ap.add_argument("--buckets", type=int, default=0)
    ap.add_argument("--alpha", type=float, default=1e-4)
    ap.add_argument("--loss", default="ovr", choices=["ovr", "softmax"])
    ap.add_argument("--holdout-fraction", type=float, default=0.2)
    ap.add_argument("--reject-weight", type=float, default=1.5)
    ap.add_argument(
        "--site-accept-weight",
        default="kultura=2.0",
        help="вес accept по сайтам: site=weight через запятую (kultura=2.0)",
    )
    ap.add_argument("--model", default="", help="куда сохранить модель")
    ap.add_argument("--no-save", action="store_true")
    ap.add_argument("--report", default="")
    ap.add_argument("--env-file", default=str(_ROOT / "config" / "local-stand.env"))
    args = ap.parse_args(argv)
    args.site_accept_weights = {}
    for part in (args.site_accept_weight or "").split(","):
        if "=" not in part:
            continue
        key, _, value = part.partition("=")
        try:
            args.site_accept_weights[key.strip().lower()] = float(value)
        except ValueError:
            continue
    report = asyncio.run(run(args))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.report:
        target = Path(args.report)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
