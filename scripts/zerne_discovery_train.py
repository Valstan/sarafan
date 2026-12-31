#!/usr/bin/env python3
"""Обучение ZernoDC — микросети категоризации сообществ-доноров.

**Что делает.** Берёт сообщества из `communities` с категорией и последними
постами из `content_classifications`, обучает softmax-логистику над
хешированными признаками и пишет модель в `classifier_run/zerne/discovery.zrn`.

**Метки.** `communities.category`; legacy-имена сводятся к канону discovery:
`music`/`kino`/`art` → `kultura`, `prikol`/`krugozor` → `other`, `test` —
исключается. `union` остаётся отдельной категорией.

**Разрез.** Стратифицированный по категориям: holdout (по умолчанию 20 %) —
проверка, калибровка (15 % от остатка) — подбор `p(correct)` по отрыву
лучшей оценки от второй, fit — обучение. Метки — статические свойства
сообщества, поэтому разрез случайный стратифицированный, а не по времени.

Запуск:

    .\\venv\\Scripts\\python.exe scripts\\zerne_discovery_train.py
    .\\venv\\Scripts\\python.exe scripts\\zerne_discovery_train.py --no-save
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
if not (_ROOT / "config").is_dir():
    _ROOT = Path.cwd()
sys.path.insert(0, str(_ROOT))

from modules.classifier.zerne.discovery import (  # noqa: E402
    DEFAULT_BUCKETS,
    ZernoDC,
    build_text,
    fit_margin_calibration,
)
from modules.prod_env import load_env_files  # noqa: E402

#: Legacy-категории `communities.category` → канон discovery.
LABEL_MAP: Dict[str, Optional[str]] = {
    "music": "kultura",
    "kino": "kultura",
    "art": "kultura",
    "prikol": "other",
    "krugozor": "other",
    "test": None,
}


async def fetch_corpus(*, limit: int = 0, posts: int = 10) -> List[Dict[str, Any]]:
    """Сообщества с категорией и последними постами (не более `posts`)."""
    from sqlalchemy import text

    from database.connection import AsyncSessionLocal

    sql = (
        "with ranked as ("
        "select split_part(lip,'_',1) owner, post_text, created_at, lip, "
        "row_number() over (partition by split_part(lip,'_',1) "
        "order by created_at desc, lip desc) rn "
        "from content_classifications "
        "where post_text is not null and length(post_text) >= 20"
        ") "
        "select owner, string_agg(left(post_text, 250), E'\\n' order by created_at desc, lip desc) "
        "from ranked where rn <= :posts group by owner"
    )
    async with AsyncSessionLocal() as session:
        posts_rows = (await session.execute(text(sql), {"posts": int(posts)})).fetchall()
        comm_sql = (
            "select c.id, c.vk_id, c.name, c.category, "
            "coalesce(r.name, r.code, '') as region_name "
            "from communities c left join regions r on r.id = c.region_id "
            "order by c.id"
        )
        if limit and limit > 0:
            comm_sql += " limit :limit"
        comm_rows = (
            await session.execute(text(comm_sql), {"limit": int(limit)} if limit else {})
        ).fetchall()
    post_map = {str(owner): (text or "") for owner, text in posts_rows}
    rows: List[Dict[str, Any]] = []
    for _cid, vk_id, name, category, region_name in comm_rows:
        mapped = LABEL_MAP.get(category, category)
        if not mapped:
            continue
        owner = str(abs(int(vk_id))) if vk_id is not None else ""
        posts_text = post_map.get(owner, "")
        if not posts_text:
            continue
        rows.append(
            {
                "name": name or "",
                "category": mapped,
                "region": region_name or "",
                "text": build_text(name or "", None, posts_text.split("\n")),
            }
        )
    return rows


def split_stratified(
    rows: Sequence[Dict[str, Any]], *, frac: float, seed: int
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Стратифицированный по категориям разрез: (остаток, отрезанная часть)."""
    by: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by[row["category"]].append(row)
    rng = random.Random(seed)
    keep: List[Dict[str, Any]] = []
    cut: List[Dict[str, Any]] = []
    for _category, items in sorted(by.items()):
        rng.shuffle(items)
        n = max(1, int(round(len(items) * frac))) if len(items) >= 3 else 0
        cut.extend(items[:n])
        keep.extend(items[n:])
    return keep, cut


def _evaluate(net: ZernoDC, rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Точность, покрытие по уверенности и точность по отрыву."""
    correct = 0
    per_class: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
    conf_bins: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
    margins: List[Tuple[float, bool]] = []
    for row in rows:
        result = net.assess(row["text"], {"region": row["region"], "owner": "", "lip": ""})
        ok = result["category"] == row["category"]
        correct += int(ok)
        per_class[row["category"]][0] += int(ok)
        per_class[row["category"]][1] += 1
        confidence = float(result["confidence"])
        bucket = (
            "90+"
            if confidence >= 90
            else (
                "80-90"
                if confidence >= 80
                else "70-80" if confidence >= 70 else "50-70" if confidence >= 50 else "<50"
            )
        )
        conf_bins[bucket][0] += int(ok)
        conf_bins[bucket][1] += 1
        margins.append((float(result["margin"]), ok))
    total = len(rows)
    ordered = sorted(margins, key=lambda item: item[0], reverse=True)
    top: Dict[str, Any] = {}
    for share in (0.1, 0.2, 0.3, 0.5):
        count = max(1, int(total * share))
        part = ordered[:count]
        top[str(int(share * 100)) + "%"] = {
            "n": count,
            "accuracy": round(sum(1 for _m, ok in part if ok) / count, 4),
            "min_margin": round(part[-1][0], 1) if part else 0.0,
        }
    return {
        "rows": total,
        "accuracy": round(correct / total, 4) if total else 0.0,
        "per_class": {
            name: {"correct": values[0], "total": values[1]}
            for name, values in sorted(per_class.items(), key=lambda kv: -kv[1][1])
        },
        "confidence_bins": {
            name: {"correct": values[0], "total": values[1]} for name, values in conf_bins.items()
        },
        "top_by_margin": top,
    }


async def train(args: argparse.Namespace) -> Dict[str, Any]:
    load_env_files([Path(args.env_file)])
    rows = await fetch_corpus(limit=args.limit, posts=args.posts)
    if not rows:
        raise SystemExit("ZernoDC: корпус пуст — нечему учиться")
    pool, holdout = split_stratified(rows, frac=args.holdout_frac, seed=args.seed)
    fit, calib = split_stratified(pool, frac=args.calib_frac, seed=args.seed + 1)
    if not fit or not calib or not holdout:
        raise SystemExit(
            "ZernoDC: выборка мала — fit=%d calib=%d holdout=%d"
            % (len(fit), len(calib), len(holdout))
        )
    classes = sorted({row["category"] for row in rows})
    net = ZernoDC(buckets=args.buckets, classes=classes)
    rng = random.Random(args.seed)
    for _epoch in range(max(1, args.epochs)):
        order = list(fit)
        rng.shuffle(order)
        for row in order:
            net.train_example(
                row["text"],
                row["category"],
                {"region": row["region"], "owner": "", "lip": ""},
                alpha=args.alpha,
            )
    calib_pairs = []
    for row in calib:
        result = net.assess(row["text"], {"region": row["region"], "owner": "", "lip": ""})
        calib_pairs.append((float(result["margin"]), result["category"] == row["category"]))
    net.margin_calibration = fit_margin_calibration(calib_pairs)
    holdout_metrics = _evaluate(net, holdout)
    net.stats = {
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "corpus": len(rows),
        "fit": len(fit),
        "calib": len(calib),
        "holdout": len(holdout),
        "accuracy": holdout_metrics["accuracy"],
        "classes": len(classes),
    }
    report: Dict[str, Any] = {
        "corpus": {
            "total": len(rows),
            "fit": len(fit),
            "calib": len(calib),
            "holdout": len(holdout),
            "classes": dict(Counter(row["category"] for row in rows)),
            "posts_per_community": args.posts,
        },
        "model": {
            "buckets": args.buckets,
            "classes": classes,
            "calibration": net.margin_calibration,
        },
        "holdout": holdout_metrics,
    }
    if not args.no_save:
        target = net.save(Path(args.model) if args.model else None)
        report["model"]["path"] = str(target)
        report["model"]["file_bytes"] = target.stat().st_size
    return report


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="обучение ZernoDC (категоризация сообществ)")
    ap.add_argument("--limit", type=int, default=0, help="сколько сообществ взять (0 — все)")
    ap.add_argument("--posts", type=int, default=10, help="сколько последних постов брать")
    ap.add_argument("--holdout-frac", type=float, default=0.2)
    ap.add_argument("--calib-frac", type=float, default=0.15)
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--alpha", type=float, default=1e-4)
    ap.add_argument("--buckets", type=int, default=DEFAULT_BUCKETS)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--model", default="")
    ap.add_argument("--env-file", default=str(_ROOT / "config" / "local-stand.env"))
    ap.add_argument("--report", default="")
    ap.add_argument("--no-save", action="store_true")
    args = ap.parse_args(argv)
    report = asyncio.run(train(args))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.report:
        target = Path(args.report)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
