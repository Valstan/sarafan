#!/usr/bin/env python3
"""Обучение ZernoAJ — локального судьи рекламных заявок (ad_cabinet).

Данные:
* ``ad_requests`` origin=inbound_dm — метка по ``route`` (ad_cabinet → ad,
  notifications → not_ad);
* ``ad_network_verdicts`` — последний вердикт на заявку: ad_request → ad,
  regular/trash → not_ad, hold не в корпус; вес правки оператора выше.

Оценка алгоритма (score/reasons) считается тем же ``classifier.classify`` с
выключенным нейросетевым судьёй — ровно то, что увидит модель в бою.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
if not (_ROOT / "config").is_dir():
    _ROOT = Path.cwd()
sys.path.insert(0, str(_ROOT))

# Алгоритм-оценка без нейросети: classifier.classify зовёт neural.enabled().
os.environ["AD_NEURAL_MODE"] = "off"

from modules.classifier.zerne.adjudge import DEFAULT_BUCKETS, AdJudgeNet  # noqa: E402
from modules.prod_env import load_env_files  # noqa: E402

SQL_INBOUND = """
SELECT id, text_snapshot, created_at, route AS label_route, score
FROM ad_requests WHERE origin='inbound_dm' AND length(coalesce(text_snapshot,'')) >= 3
"""

SQL_VERDICTS = """
SELECT DISTINCT ON (v.ad_request_id)
       v.ad_request_id, v.outcome, v.source, v.created_at,
       r.text_snapshot
FROM ad_network_verdicts v
JOIN ad_requests r ON r.id = v.ad_request_id
WHERE length(coalesce(r.text_snapshot,'')) >= 3
ORDER BY v.ad_request_id, v.created_at DESC
"""


async def _load_rows() -> List[Dict[str, Any]]:
    from sqlalchemy import text  # noqa: E402

    import database.models  # noqa: F401,E402
    from database.connection import AsyncSessionLocal  # noqa: E402
    from modules.ad_cabinet.classifier import classify  # noqa: E402

    async with AsyncSessionLocal() as session:
        inbound = [dict(r) for r in (await session.execute(text(SQL_INBOUND))).mappings().all()]
        verdicts = [dict(r) for r in (await session.execute(text(SQL_VERDICTS))).mappings().all()]

    rows: List[Dict[str, Any]] = []
    for r in inbound:
        rows.append(
            {
                "source": "inbound_route",
                "label": str(r.get("label_route") or "") == "ad_cabinet",
                "text": str(r.get("text_snapshot") or ""),
                "created_at": r.get("created_at"),
                "weight": 1.0,
            }
        )
    for r in verdicts:
        outcome = str(r.get("outcome") or "").lower()
        if outcome == "hold":
            continue
        if outcome == "ad_request":
            label = True
        elif outcome in ("regular", "trash"):
            label = False
        else:
            continue
        weight = 2.0 if str(r.get("source") or "") == "operator" else 1.0
        rows.append(
            {
                "source": "verdict",
                "label": label,
                "text": str(r.get("text_snapshot") or ""),
                "created_at": r.get("created_at"),
                "weight": weight,
            }
        )

    # Оценка алгоритма — та же, что в бою (судья выключен).
    for r in rows:
        try:
            is_ad, score, reasons = await classify({"text": r["text"]})
        except Exception:  # noqa: BLE001
            is_ad, score, reasons = False, 0, []
        r["algo_is_ad"] = bool(is_ad)
        r["score"] = int(score or 0)
        r["reasons"] = list(reasons or [])
        r["grey"] = (not is_ad) and 0 < int(score or 0) < 3
    rows.sort(key=lambda r: r.get("created_at") or datetime.min)
    return rows


def _context(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"score": row.get("score"), "reasons": row.get("reasons") or []}


def _train(
    rows: Sequence[Dict[str, Any]],
    args: argparse.Namespace,
) -> AdJudgeNet:
    net = AdJudgeNet(buckets=args.buckets or DEFAULT_BUCKETS, loss=args.loss)
    net.add_class("ad")
    net.add_class("not_ad")
    rng = random.Random(42)
    order = list(range(len(rows)))
    for _epoch in range(max(1, args.epochs)):
        rng.shuffle(order)
        for index in order:
            row = rows[index]
            weight = float(row.get("weight") or 1.0)
            if row["label"]:
                weight *= args.positive_weight
            net.train_example(
                row["text"],
                bool(row["label"]),
                context=_context(row),
                alpha=args.alpha,
                weight=weight,
            )
    return net


def _evaluate(net: AdJudgeNet, rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    def stats(subset: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        tp = tn = fp = fn = 0
        for r in subset:
            d = net.decide(r["text"], _context(r))
            pred = bool(d["is_ad"])
            if pred and r["label"]:
                tp += 1
            elif pred and not r["label"]:
                fp += 1
            elif not pred and r["label"]:
                fn += 1
            else:
                tn += 1
        total = tp + tn + fp + fn
        return {
            "total": total,
            "tp": tp,
            "tn": tn,
            "fp": fp,
            "fn": fn,
            "accuracy": round((tp + tn) / total, 4) if total else 0.0,
            "precision": round(tp / (tp + fp), 4) if (tp + fp) else 0.0,
            "recall": round(tp / (tp + fn), 4) if (tp + fn) else 0.0,
        }

    grey = [r for r in rows if r.get("grey")]
    verdict = [r for r in rows if r["source"] == "verdict"]
    verdict_grey = [r for r in verdict if r.get("grey")]
    return {
        "all": stats(rows),
        "grey": stats(grey),
        "verdict_rows": stats(verdict),
        "verdict_grey": stats(verdict_grey),
        "grey_positives": sum(1 for r in grey if r["label"]),
        "verdict_grey_positives": sum(1 for r in verdict_grey if r["label"]),
        "by_source_label": {
            f"{src}:{label}": count
            for (src, label), count in sorted(
                Counter((r["source"], r["label"]) for r in rows).items()
            )
        },
    }


async def run(args: argparse.Namespace) -> Dict[str, Any]:
    load_env_files([Path(args.env_file)])
    rows = await _load_rows()
    if not rows:
        raise SystemExit("ZernoAJ: корпус пуст")
    cut = max(1, int(len(rows) * (1.0 - args.holdout_fraction)))
    train_rows, holdout_rows = rows[:cut], rows[cut:]
    started = time.perf_counter()
    eval_net = _train(train_rows, args)
    eval_report = _evaluate(eval_net, holdout_rows)
    eval_report["train_rows"] = len(train_rows)
    eval_report["holdout_rows"] = len(holdout_rows)
    final_net = _train(rows, args)
    final_net.stats.update(
        {
            "trained_at": datetime.now(timezone.utc).isoformat(),
            "rows": len(rows),
            "verdict_grey_accuracy": eval_report["verdict_grey"]["accuracy"],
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
            "by_source_label": {
                f"{src}:{label}": count
                for (src, label), count in sorted(
                    Counter((r["source"], r["label"]) for r in rows).items()
                )
            },
            "grey": sum(1 for r in rows if r.get("grey")),
        },
        "eval": eval_report,
        "train_seconds": round(time.perf_counter() - started, 2),
        "model": {
            "path": str(model_path) if model_path else "",
            "bytes": model_path.stat().st_size if model_path else 0,
            "buckets": final_net.buckets,
            "classes": list(final_net.head.classes),
        },
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="обучение ZernoAJ (судья рекламных заявок)")
    ap.add_argument("--epochs", type=int, default=10)
    ap.add_argument("--buckets", type=int, default=0)
    ap.add_argument("--alpha", type=float, default=1e-4)
    ap.add_argument("--loss", default="ovr", choices=["ovr", "softmax"])
    ap.add_argument("--holdout-fraction", type=float, default=0.2)
    ap.add_argument("--positive-weight", type=float, default=3.0)
    ap.add_argument("--model", default="")
    ap.add_argument("--no-save", action="store_true")
    ap.add_argument("--report", default="")
    ap.add_argument("--env-file", default=str(_ROOT / "config" / "local-stand.env"))
    args = ap.parse_args(argv)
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
