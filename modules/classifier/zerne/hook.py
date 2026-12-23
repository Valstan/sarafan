"""Хук самообучения: сеть учится на правках оператора.

**Зачем.** Сеть, которую обучают раз в сутки по расписанию, отстаёт от живого
потока: пока человек правит вердикты, новых тем уже несколько. Хук делает
одну простую вещь — каждая правка оператора сразу перевешивает гранулы в
сети, и сеть доучивается сама.

**Правила, которые здесь нельзя нарушить.**

* **Правка оператора — не точка отказа.** Если сеть не смогла обучиться (нет
  модели, битый файл, ошибка записи) — правка всё равно записана, а сеть
  пропущена. Оператор не должен знать про нашу сеть вообще.
* **Сеть не выносит решение.** Хук только перевешивает гранулы; что публикуем
  решает детерминированный конвейер, а не она.
* **Учимся на подтверждении тоже.** «Согласен со всем» — это сигнал, что
  вердикт верный: сеть закрепляет то, что и так решила правильно, весом 1.
  Правка учится вдвое весомее (вес 2): подтверждение повторяет сказанное,
  а правка приносит новый сигнал.

**Отключается переменной окружения** ``ZERNE_LEARN_ENABLED=0``.
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

from modules.classifier.zerne.net import HEAD_ACTION, HEAD_THEME, Zerne
from modules.classifier.zerne.store import load_net_safe, save_net

logger = logging.getLogger(__name__)

#: Насколько сильнее правка оператора действует на веса, чем подтверждение.
CORRECTION_STRENGTH = 2
AGREE_STRENGTH = 1

#: Кэш открытой модели: путь → (модель, время изменения файла).
_CACHE: Dict[str, Tuple[Zerne, float]] = {}
_LOCK = threading.Lock()
_LEARN_LOCK = threading.Lock()


def enabled() -> bool:
    """Включено ли самообучение (по умолчанию — да)."""
    return os.getenv("ZERNE_LEARN_ENABLED", "1").strip().lower() not in ("0", "false", "no")


def _model_path() -> Path:
    from modules.classifier.zerne.store import default_path

    return default_path()


def load_cached(path: Optional[Path] = None) -> Optional[Zerne]:
    """Прочитать модель, не перечитывая файл на каждую правку.

    Файл читается заново, если он изменился снаружи (обучение по расписанию
    или другой процесс) — иначе сеть работала бы со своей копией весов и
    молча затирала бы чужие изменения.
    """
    target = Path(path) if path else _model_path()
    key = str(target)
    try:
        mtime = target.stat().st_mtime
    except OSError:
        return None
    with _LOCK:
        cached = _CACHE.get(key)
        if cached and cached[1] == mtime:
            return cached[0]
    net = load_net_safe(target)
    if net is None:
        return None
    with _LOCK:
        _CACHE[key] = (net, mtime)
    return net


def forget_cache(path: Optional[Path] = None) -> None:
    """Забыть кэш (после записи модели извне)."""
    target = Path(path) if path else _model_path()
    with _LOCK:
        _CACHE.pop(str(target), None)


def _label_from(value: Any, fallback: str = "") -> str:
    """Строка-метка из значения вердикта."""
    if isinstance(value, str) and value:
        return value
    if isinstance(value, dict):
        for key in ("action", "theme", "value"):
            inner = value.get(key)
            if isinstance(inner, str) and inner:
                return inner
    return fallback


def learn_from_reaction(
    *,
    text: str,
    verdict_type: str,
    outcome: str,
    operator_value: Any = None,
    ai_value: Any = None,
    action: str = "",
    path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Обучить сеть на одной реакции оператора.

    ``action`` — действие поста по действующему вердикту. Тема учится только
    у публикуемых постов: у удалённого поста темы нет, и учить её «мусором»
    значит учить сеть спорить с самой собой.

    Возвращает отчёт о том, что изменилось, или ``None``, если учиться было
    не на чем. **Исключений не бросает** — хук стоит в горячем пути оператора.
    """
    if not enabled():
        return None
    if not text or not text.strip():
        return None
    target = Path(path) if path else _model_path()
    net = load_cached(target)
    if net is None:
        return None
    strength = CORRECTION_STRENGTH if outcome == "correct" else AGREE_STRENGTH
    changed = 0
    try:
        if verdict_type == "action":
            label = _label_from(operator_value) or _label_from(ai_value)
            head = net.heads[HEAD_ACTION]
            if label and label in head.classes:
                changed = head.observe(head.classes.index(label), _counts(text), weight=strength)
        elif verdict_type == "theme":
            label = _label_from(operator_value) or _label_from(ai_value)
            if label and label != "мусор" and action == "publish":
                head = net.heads[HEAD_THEME]
                if label not in head.classes:
                    net.add_class(HEAD_THEME, label)
                changed = head.observe(head.classes.index(label), _counts(text), weight=strength)
    except Exception as exc:  # noqa: BLE001 — хук не имеет права ронять правку
        logger.warning("ЗЕРНО: обучение на реакции не удалось: %s: %s", type(exc).__name__, exc)
        return None
    try:
        # Прототип створок ограничен: без обрезки сеть росла бы вечно.
        #
        # Фон при этом **пересобирается**, и это не тот же дефект, что ломал
        # обучение: при обучении пересборка шла по десяткам раз, пока таблицы
        # были ещё большими, и подъёмы считались по сужающемуся кругу гранул —
        # сеть училась на собственном эхе. Здесь таблица уже обрезана (512
        # свидетелей на створку), пересборка отбрасывает только что добавленные
        # гранулы, а главное — модель на диске и модель в памяти остаются
        # одинаковыми: при следующей загрузке фон соберётся ровно так же.
        net.prune()
        save_net(net, target)
        forget_cache(target)
    except Exception as exc:  # noqa: BLE001
        logger.warning("ЗЕРНО: модель не сохранена: %s: %s", type(exc).__name__, exc)
        return None
    return {"verdict_type": verdict_type, "changed": changed, "strength": strength}


def _counts(text: str):
    """Гранулы поста (импорт внутри — чтобы не тянуть модуль при импорте хука)."""
    from modules.classifier.zerne.grains import grains

    return grains(text)


def online_enabled() -> bool:
    """Учиться ли на новых вердиктах большой модели (по умолчанию — да).

    Отдельный выключатель от правок оператора: правки важнее, но если новая
    модель/поток мешает, онлайн-обучение можно погасить одной переменной.
    """
    return os.getenv("ZERNE_ONLINE_LEARN_ENABLED", "1").strip().lower() not in (
        "0",
        "false",
        "no",
    )


def learn_from_verdicts(
    samples: Iterable[Tuple[str, str, str]],
    *,
    weight: int = 1,
    path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Дообучить сеть на пачке новых вердиктов MiniMax/большой модели.

    samples — тройки (text, action, theme). Учимся только тому, что уже
    является допустимой меткой: действие — из классов головы, тема — только
    у публикуемых постов. Новую тему добавляем створкой (её затем можно
    переименовать/отклонить ростком — существующий механизм).

    Почему пачкой. Один вызов на вердикт означал бы save/prune на каждый
    пост; пачка из 200 вердиктов обрабатывается одним чтением модели, одной
    обрезкой и одной атомарной записью. Вызывается из record_verdicts
    после commit — ошибки сети не имеют права влиять на запись вердикта.
    """
    if not enabled() or not online_enabled():
        return None
    target = Path(path) if path else _model_path()
    with _LEARN_LOCK:
        net = load_cached(target)
        if net is None:
            return None
        seen = 0
        changed = 0
        try:
            action_head = net.heads[HEAD_ACTION]
            theme_head = net.heads[HEAD_THEME]
            for text, action, theme in samples:
                body = (text or "").strip()
                if not body or not action:
                    continue
                counts = _counts(body)
                if action in action_head.classes:
                    changed += action_head.observe(
                        action_head.classes.index(action), counts, weight=weight
                    )
                if action == "publish" and theme and theme != "мусор":
                    if theme not in theme_head.classes:
                        net.add_class(HEAD_THEME, theme)
                    changed += theme_head.observe(
                        theme_head.classes.index(theme), counts, weight=weight
                    )
                seen += 1
            if not seen:
                return None
            net.stats["learns"] = net.stats.get("learns", 0) + seen
            net.prune()
            save_net(net, target)
            forget_cache(target)
            return {"learned": seen, "changed": changed, "weight": weight}
        except Exception as exc:  # noqa: BLE001 — фон не имеет права ронять запись
            logger.warning(
                "ЗЕРНО: онлайн-обучение на вердиктах не удалось: %s: %s",
                type(exc).__name__,
                exc,
            )
            return None
