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
    engagement_bucket,
    spearman,
)
from modules.prod_env import load_env_files  # noqa: E402
from utils.post_utils import post_rating  # noqa: E402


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
                ),
                "engagement": engagement(likes, comments, reposts),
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
    """Сортировки против истинного отклика — и честная оговорка про базу.

    **Что здесь сравнивается.** Сеть предсказывает отклик по тому, что известно
    к моменту измерения: охват, возраст поста, наличие медиа, длина текста.
    Базовый предсказатель — «просто по просмотрам»: это единственный сигнал,
    который есть всегда, и сеть должна быть лучше него, иначе она не нужна.

    **Почему формула показана отдельно.** Действующая формула
    (``utils.post_utils.post_rating``) содержит сам отклик в числителе — она
    не предсказывает отклик, а сортирует уже измеренные посты. Её высокая
    корреляция с истиной вытекает из построения, и выдавать её за «победу над
    сетью» было бы враньём: разные задачи.
    """
    if not rows:
        return {"rows": 0}
    net_pairs: List[Tuple[float, float]] = []
    views_pairs: List[Tuple[float, float]] = []
    formula_pairs: List[Tuple[float, float]] = []
    for row in rows:
        truth = float(row["engagement"])
        net_pairs.append((float(net.predict(row["features"])), truth))
        views_pairs.append((float(row["views"]), truth))
        formula = post_rating(
            views=row["views"],
            likes=row["likes"],
            comments=row["comments"],
            reposts=row["reposts"],
            alpha=0.5,
        )
        formula_pairs.append((float(formula or 0.0), truth))
    return {
        "rows": len(rows),
        "spearman_net": round(spearman(net_pairs), 4),
        "spearman_views_baseline": round(spearman(views_pairs), 4),
        "spearman_formula_measured": round(spearman(formula_pairs), 4),
        "mean_engagement": round(sum(r["engagement"] for r in rows) / len(rows), 2),
    }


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

    net = RatingNet()
    for row in train_rows:
        net.learn(row["features"], engagement_bucket(row["engagement"]))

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
        "note": (
            "spearman_net — сортировка обученной сетью против истинного отклика; "
            "spearman_views_baseline — та же сортировка «просто по просмотрам» "
            "(единственный сигнал, доступный всегда); spearman_formula_measured — "
            "действующая формула отклик/(просмотры+1)^0.5, которая содержит сам "
            "отклик в числителе и потому предсказателем не является."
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
