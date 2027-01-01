#!/usr/bin/env python3
"""Обучение ZernoR — рейтинговой микросети ЗЕРНО (формат zerne-rating/3).

**Цель.** Не «предсказать будущее», а выучить один общий балл из нескольких
наблюдаемых сигналов: охват, лайки, комментарии, репосты, возраст, медиа,
длина текста, размер сообщества и района. Цель обучения — относительный успех
поста среди постов того же района и темы: среднее ранговых перцентилей трёх
компонент (охват на подписчика, сглаженная вовлечённость, отклик на
подписчика). Так большое сообщество/район не получает преимущество только за
счёт размера, а маленькая выборка не даёт «100 % вовлечённости».

**Проверка честная и по времени:** модель учится на старых постах, проверяется
на новых. Рядом — действующая формула post_rating и baseline «только
просмотры» на тех же постах.

Запуск:

    .\\venv\\Scripts\\python.exe scripts\\zerne_rating_train.py \\
        --days 45 --holdout-days 7 --limit 200000
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
if not (_ROOT / "config").is_dir():
    _ROOT = Path.cwd()
sys.path.insert(0, str(_ROOT))

from modules.classifier.zerne.rating import (  # noqa: E402
    FEATURE_NAMES,
    MIN_TARGET_GROUP,
    RatingFeatures,
    RatingNet,
    engagement,
    spearman,
)
from modules.prod_env import load_env_files  # noqa: E402


def _percentiles(values: Sequence[float]) -> List[float]:
    """Перцентиль 0..1 внутри списка (ничья — средний ранг)."""
    n = len(values)
    if n <= 1:
        return [0.5] * n
    order = sorted(range(n), key=lambda i: values[i])
    out = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2.0 / (n - 1)
        for k in range(i, j + 1):
            out[order[k]] = avg
        i = j + 1
    return out


def add_targets(rows: Sequence[Dict[str, Any]], *, min_group: int = MIN_TARGET_GROUP) -> None:
    """Проставить row["target"] — среднее перцентилей трёх компонент в группе район+тема."""
    groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault((row["region_code"], row["theme"] or ""), []).append(row)
    for group in groups.values():
        if len(group) < min_group:
            for row in group:
                row["target"] = 0.5
            continue
        features: List[RatingFeatures] = [row["features"] for row in group]
        reach = [math.log1p(max(0, int(f.views or 0)) / f.community_size()) for f in features]
        rate = [f.smoothed_engagement_rate() for f in features]
        per_member = [math.log1p(f.engagement() / f.community_size()) for f in features]
        p_reach = _percentiles(reach)
        p_rate = _percentiles(rate)
        p_member = _percentiles(per_member)
        for row, a, b, c in zip(group, p_reach, p_rate, p_member):
            row["target"] = (a + b + c) / 3.0


def split_by_time(
    rows: Sequence[Dict[str, Any]], *, holdout_days: int = 7
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Разрезать по дате публикации поста: (обучение, проверка)."""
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


def _solve(matrix: List[List[float]], vector: List[float]) -> List[float]:
    """Решение линейной системы методом Гаусса (без numpy — проект на stdlib)."""
    n = len(vector)
    m = [row[:] + [vector[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-12:
            continue
        m[col], m[pivot] = m[pivot], m[col]
        div = m[col][col]
        m[col] = [v / div for v in m[col]]
        for row in range(n):
            if row != col and abs(m[row][col]) > 1e-15:
                factor = m[row][col]
                m[row] = [m[row][k] - factor * m[col][k] for k in range(n + 1)]
    return [m[i][n] for i in range(n)]


def fit_ridge(rows: Sequence[Dict[str, Any]], *, lam: float = 5.0) -> RatingNet:
    """Обучить линейную модель ridge-регрессией на стандартизованных признаках."""
    x_rows = [row["features"].vector() for row in rows]
    y = [float(row["target"]) for row in rows]
    n_features = len(FEATURE_NAMES)
    means = [sum(x[i] for x in x_rows) / len(x_rows) for i in range(n_features)]
    stds = []
    for i in range(n_features):
        var = sum((x[i] - means[i]) ** 2 for x in x_rows) / len(x_rows)
        stds.append(math.sqrt(var) if var > 1e-12 else 1.0)
    y_mean = sum(y) / len(y)
    y_centered = [value - y_mean for value in y]
    xtx = [
        [
            sum(((x[i] - means[i]) / stds[i]) * ((x[j] - means[j]) / stds[j]) for x in x_rows)
            + (lam if i == j else 0.0)
            for j in range(n_features)
        ]
        for i in range(n_features)
    ]
    xty = [
        sum(((x[i] - means[i]) / stds[i]) * yc for x, yc in zip(x_rows, y_centered))
        for i in range(n_features)
    ]
    w_std = _solve(xtx, xty)
    raw_weights = [w_std[i] / stds[i] for i in range(n_features)]
    bias = y_mean - sum(raw_weights[i] * means[i] for i in range(n_features))
    return RatingNet(weights=raw_weights, bias=bias, stats={"lam": lam})


async def fetch_metrics(session, *, days: int, limit: int) -> List[Dict[str, Any]]:
    """Посты с измеренными просмотрами и контекстом (сообщество, район)."""
    from sqlalchemy import text

    cutoff = datetime.utcnow() - timedelta(days=days)
    sql = """
        select a.region_code, a.theme, a.views, a.likes, a.comments, a.reposts,
               a.published_at, a.metrics_updated_at, a.collected_at,
               a.post_text, a.has_media, a.lip,
               c.members_count, rm.members_count
        from collected_post_audit a
        join regions r on r.code = a.region_code
        left join communities c on c.region_id = r.id
            and c.vk_id = -cast(split_part(a.lip, '_', 1) as bigint)
        left join lateral (
            select members_count from region_member_snapshots s
            where s.region_id = r.id order by snapshot_date desc limit 1
        ) rm on true
        where a.views is not null and a.views > 0
          and a.published_at is not null
          and a.published_at >= :cutoff
        order by a.published_at desc
        limit :limit
    """
    result = await session.execute(text(sql), {"cutoff": cutoff, "limit": int(limit)})
    rows: List[Dict[str, Any]] = []
    for (
        region_code,
        theme,
        views,
        likes,
        comments,
        reposts,
        published_at,
        metrics_updated_at,
        collected_at,
        post_text,
        has_media,
        lip,
        community_members,
        region_members,
    ) in result.fetchall():
        measured_at = metrics_updated_at or collected_at or published_at
        age_hours = None
        if published_at and measured_at:
            age_hours = max(0.0, (measured_at - published_at).total_seconds() / 3600.0)
        features = RatingFeatures(
            views=views,
            age_hours=age_hours,
            has_media=bool(has_media),
            text_len=len(post_text or ""),
            likes=likes,
            comments=comments,
            reposts=reposts,
            community_members=community_members,
            region_members=region_members,
        )
        rows.append(
            {
                "lip": lip,
                "region_code": region_code,
                "theme": theme,
                "published_at": published_at,
                "features": features,
                "legacy": (
                    (engagement(likes, comments, reposts) or 0) / ((int(views) + 1) ** 0.25)
                ),
                "views": int(views),
                "target": 0.5,
            }
        )
    return rows


def evaluate(net: RatingNet, rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Замер на holdout: модель против формулы и baseline «только просмотры»."""
    if not rows:
        return {"rows": 0}
    model_pairs: List[Tuple[float, float]] = []
    formula_pairs: List[Tuple[float, float]] = []
    views_pairs: List[Tuple[float, float]] = []
    for row in rows:
        target = float(row["target"])
        model_pairs.append((net.predict(row["features"]), target))
        formula_pairs.append((float(row["legacy"]), target))
        views_pairs.append((float(row["views"]), target))
    groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault((row["region_code"], row["theme"] or ""), []).append(row)

    def top_mean(fn, k: int) -> Optional[float]:
        values: List[float] = []
        for group in groups.values():
            if len(group) < MIN_TARGET_GROUP:
                continue
            ranked = sorted(group, key=fn, reverse=True)[:k]
            values.extend(float(row["target"]) for row in ranked)
        return round(sum(values) / len(values), 4) if values else None

    return {
        "rows": len(rows),
        "spearman_model": round(spearman(model_pairs), 4),
        "spearman_post_rating": round(spearman(formula_pairs), 4),
        "spearman_views_baseline": round(spearman(views_pairs), 4),
        "top1_target_model": top_mean(lambda r: net.predict(r["features"]), 1),
        "top3_target_model": top_mean(lambda r: net.predict(r["features"]), 3),
        "top3_target_post_rating": top_mean(lambda r: float(r["legacy"]), 3),
        "top3_target_views": top_mean(lambda r: float(r["views"]), 3),
    }


async def train(args: argparse.Namespace) -> Dict[str, Any]:
    load_env_files([Path(args.env_file)])

    import database.models  # noqa: F401,E402
    from database.connection import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        rows = await fetch_metrics(session, days=args.days, limit=args.limit)
    if not rows:
        raise SystemExit("ZernoR: корпус пуст — нечему учиться. Проверь DATABASE_URL и --days.")

    train_rows, holdout_rows = split_by_time(rows, holdout_days=args.holdout_days)
    if not train_rows or not holdout_rows:
        raise SystemExit(
            "ZernoR: пустая обучающая или проверочная выборка — измени --days/--holdout-days."
        )

    add_targets(train_rows, min_group=args.min_group)
    add_targets(holdout_rows, min_group=args.min_group)
    eval_net = fit_ridge(train_rows, lam=args.lam)
    holdout_report = evaluate(eval_net, holdout_rows)
    train_report = evaluate(eval_net, train_rows)

    # Итоговая модель — на всех данных (включая последнюю неделю): к моменту
    # выкатки эти посты уже история, а не будущее. Замер выше снят на модели
    # без holdout, чтобы цифры не были подкрашены.
    add_targets(rows, min_group=args.min_group)
    final_net = fit_ridge(rows, lam=args.lam)
    final_net.stats.update(
        {
            "rows": len(rows),
            "train_rows": len(train_rows),
            "holdout_rows": len(holdout_rows),
            "days": args.days,
            "training": "all_rows",
        }
    )

    report: Dict[str, Any] = {
        "corpus": {
            "rows": len(rows),
            "train": len(train_rows),
            "holdout": len(holdout_rows),
            "days": args.days,
            "holdout_days": args.holdout_days,
            "regions": len({r["region_code"] for r in rows}),
            "themes": len({r["theme"] for r in rows if r["theme"]}),
        },
        "holdout": holdout_report,
        "train": train_report,
        "model": {
            "format": "zerne-rating/3",
            "bytes": final_net.size_bytes(),
            "features": list(FEATURE_NAMES),
        },
        "weights": {
            name: round(weight, 6) for name, weight in zip(FEATURE_NAMES, final_net.weights)
        },
        "bias": round(final_net.bias, 6),
        "note": (
            "Цель = среднее перцентилей (лог охвата на подписчика, сглаженная "
            "вовлечённость, лог отклика на подписчика) внутри района+темы; "
            "holdout — последние N дней, модель для замера обучена без них."
        ),
    }
    if not args.no_save:
        target = Path(args.model) if args.model else None
        target = target or (_ROOT / "classifier_run" / "zerne" / "rating.json")
        if target.is_file():
            shutil.copy2(target, target.with_name(target.name + ".bak"))
        final_net.save(target)
        report["model"]["path"] = str(target)
        report["model"]["file_bytes"] = target.stat().st_size
    return report


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="обучение рейтинговой микросети ZernoR")
    ap.add_argument("--days", type=int, default=45, help="окно корпуса в днях")
    ap.add_argument("--limit", type=int, default=200000, help="сколько постов взять")
    ap.add_argument("--holdout-days", type=int, default=7, help="окно проверки в днях")
    ap.add_argument("--model", default="", help="куда писать модель")
    ap.add_argument("--env-file", default=str(_ROOT / "config" / "local-stand.env"))
    ap.add_argument("--report", default="", help="куда писать отчёт в JSON")
    ap.add_argument("--min-group", type=int, default=MIN_TARGET_GROUP)
    ap.add_argument("--lam", type=float, default=5.0, help="L2-регуляризация ridge")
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
