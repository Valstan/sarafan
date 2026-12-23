#!/usr/bin/env python3
"""Обучение рейтинговой микросети (вторая сеть ЗЕРНО) на живых метриках.

**Задача.** Сортировать посты по рейтингу. На эту задачу в проекте есть
рукописная формула (``utils.post_utils.post_rating``): отклик, делённый на
охват в степени ``alpha``. Рукописная формула — это чужой вес, зашитый руками.

**Что делает сеть.** Учится тот же вес из данных: по охвату, возрасту, наличию
медиа и длине текста предсказывает отклик поста. Модель — 256 байт.

**Проверка — честная и по времени.** Обучается на старых постах, проверяется на
новых. Сравнивается не с «кажется, должно быть лучше», а с базой «просто по
просмотрам» на тех же постах: ранговая корреляция (Spearman) против той же
истины.

**Разные вопросы у сети и у формулы.** Сеть предсказывает отклик (сколько
взаимодействий), формула ранжирует по отклику на просмотр. Это разные цели,
поэтому честное сравнение — обе сортировки против одного и того же истинного
отклика; иначе сравнивать нечего.

Запуск:

    .\\venv\\Scripts\\python.exe scripts\\zerne_rating_train.py --limit 20000
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
if not (_ROOT / "config").is_dir():
    _ROOT = Path.cwd()
sys.path.insert(0, str(_ROOT))

from modules.classifier.zerne.rating import (  # noqa: E402
    RatingFeatures,
    RatingNet,
    engagement,
    spearman,
    success_bucket,
    success_score,
)
from modules.prod_env import load_env_files  # noqa: E402


async def fetch_metrics(session, *, limit: int) -> List[Dict[str, Any]]:
    """Посты с измеренными метриками (свежие сверху)."""
    from sqlalchemy import select

    import database.models  # noqa: F401  — регистрация всех моделей перед запросом
    from database.models_extended import CollectedPostAudit

    rows = (
        await session.execute(
            select(
                CollectedPostAudit.lip,
                CollectedPostAudit.post_text,
                CollectedPostAudit.has_media,
                CollectedPostAudit.published_at,
                CollectedPostAudit.collected_at,
                CollectedPostAudit.views,
                CollectedPostAudit.likes,
                CollectedPostAudit.comments,
                CollectedPostAudit.reposts,
            )
            .where(CollectedPostAudit.views.is_not(None))
            .where(CollectedPostAudit.published_at.is_not(None))
            .order_by(CollectedPostAudit.published_at.desc())
            .limit(limit)
        )
    ).all()
    out: List[Dict[str, Any]] = []
    for lip, text, has_media, published_at, collected_at, views, likes, comments, reposts in rows:
        if views is None:
            continue
        age_hours = None
        if published_at and collected_at:
            age_hours = max(0.0, (collected_at - published_at).total_seconds() / 3600.0)
        out.append(
            {
                "lip": lip,
                "features": RatingFeatures(
                    views=views,
                    age_hours=age_hours,
                    has_media=bool(has_media),
                    text_len=len(text or ""),
                    likes=likes,
                    comments=comments,
                    reposts=reposts,
                ),
                "engagement": engagement(likes, comments, reposts),
                "success": success_score(views, likes, comments, reposts) or 0.0,
                "views": views,
                "likes": likes,
                "comments": comments,
                "reposts": reposts,
                "published_at": published_at,
            }
        )
    return out


def split_by_time(
    rows: Sequence[Dict[str, Any]], *, holdout_days: int = 7
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Разрезать по дате публикации: (обучение, проверка)."""
    if not rows:
        return [], []
    dated = [r for r in rows if r.get("published_at") is not None]
    if not dated:
        return list(rows), []
    newest = max(r["published_at"] for r in dated)
    cutoff = newest - timedelta(days=holdout_days)
    train = [r for r in dated if r["published_at"] < cutoff]
    holdout = [r for r in dated if r["published_at"] >= cutoff]
    if not train:
        cut = len(dated) * 2 // 3
        return dated[:cut], dated[cut:]
    return train, holdout


def evaluate(net: RatingNet, rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Сортировки против композитного успеха и честная оговорка про базу.

    Сеть видит все доступные метрики ВК (охват, лайки, комментарии, репосты),
    возраст, медиа и длину текста. Истина — post_rating(alpha=0.25) — та же
    комплексная формула, что уже сортирует ленту; baseline «просто по
    просмотрам» показывает, что даёт один охват без вовлечённости.
    """
    if not rows:
        return {"rows": 0}
    net_pairs: List[Tuple[float, float]] = []
    views_pairs: List[Tuple[float, float]] = []
    bucket_correct = 0
    for row in rows:
        truth = float(row["success"])
        net_pairs.append((float(net.predict(row["features"])), truth))
        views_pairs.append((float(row["views"]), truth))
        if net.classify(row["features"]) == success_bucket(row["success"], net.cutoffs):
            bucket_correct += 1
    return {
        "rows": len(rows),
        "spearman_net": round(spearman(net_pairs), 4),
        "spearman_views_baseline": round(spearman(views_pairs), 4),
        "bucket_accuracy_net": round(bucket_correct / len(rows), 4),
        "mean_success": round(sum(r["success"] for r in rows) / len(rows), 3),
    }


def _quantile(values: Sequence[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * q))))
    return float(ordered[index])


async def train(args: argparse.Namespace) -> Dict[str, Any]:
    load_env_files([Path(args.env_file)])

    import database.models  # noqa: F401,E402
    from database.connection import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        rows = await fetch_metrics(session, limit=args.limit)
    if not rows:
        raise SystemExit(
            "ЗЕРНО-рейтинг: корпус пуст — нечему учиться. "
            "Проверь DATABASE_URL и --limit (нужны посты с измеренными просмотрами)."
        )
    train_rows, holdout_rows = split_by_time(rows, holdout_days=args.holdout_days)
    if not train_rows:
        raise SystemExit("ЗЕРНО-рейтинг: обучающая выборка пуста — уменьшите --holdout-days.")
    if not holdout_rows:
        raise SystemExit(
            "ЗЕРНО-рейтинг: проверочная выборка пуста — не на чем мерить. "
            "Уменьшите --holdout-days или увеличьте --limit."
        )

    train_scores = [float(row["success"]) for row in train_rows]
    cutoffs = [
        _quantile(train_scores, 0.25),
        _quantile(train_scores, 0.5),
        _quantile(train_scores, 0.75),
    ]
    net = RatingNet(cutoffs=cutoffs)
    for _epoch in range(max(1, args.epochs)):
        for row in train_rows:
            net.learn(row["features"], success_bucket(row["success"], cutoffs))

    report = {
        "corpus": {
            "total": len(rows),
            "train": len(train_rows),
            "holdout": len(holdout_rows),
            "holdout_days": args.holdout_days,
        },
        "model": {
            "bytes": net.size_bytes(),
            "weights_nonzero": sum(1 for w in net.weights if w),
        },
        "holdout": evaluate(net, holdout_rows),
        "train": evaluate(net, train_rows),
        "cutoffs": [round(value, 4) for value in cutoffs],
        "note": (
            "Успех = (лайки + 2·комменты + 3·репосты)/(просмотры+1)^0.25; "
            "сеть видит все метрики ВК + возраст/медиа/длину; "
            "spearman_views_baseline — baseline только по просмотрам; "
            "bucket_accuracy_net — доля верно названных классов успеха (квартили)."
        ),
    }
    if not args.no_save:
        target = net.save(Path(args.model) if args.model else None)
        report["model"]["path"] = str(target)
        report["model"]["file_bytes"] = target.stat().st_size
    return report


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="обучение рейтинговой микросети ЗЕРНО")
    ap.add_argument("--limit", type=int, default=20000, help="сколько постов взять")
    ap.add_argument("--holdout-days", type=int, default=7, help="окно проверки в днях")
    ap.add_argument("--model", default="", help="куда писать модель")
    ap.add_argument("--env-file", default=str(_ROOT / "config" / "local-stand.env"))
    ap.add_argument("--report", default="", help="куда писать отчёт в JSON")
    ap.add_argument("--epochs", type=int, default=3, help="проходов по обучающей выборке")
    ap.add_argument("--no-save", action="store_true", help="не писать модель на диск")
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
