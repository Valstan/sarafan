#!/usr/bin/env python3
"""Обучение микросети сортировки постов (ЗЕРНО) на живом корпусе.

**Что делает.** Берёт размеченные посты из боевой базы, обучает сеть, проверяет
её на постах, которые пришли ПОСЛЕ обучающих, и пишет модель в файл.

**Почему проверка по времени, а не случайная.** Случайное перемешивание внутри
одного дня даёт «точность 92 %», которая на живом потоке разваливается сразу:
проверять надо на том, чего сеть не видела (G620 мозга — обучение на рамке
задачи, бой на другой).

**Молчание — не успех.** Если корпус пуст или проверка пуста, скрипт падает с
понятным сообщением, а не рисует нули (G621 мозга — «примеров: 0» и слово
«ГОТОВО»).

Запуск на боевой машине:

    ./venv/bin/python scripts/zerne_train.py --limit 30000 --holdout-days 7

Локально (Windows, машина владельца):

    .\\venv\\Scripts\\python.exe scripts\\zerne_train.py --limit 20000
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
if not (_ROOT / "config").is_dir():
    _ROOT = Path.cwd()
sys.path.insert(0, str(_ROOT))

from modules.classifier.zerne.corpus import (  # noqa: E402
    LabeledPost,
    action_head_samples,
    fetch_canonical_themes,
    fetch_labeled,
    split_by_time,
    split_calibration,
    theme_head_samples,
)
from modules.classifier.zerne.grains import (  # noqa: E402
    LAYER_MASK,
    LETTER_ORDERS,
    STRUCT_OFFSET,
    STRUCT_ORDERS,
    document_frequency,
    normalize,
)
from modules.classifier.zerne.linear import LinearZerne  # noqa: E402
from modules.classifier.zerne.net import HEAD_ACTION, HEAD_THEME, UNKNOWN, Zerne  # noqa: E402
from modules.classifier.zerne.store import default_path, save_net  # noqa: E402
from modules.prod_env import load_env_files  # noqa: E402


def measure_collisions(texts: Sequence[str], *, sample: int = 1000) -> Dict[str, Any]:
    """Сколько гранул схлопнулось в один идентификатор.

    Слои не пересекаются по диапазонам, но внутри слоя хеш 20 бит может свести
    две разные n-граммы к одному id. Считаем честно: сколько РАЗНЫХ кусков
    текста пришлось на сколько РАЗНЫХ идентификаторов.
    """
    letter_grams: set = set()
    letter_ids: set = set()
    struct_grams: set = set()
    struct_ids: set = set()
    for text in texts[:sample]:
        letters, struct = normalize(text[:900])
        for order in LETTER_ORDERS:
            for i in range(len(letters) - order + 1):
                letter_grams.add(letters[i : i + order])
        for order in STRUCT_ORDERS:
            for i in range(len(struct) - order + 1):
                struct_grams.add(struct[i : i + order])
        for gid in _ids_of(letters, LETTER_ORDERS, 0):
            letter_ids.add(gid)
        for gid in _ids_of(struct, STRUCT_ORDERS, STRUCT_OFFSET):
            struct_ids.add(gid)
    return {
        "posts_sampled": min(sample, len(texts)),
        "letter_grams": len(letter_grams),
        "letter_ids": len(letter_ids),
        "letter_collisions": len(letter_grams) - len(letter_ids),
        "struct_grams": len(struct_grams),
        "struct_ids": len(struct_ids),
        "struct_collisions": len(struct_grams) - len(struct_ids),
    }


def _ids_of(text: str, orders: Sequence[int], offset: int) -> List[int]:
    """Идентификаторы гранул без счётчиков (для замера коллизий).

    Считается ровно так же, как в ``grains.py``: буквенный слой — по символам
    в utf-8, слой формы — по байтам ASCII. Если тут посчитать иначе, цифра
    коллизий в отчёте будет про другую сеть, а не про нашу.
    """
    import zlib

    out: List[int] = []
    if offset:
        raw = text.encode("ascii", errors="ignore")
        seed = zlib.crc32(b"S")
        for order in orders:
            for i in range(len(raw) - order + 1):
                out.append((zlib.crc32(raw[i : i + order], seed) & LAYER_MASK) + offset)
        return out
    seed = zlib.crc32(b"L")
    for order in orders:
        for i in range(len(text) - order + 1):
            out.append(zlib.crc32(text[i : i + order].encode("utf-8"), seed) & LAYER_MASK)
    return out


def evaluate_action(net: Zerne, posts: Sequence[LabeledPost]) -> Dict[str, Any]:
    """Точность головы «действие» на проверочной выборке."""
    decided = 0
    correct = 0
    total = 0
    confusion: Dict[str, Dict[str, int]] = {}
    started = time.perf_counter()
    for post in posts:
        total += 1
        decision = net.decide(post.text)
        true_action = post.action
        predicted = decision.action
        bucket = confusion.setdefault(true_action, {})
        bucket[predicted] = bucket.get(predicted, 0) + 1
        if predicted == UNKNOWN:
            continue
        decided += 1
        if predicted == true_action:
            correct += 1
    elapsed = time.perf_counter() - started
    return {
        "total": total,
        "decided": decided,
        "coverage": round(decided / total, 4) if total else 0.0,
        "accuracy_decided": round(correct / decided, 4) if decided else 0.0,
        "accuracy_all": round(correct / total, 4) if total else 0.0,
        "ms_per_post": round(elapsed / total * 1000, 3) if total else 0.0,
        "confusion": confusion,
    }


def evaluate_theme(net: Zerne, posts: Sequence[LabeledPost]) -> Dict[str, Any]:
    """Точность головы «тема» на публикуемых постах проверки.

    **Тема оценивается только там, где действие определено верно.** Если сеть
    сказала «удалить» для публикуемого поста, тема ответа не имеет (сеть
    отдаёт «мусор» — это не тема, а пометка «не публикуется»). Считать это
    ошибкой темы — значит мерить две разные головы одной цифрой: в первой
    версии измерения это дало 19,5 % и выглядело как «тема не работает», хотя
    тематическая голова отвечала верно в 158 случаях из 158.
    """
    total = 0
    wrong_action = 0
    decided = 0
    correct = 0
    confusion: Dict[str, Dict[str, int]] = {}
    for post in posts:
        if post.action != "publish" or not post.theme or post.theme == "мусор":
            continue
        total += 1
        decision = net.decide(post.text)
        if decision.action != "publish":
            wrong_action += 1
            continue
        if decision.theme == UNKNOWN:
            continue
        decided += 1
        bucket = confusion.setdefault(post.theme, {})
        bucket[decision.theme] = bucket.get(decision.theme, 0) + 1
        if decision.theme == post.theme:
            correct += 1
    return {
        "total": total,
        "wrong_action": wrong_action,
        "decided": decided,
        "coverage_of_publish": round(decided / total, 4) if total else 0.0,
        "accuracy_decided": round(correct / decided, 4) if decided else 0.0,
        "accuracy_all_publish": round(correct / total, 4) if total else 0.0,
        "confusion": confusion,
    }


async def train(args: argparse.Namespace) -> Dict[str, Any]:
    """Обучить, проверить и (по умолчанию) сохранить модель."""
    load_env_files([Path(args.env_file)])

    # ``database.models`` обязателен до первого запроса: расширенные модели
    # ссылаются на ``Region`` из ``database.models`` строкой, и без импорта
    # маппер не находит класс (тот же приём, что в export_training_sample.py).
    import database.models  # noqa: F401,E402
    from database.connection import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        themes = await fetch_canonical_themes(session)
        posts = await fetch_labeled(
            session,
            limit=args.limit,
            themes=themes or None,
            operator_only=args.operator_only,
        )
    if not posts:
        raise SystemExit(
            "ЗЕРНО: корпус пуст — обучать не на чем. "
            "Проверь DATABASE_URL и --limit (в базе должны быть вердикты с текстом)."
        )
    train_posts, holdout_posts = split_by_time(posts, holdout_days=args.holdout_days)
    if not train_posts:
        raise SystemExit(
            "ЗЕРНО: обучающая выборка пуста. Уменьши --holdout-days или увеличь --limit."
        )
    if not holdout_posts:
        raise SystemExit(
            "ЗЕРНО: проверочная выборка пуста — не на чем мерить. "
            "Уменьши --holdout-days (по умолчанию 7) или увеличь --limit."
        )
    # Третье разрезание: пороги подбираются на постах, которых сеть не видела
    # при обучении, но которые старше проверки.
    fit_posts, calibration_posts = split_calibration(
        train_posts, fraction=args.calibration_fraction
    )
    if not calibration_posts:
        calibration_posts = fit_posts

    is_linear = bool(args.linear)
    net = (
        LinearZerne(buckets=args.buckets, margin=args.margin)
        if is_linear
        else Zerne(margin=args.margin)
    )
    action_classes = sorted({p.action for p in train_posts})
    for name in action_classes:
        net.add_class(HEAD_ACTION, name)
    theme_classes = sorted({p.theme for p in train_posts if p.action == "publish" and p.theme})
    for name in theme_classes:
        net.add_class(HEAD_THEME, name)

    started = time.perf_counter()
    if is_linear:
        # Перцептрон: несколько эпох с перемешиванием; каждая ошибка двигает
        # веса двух классов (истинного и предсказанного).
        rng = random.Random(42)
        for epoch in range(max(1, args.epochs)):
            shuffled = list(fit_posts)
            rng.shuffle(shuffled)
            for post in shuffled:
                net.learn_text(post.text, post.action, post.theme)
            print(f"linear epoch {epoch + 1}/{args.epochs}", flush=True)
    else:
        # Таблица частот нужна ДО обучения: «редкие гранулы» — это и есть
        # характерные, и без таблицы отпечатки ростков вырождаются в шум.
        net.df = document_frequency(
            [post.text for post in train_posts],
            sample_every=args.df_sample_every,
        )
        for index, post in enumerate(fit_posts):
            net.learn_text(post.text, post.action, post.theme)
            if index % args.soft_prune_every == 0:
                # Мягкая обрезка: таблицы не растут без предела, но фон не
                # пересобирается — иначе подъёмы считались бы по сужающемуся кругу
                # гранул и сеть училась бы на собственном эхе (проверено: с
                # пересборкой фона створка «удалить» перестала выигрывать вовсе).
                # Резать надо редко: сортировка таблицы на каждом посте — это
                # часы вместо минут.
                net.prune(args.soft_witnesses, min_lift=0.0, rebuild=False)
    train_seconds = time.perf_counter() - started

    if not is_linear and args.decay_factor > 1:
        net.decay(args.decay_factor)

    # Обрезка прототипов — до калибровки и оценки: оценивать надо ту модель,
    # которая поедет в бой, а не ту, что была до обрезки.
    if not is_linear:
        net.prune(args.witnesses)

    # Пороги подбираются на отдельной выборке (хвост обучающего периода):
    # подбирать их на обучающих постах — значит заранее знать ответ.
    net.calibrate(
        action_head_samples(calibration_posts),
        HEAD_ACTION,
        target_accuracy=args.accuracy_target,
    )
    net.calibrate(
        theme_head_samples(calibration_posts),
        HEAD_THEME,
        target_accuracy=args.accuracy_target,
    )

    # Ростки: посты, которых сеть не узнала, и у которых одинаковый отпечаток.
    if not is_linear:
        for post in fit_posts:
            if post.action == "publish" and post.theme:
                net.observe_unclaimed(post.text, example=post.lip)

    action_report = evaluate_action(net, holdout_posts)
    theme_report = evaluate_theme(net, holdout_posts)
    collisions = measure_collisions([p.text for p in train_posts], sample=args.collision_sample)

    model_path: Optional[Path] = None
    if not args.no_save:
        if is_linear:
            model_path = net.save(Path(args.model) if args.model else None)
        else:
            model_path = save_net(net, Path(args.model) if args.model else None)

    report: Dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "corpus": {
            "total": len(posts),
            "fit": len(fit_posts),
            "calibration": len(calibration_posts),
            "holdout": len(holdout_posts),
            "holdout_days": args.holdout_days,
            "operator_only": bool(args.operator_only),
            "themes": len(theme_classes),
            "action_classes": action_classes,
        },
        "accuracy_target": args.accuracy_target,
        "stats": dict(net.stats),
        "train_seconds": round(train_seconds, 2),
        "margin": net.margin,
        "action": action_report,
        "theme": theme_report,
        "thresholds": {
            head_name: {name: round(value, 3) for name, value in zip(head.classes, head.thresholds)}
            for head_name, head in net.heads.items()
        },
        "model_kind": "linear" if is_linear else "counts",
        "model": {
            "path": str(model_path) if model_path else "",
            "bytes": (
                model_path.stat().st_size
                if model_path
                else (net.packed_size() if not is_linear else 0)
            ),
            "buckets": getattr(net, "buckets", 0),
            "grains": 0 if is_linear else net.grain_count(),
            "witnesses": 0 if is_linear else net.witness_count(),
            "sprouts_pending": 0 if is_linear else len(net.pending_sprouts()),
        },
        "collisions": collisions,
    }
    return report


async def handle_sprouts(args: argparse.Namespace) -> Optional[Dict[str, Any]]:
    """Действия с ростками: показать, принять, отклонить.

    Сеть умеет заметить новую тему, но **назвать её не умеет**: имя даёт
    человек. Поэтому цепочка «предложил → человек назвал → попало в сеть»
    обязана иметь ручной шаг — без него росток навсегда останется
    предложением.
    """
    if not (args.list_sprouts or args.accept_sprout or args.reject_sprout):
        return None
    from modules.classifier.zerne.linear import LinearZerne
    from modules.classifier.zerne.store import ZerneStoreError, load_net

    target = Path(args.model) if args.model else default_path()
    try:
        net = load_net(target)
    except ZerneStoreError:
        net = None
    if net is None and LinearZerne.load(target) is not None:
        raise SystemExit(
            "ЗЕРНО: модель линейная — ростки она не ведёт. "
            "Переобучите счётчиковую модель без --linear или смотрите --list-sprouts "
            "на счётчиковой модели."
        )
    if net is None:
        raise SystemExit(
            f"ЗЕРНО: модель не найдена ({target}). Сначала обучите сеть "
            "(scripts/zerne_train.py --limit ...)."
        )
    report: Dict[str, Any] = {"model": str(target)}
    if args.accept_sprout:
        name = args.sprout_name.strip()
        if not name:
            raise SystemExit("ЗЕРНО: для принятия ростка нужно имя темы (--name).")
        if not net.accept_sprout(args.accept_sprout, name):
            raise SystemExit(f"ЗЕРНО: росток {args.accept_sprout} не найден или уже решён.")
        save_net(net, target)
        report["accepted"] = {"id": args.accept_sprout, "name": name}
    elif args.reject_sprout:
        if not net.reject_sprout(args.reject_sprout):
            raise SystemExit(f"ЗЕРНО: росток {args.reject_sprout} не найден или уже решён.")
        save_net(net, target)
        report["rejected"] = args.reject_sprout
    report["sprouts"] = [
        {
            "id": sprout.id,
            "count": sprout.count,
            "status": sprout.status,
            "name": sprout.name,
            "seeds": sprout.seeds,
            "examples": sprout.examples,
        }
        for sprout in net.sprouts.values()
    ]
    return report


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="обучение микросети сортировки постов (ЗЕРНО)")
    ap.add_argument(
        "--limit",
        type=int,
        default=60000,
        help="сколько вердиктов взять (на 60k точность заметно выше, чем на 30k)",
    )
    ap.add_argument(
        "--margin",
        type=float,
        default=0.0,
        help="добавочный запас сверх откалиброванного порога (по умолчанию 0)",
    )
    ap.add_argument(
        "--accuracy-target",
        type=float,
        default=0.83,
        help="точность среди решённых на калибровке, под которую подбирается порог",
    )
    ap.add_argument("--holdout-days", type=int, default=7, help="окно проверки в днях")
    ap.add_argument(
        "--decay-factor",
        type=int,
        default=1,
        help="затухание: счётчики делятся на это число (1 — не затухать)",
    )
    ap.add_argument(
        "--calibration-fraction",
        type=float,
        default=0.2,
        help="доля обучающего периода, отрезаемая под калибровку порогов",
    )
    ap.add_argument(
        "--witnesses",
        type=int,
        default=2048,
        help="сколько свидетелей оставить у створки",
    )
    ap.add_argument(
        "--soft-witnesses",
        type=int,
        default=60000,
        help="потолок таблицы одного класса во время обучения",
    )
    ap.add_argument(
        "--soft-prune-every",
        type=int,
        default=2000,
        help="каждый N-й пост обрезать таблицы (чаще — дорого)",
    )
    ap.add_argument(
        "--df-sample-every",
        type=int,
        default=5,
        help="брать каждый N-й пост для таблицы частот гранул",
    )
    ap.add_argument("--model", default="", help="куда писать модель (по умолчанию — путь пакета)")
    ap.add_argument(
        "--linear",
        action="store_true",
        help="обучить линейную модель (перцептрон по хешированным корзинам) вместо счётчиков",
    )
    ap.add_argument(
        "--buckets",
        type=int,
        default=1 << 20,
        help="сколько корзин у линейной модели (степень двойки)",
    )
    ap.add_argument(
        "--epochs",
        type=int,
        default=2,
        help="эпох обучения линейной модели",
    )
    ap.add_argument("--env-file", default=str(_ROOT / "config" / "local-stand.env"))
    ap.add_argument("--report", default="", help="куда писать отчёт в JSON")
    ap.add_argument("--operator-only", action="store_true", help="только правки оператора")
    ap.add_argument("--no-save", action="store_true", help="не писать модель на диск")
    ap.add_argument("--collision-sample", type=int, default=5000)
    ap.add_argument("--list-sprouts", action="store_true", help="показать ростки модели")
    ap.add_argument("--accept-sprout", default="", help="принять росток по id")
    ap.add_argument("--sprout-name", default="", help="имя темы для принятого ростка")
    ap.add_argument("--reject-sprout", default="", help="отклонить росток по id")
    args = ap.parse_args(argv)

    sprouts_report = asyncio.run(handle_sprouts(args))
    if sprouts_report is not None:
        text = json.dumps(sprouts_report, ensure_ascii=False, indent=2)
        print(text)
        if args.report:
            target = Path(args.report)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        return 0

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
