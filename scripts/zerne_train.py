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
import os
import random
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
if not (_ROOT / "config").is_dir():
    _ROOT = Path.cwd()
sys.path.insert(0, str(_ROOT))

from modules.classifier.zerne.corpus import (  # noqa: E402
    LabeledPost,
    action_head_samples,
    apply_donor_local_rules,
    fetch_canonical_themes,
    fetch_labeled,
    fetch_owner_metadata,
    fetch_region_metadata,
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
from modules.classifier.zerne.sortpost import ZernoSP  # noqa: E402
from modules.classifier.zerne.store import default_path, save_net  # noqa: E402
from modules.prod_env import load_env_files  # noqa: E402


def post_context(post: LabeledPost) -> Dict[str, Any]:
    """Контекст поста для ZernoSP: район, владелец и признаки дубля."""
    context: Dict[str, Any] = {
        "region": post.region_code or "",
        "owner": post.lip.split("_")[0] if post.lip else "",
        "lip": post.lip,
    }
    context.update(post.context)
    return context


def decide_post(net: Any, post: LabeledPost):
    """Решение модели по посту; старые модели контекст не понимают."""
    if isinstance(net, ZernoSP):
        return net.decide(post.text, post_context(post))
    return net.decide(post.text)


def attach_duplicate_context(posts: Sequence[LabeledPost]) -> None:
    """Проставить контекст «этот текст уже был» по хронологии корпуса.

    Модель видит только пост, а большая модель ставит ``delete`` повтору,
    оригинал которого уже был в потоке. Признак считается по прошлым постам,
    поэтому на проверке утечки из будущего нет.
    """
    ordered = sorted(posts, key=lambda p: p.created_at or datetime.min)
    seen_region: Dict[tuple, int] = {}
    seen_global: Dict[str, int] = {}
    seen_prefix: Dict[tuple, int] = {}
    last_seen: Dict[tuple, datetime] = {}
    for post in ordered:
        key = re.sub(r"\s+", " ", (post.text or "").lower()).strip()
        region = post.region_code or ""
        prefix = key[:100]
        age = -1.0
        if (region, key) in last_seen and post.created_at and last_seen[(region, key)]:
            age = round((post.created_at - last_seen[(region, key)]).total_seconds() / 3600, 1)
        post.context.update(
            {
                "dup_region": 1 if (region, key) in seen_region else 0,
                "dup_global": 1 if key in seen_global else 0,
                "dup_prefix": 1 if (region, prefix) in seen_prefix else 0,
                "dup_age_h": age,
            }
        )
        seen_region[(region, key)] = seen_region.get((region, key), 0) + 1
        seen_global[key] = seen_global.get(key, 0) + 1
        seen_prefix[(region, prefix)] = seen_prefix.get((region, prefix), 0) + 1
        if post.created_at:
            last_seen[(region, key)] = post.created_at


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
        decision = decide_post(net, post)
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
        decision = decide_post(net, post)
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


def evaluate_baseline(path: Path, posts: Sequence[LabeledPost]) -> Dict[str, Any]:
    """Замерить прежнюю модель на том же holdout — честное сравнение перед подменой.

    Хранимая в модели ``accuracy_all_action`` посчитана на своём (более старом)
    окне проверки; сравнивать её с новой цифрой на новом окне — значит решать
    судьбу модели по разным задачам. Поэтому прежнюю модель гоняем по тем же
    постам, что и новую.
    """
    net = ZernoSP.load(Path(path))
    if net is None:
        return {}
    return {
        "path": str(path),
        "action": evaluate_action(net, posts),
        "theme": evaluate_theme(net, posts),
    }


async def _load_corpus(
    args: argparse.Namespace,
) -> Tuple[set, List[LabeledPost], Dict[str, List[str]], Dict[str, Dict[str, Any]]]:
    """Прочитать корпус из БД с повторами.

    Ночное переобучение не должно молча пропадать из-за того, что PostgreSQL
    ещё поднимается: 27.12.2026 первый же запрос упал ``ConnectionRefusedError``,
    и недельное обучение не состоялось. Повторы ограничены; если БД так и не
    ответила — падаем с явным сообщением, а не рисуем «готово».
    """
    from sqlalchemy.exc import InterfaceError, OperationalError

    import database.models  # noqa: F401,E402
    from database.connection import AsyncSessionLocal

    attempts = max(1, int(os.getenv("ZERNE_DB_ATTEMPTS", "6")))
    delay = max(0.0, float(os.getenv("ZERNE_DB_DELAY_SECONDS", "10")))
    last_error: Optional[BaseException] = None
    for attempt in range(1, attempts + 1):
        try:
            async with AsyncSessionLocal() as session:
                themes = await fetch_canonical_themes(session)
                if args.themes:
                    themes = {name.strip() for name in args.themes.split(",") if name.strip()}
                posts = await fetch_labeled(
                    session,
                    limit=args.limit,
                    themes=themes or None,
                    operator_only=args.operator_only,
                )
                # Правило «донор — только свой район»: не про район — delete
                # (метка оператора главнее, её apply_donor_local_rules не трогает).
                posts = apply_donor_local_rules(posts)
                owner_meta = await fetch_owner_metadata(session)
                region_meta = await fetch_region_metadata(session)
            return themes, posts, owner_meta, region_meta
        except (OperationalError, InterfaceError, OSError) as exc:
            last_error = exc
            if attempt >= attempts:
                break
            print(
                f"ЗЕРНО: БД недоступна (попытка {attempt}/{attempts}): "
                f"{type(exc).__name__}: {exc}; повтор через {delay:.0f} с",
                flush=True,
            )
            await asyncio.sleep(delay)
    raise SystemExit(
        f"ЗЕРНО: БД недоступна после {attempts} попыток: "
        f"{type(last_error).__name__ if last_error else '?'}: {last_error}"
    )


async def train(args: argparse.Namespace) -> Dict[str, Any]:
    """Обучить, проверить и (по умолчанию) сохранить модель."""
    load_env_files([Path(args.env_file)])

    themes, posts, owner_meta, region_meta = await _load_corpus(args)
    if not posts:
        raise SystemExit(
            "ЗЕРНО: корпус пуст — обучать не на чем. "
            "Проверь DATABASE_URL и --limit (в базе должны быть вердикты с текстом)."
        )
    attach_duplicate_context(posts)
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
    is_sortpost = bool(args.sortpost)
    is_linear = bool(args.linear) and not is_sortpost
    epochs = args.epochs if args.epochs else (3 if is_sortpost else 2)
    if is_sortpost:
        # ZernoSP решает каждый пост и не использует порог-запас: калибровочная
        # выборка ему не нужна, поэтому на обучение идёт весь train_posts.
        fit_posts = list(train_posts)
        calibration_posts = []
    else:
        # Третье разрезание: пороги подбираются на постах, которых сеть не видела
        # при обучении, но которые старше проверки.
        fit_posts, calibration_posts = split_calibration(
            train_posts, fraction=args.calibration_fraction
        )
        if not calibration_posts:
            calibration_posts = fit_posts
    if is_sortpost:
        buckets = args.buckets or (1 << 21)
        net = ZernoSP(
            buckets=buckets,
            margin=args.margin,
            owners=owner_meta,
            regions=region_meta,
            loss=args.loss,
        )
    elif is_linear:
        net = LinearZerne(buckets=args.buckets or (1 << 20), margin=args.margin)
    else:
        net = Zerne(margin=args.margin)
    action_classes = sorted({p.action for p in train_posts})
    for name in action_classes:
        net.add_class(HEAD_ACTION, name)
    theme_classes = sorted({p.theme for p in train_posts if p.action == "publish" and p.theme})
    if is_sortpost:
        theme_classes = sorted(set(theme_classes) | set(themes or ()))
    for name in theme_classes:
        net.add_class(HEAD_THEME, name)

    started = time.perf_counter()
    if is_sortpost:
        # SGD по кросс-энтропии: несколько эпох с перемешиванием;
        # темп обучения — расписание 1/(alpha*(t+t0)), как у SGDClassifier.
        # Правка оператора весомее согласия MiniMax: она приносит новый сигнал.
        rng = random.Random(42)
        for epoch in range(max(1, epochs)):
            shuffled = list(fit_posts)
            rng.shuffle(shuffled)
            for index, post in enumerate(shuffled):
                if post.source == "operator":
                    weight = args.operator_weight
                elif post.source == "rule":
                    weight = args.rule_weight
                else:
                    weight = 1.0
                net.train_example(
                    post.text,
                    post.action,
                    post.theme,
                    context=post_context(post),
                    alpha=args.alpha,
                    weight=weight,
                )
                if index and index % 20000 == 0:
                    print(
                        f"sortpost epoch {epoch + 1}/{epochs} {index}/{len(shuffled)}",
                        flush=True,
                    )
            print(f"sortpost epoch {epoch + 1}/{epochs} done", flush=True)
    elif is_linear:
        # Перцептрон: несколько эпох с перемешиванием; каждая ошибка двигает
        # веса двух классов (истинного и предсказанного).
        rng = random.Random(42)
        for epoch in range(max(1, epochs)):
            shuffled = list(fit_posts)
            rng.shuffle(shuffled)
            for post in shuffled:
                net.learn_text(post.text, post.action, post.theme)
            print(f"linear epoch {epoch + 1}/{epochs}", flush=True)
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
    is_counts = not is_linear and not is_sortpost

    if is_counts and args.decay_factor > 1:
        net.decay(args.decay_factor)

    # Обрезка прототипов — до калибровки и оценки: оценивать надо ту модель,
    # которая поедет в бой, а не ту, что была до обрезки.
    if is_counts:
        net.prune(args.witnesses)

    # Пороги подбираются на отдельной выборке (хвост обучающего периода):
    # подбирать их на обучающих постах — значит заранее знать ответ.
    if not is_sortpost:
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
    if is_counts:
        for post in fit_posts:
            if post.action == "publish" and post.theme:
                net.observe_unclaimed(post.text, example=post.lip)

    action_report = evaluate_action(net, holdout_posts)
    theme_report = evaluate_theme(net, holdout_posts)
    baseline_report: Dict[str, Any] = {}
    if args.compare_model:
        baseline_report = evaluate_baseline(Path(args.compare_model), holdout_posts)
    collisions = (
        {}
        if is_sortpost
        else measure_collisions([p.text for p in train_posts], sample=args.collision_sample)
    )

    model_path: Optional[Path] = None
    if is_sortpost:
        net.stats["accuracy_all_action"] = round(action_report["accuracy_all"], 4)
        net.stats["accuracy_all_theme"] = round(theme_report["accuracy_all_publish"], 4)
    if not args.no_save:
        if is_sortpost or is_linear:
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
            "operator": sum(1 for p in train_posts if p.source == "operator"),
            "operator_weight": args.operator_weight,
            "rule": sum(1 for p in train_posts if p.source == "rule"),
            "rule_weight": args.rule_weight,
            "themes": len(theme_classes),
            "action_classes": action_classes,
        },
        "accuracy_target": args.accuracy_target,
        "stats": dict(net.stats),
        "train_seconds": round(train_seconds, 2),
        "margin": net.margin,
        "action": action_report,
        "theme": theme_report,
        "baseline": baseline_report,
        "thresholds": {
            head_name: {name: round(value, 3) for name, value in zip(head.classes, head.thresholds)}
            for head_name, head in net.heads.items()
        },
        "model_kind": "sortpost" if is_sortpost else ("linear" if is_linear else "counts"),
        "model": {
            "path": str(model_path) if model_path else "",
            "bytes": (
                model_path.stat().st_size if model_path else (net.packed_size() if is_counts else 0)
            ),
            "buckets": getattr(net, "buckets", 0),
            "grains": net.grain_count() if is_counts else 0,
            "witnesses": net.witness_count() if is_counts else 0,
            "sprouts_pending": len(net.pending_sprouts()) if is_counts else 0,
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


async def handle_retrain_themes(args: argparse.Namespace) -> Optional[Dict[str, Any]]:
    """Быстро переучить тематическую голову ZernoSP под новый список тем.

    Голова действия не трогается: меняется только соответствие «пост → тема».
    """
    if not getattr(args, "retrain_themes", False):
        return None
    load_env_files([Path(args.env_file)])
    import database.models  # noqa: F401,E402
    from database.connection import AsyncSessionLocal

    target = Path(args.model) if args.model else default_path()
    net = ZernoSP.load(target)
    if net is None:
        raise SystemExit(
            f"ЗЕРНО: модель ZernoSP не найдена ({target}). Сначала обучите её "
            "(scripts/zerne_train.py --sortpost ...)."
        )
    async with AsyncSessionLocal() as session:
        themes = await fetch_canonical_themes(session)
        if args.themes:
            themes = {name.strip() for name in args.themes.split(",") if name.strip()}
        posts = await fetch_labeled(
            session,
            limit=args.limit,
            themes=themes or None,
            operator_only=args.operator_only,
        )
    attach_duplicate_context(posts)
    samples = [
        (post.text, post.theme, post_context(post))
        for post in posts
        if post.action == "publish" and post.theme
    ]
    started = time.perf_counter()
    report = net.retrain_themes(
        samples,
        epochs=args.theme_epochs,
        themes=sorted(themes) if themes else None,
    )
    seconds = time.perf_counter() - started
    if not args.no_save:
        net.save(target)
    return {
        "model": str(target),
        "retrain_seconds": round(seconds, 2),
        "examples_total": len(samples),
        **report,
    }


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
        "--sortpost",
        action="store_true",
        help="обучить Зерно-СортПост (ZernoSP): softmax над словами и контекстом",
    )
    ap.add_argument(
        "--linear",
        action="store_true",
        help="обучить линейную модель (перцептрон по хешированным корзинам) вместо счётчиков",
    )
    ap.add_argument(
        "--buckets",
        type=int,
        default=0,
        help="сколько корзин у модели (0 — по умолчанию: ZernoSP 2^21, линейная 2^20)",
    )
    ap.add_argument(
        "--epochs",
        type=int,
        default=None,
        help="эпох обучения модели (по умолчанию: 3 для ZernoSP, 2 для остальных)",
    )
    ap.add_argument(
        "--alpha",
        type=float,
        default=1e-4,
        help="L2-регуляризация ZernoSP (по умолчанию 1e-4)",
    )
    ap.add_argument(
        "--operator-weight",
        type=float,
        default=2.0,
        help="вес правки оператора при обучении ZernoSP (согласие — 1.0)",
    )
    ap.add_argument(
        "--rule-weight",
        type=float,
        default=2.0,
        help="вес примера правила донора («только свой район») при обучении ZernoSP",
    )
    ap.add_argument(
        "--loss",
        default="ovr",
        choices=["ovr", "softmax"],
        help="функция потерь ZernoSP: ovr (по умолчанию, как SGDClassifier) или softmax",
    )
    ap.add_argument(
        "--themes",
        default="",
        help="новый список тем через запятую (по умолчанию — канонические из БД)",
    )
    ap.add_argument(
        "--compare-model",
        default="",
        help="прежняя модель: замерить её на том же holdout для честного сравнения",
    )
    ap.add_argument(
        "--retrain-themes",
        action="store_true",
        help="только переучить голову темы ZernoSP под --themes, не трогая действие",
    )
    ap.add_argument(
        "--theme-epochs",
        type=int,
        default=2,
        help="эпох переучивания тематической головы",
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

    retrain_report = asyncio.run(handle_retrain_themes(args))
    if retrain_report is not None:
        text = json.dumps(retrain_report, ensure_ascii=False, indent=2)
        print(text)
        if args.report:
            target = Path(args.report)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        return 0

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
