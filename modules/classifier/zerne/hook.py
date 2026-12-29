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

import inspect
import logging
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

from modules.classifier.zerne.net import HEAD_ACTION, HEAD_THEME, Zerne
from modules.classifier.zerne.store import load_net_safe, save_net

logger = logging.getLogger(__name__)

#: Насколько сильнее правка оператора действует на веса, чем подтверждение.
CORRECTION_STRENGTH = 2
AGREE_STRENGTH = 1

#: Темп онлайн-дообучения линейных голов (ZernoSP/линейная ЗЕРНО).
#:
#: Раньше он был 0.1 (``DEFAULT_LEARNING_RATE``): за 5417 обновлений на потоке
#: вердиктов 25–27.12.2026 модель ушла с 84,7 % на 81,9 % на одном и том же
#: holdout (замер 29.12.2026). Поэтому шаг маленький, а обновление идёт только
#: там, где модель ошиблась (см. ``_learn_needed``).
ONLINE_LEARNING_RATE = 0.01

#: Кэш открытой модели: путь → (модель, время изменения файла).
_CACHE: Dict[str, Tuple[Zerne, float]] = {}
_LOCK = threading.Lock()
_LEARN_LOCK = threading.Lock()


@contextmanager
def _model_lock(target: Path, timeout: float = 15.0):
    """Межпроцессная блокировка модели на время «прочитать — изменить — записать».

    ``_LEARN_LOCK`` защищает только свой процесс: celery-воркер и wave-воркер
    живут отдельными процессами и оба пишут один файл после записи вердиктов.
    Без общей блокировки последний записавший затирает пачку другого —
    наблюдение теряется молча, а сеть выглядит «обучающейся». Замок — файл
    рядом с моделью (``O_CREAT|O_EXCL``); застрявший после падения процесса
    замок снимается по возрасту.
    """
    lock_path = target.with_name(target.name + ".lock")
    deadline = time.monotonic() + timeout
    handle: Optional[int] = None
    while handle is None:
        try:
            handle = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = time.time() - lock_path.stat().st_mtime
            except OSError:
                age = 0.0
            if age > 120:
                try:
                    lock_path.unlink()
                except OSError:
                    pass
                continue
            if time.monotonic() >= deadline:
                raise TimeoutError(f"модель занята другим процессом: {lock_path}")
            time.sleep(0.05)
    try:
        try:
            os.write(handle, str(os.getpid()).encode("ascii"))
        except OSError:
            pass
        yield
    finally:
        os.close(handle)
        try:
            lock_path.unlink()
        except OSError:
            pass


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
        # Модель может быть линейной (формат zerne-linear/1): её loader
        # возвращает None, если файл не его формата, поэтому пробуем вторым.
        from modules.classifier.zerne.linear import LinearZerne

        net = LinearZerne.load(target)
    if net is None:
        # И третий формат — Зерно-СортПост (zernosp/1): логистика + контекст.
        from modules.classifier.zerne.sortpost import ZernoSP

        net = ZernoSP.load(target)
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


def _online_learning_rate() -> float:
    """Темп онлайн-обучения: ``ZERNE_ONLINE_LR`` или безопасный по умолчанию."""
    raw = os.getenv("ZERNE_ONLINE_LR", "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = 0.0
        if value > 0:
            return value
        logger.warning(
            "ЗЕРНО: ZERNE_ONLINE_LR=%r — не положительное число, беру %.3f",
            raw,
            ONLINE_LEARNING_RATE,
        )
    return ONLINE_LEARNING_RATE


def _supports_learning_rate(head) -> bool:
    """Линейная голова принимает темп обучения, счётчиковая — нет."""
    try:
        return "learning_rate" in inspect.signature(head.observe).parameters
    except (TypeError, ValueError):
        return False


def _predicted_class(head, features) -> str:
    """Что голова предсказывает сейчас (верхний класс среди активных створок)."""
    scores = head.scores(features)
    if not scores:
        return ""
    active = head.active() or list(range(len(scores)))
    best = max(active, key=lambda index: (scores[index], -index))
    return head.classes[best]


def _learn_needed(head, features, label: str) -> bool:
    """Учить ли пример: счётчиковая голова учится всегда, линейная — на ошибке.

    Счётчиковая голова «учится» подсчётом свидетелей, и пропуск правильных
    примеров исказил бы её статистику. Линейная голова — SGD: обновление на
    каждом согласии большим шагом уводило веса в переобучение на свежий поток
    (замер 29.12.2026: 84,7 % → 81,9 %). Поэтому линейная учится только там,
    где её текущее предсказание расходится с меткой.
    """
    if not _supports_learning_rate(head):
        return True
    return _predicted_class(head, features) != label


def _observe(head, class_index: int, features, *, weight: float, learning_rate: float) -> int:
    """Один шаг обучения с учётом того, умеет ли голова принимать темп."""
    if _supports_learning_rate(head):
        return head.observe(
            class_index,
            features,
            weight=weight,
            learning_rate=learning_rate,
        )
    return head.observe(class_index, features, weight=weight)


def learn_from_reaction(
    *,
    text: str,
    verdict_type: str,
    outcome: str,
    operator_value: Any = None,
    ai_value: Any = None,
    action: str = "",
    context: Optional[Dict[str, Any]] = None,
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
    strength = CORRECTION_STRENGTH if outcome == "correct" else AGREE_STRENGTH
    learning_rate = _online_learning_rate()
    changed = 0
    try:
        with _model_lock(target):
            net = load_cached(target)
            if net is None:
                return None
            try:
                features = _counts_for(net, text, context)
                if verdict_type == "action":
                    label = _label_from(operator_value) or _label_from(ai_value)
                    head = net.heads[HEAD_ACTION]
                    if label and label in head.classes and _learn_needed(head, features, label):
                        changed = _observe(
                            head,
                            head.classes.index(label),
                            features,
                            weight=strength,
                            learning_rate=learning_rate,
                        )
                elif verdict_type == "theme":
                    label = _label_from(operator_value) or _label_from(ai_value)
                    if label and label != "мусор" and action == "publish":
                        head = net.heads[HEAD_THEME]
                        if label not in head.classes:
                            net.add_class(HEAD_THEME, label)
                        if _learn_needed(head, features, label):
                            changed = _observe(
                                head,
                                head.classes.index(label),
                                features,
                                weight=strength,
                                learning_rate=learning_rate,
                            )
            except Exception as exc:  # noqa: BLE001 — хук не имеет права ронять правку
                logger.warning(
                    "ЗЕРНО: обучение на реакции не удалось: %s: %s", type(exc).__name__, exc
                )
                return None
            # Прототип створок ограничен: без обрезки сеть росла бы вечно.
            # Фон при обрезке не пересобирается суммой уцелевших свидетелей —
            # он остаётся полным счётом гранулы по корпусу (см. ``Head.prune``).
            # Иначе подъём считался бы по усечённому корпусу и модель на диске
            # разошлась бы с замером.
            net.prune()
            _save_model(net, target)
            forget_cache(target)
    except Exception as exc:  # noqa: BLE001 — хук не имеет права ронять правку
        logger.warning("ЗЕРНО: модель не сохранена: %s: %s", type(exc).__name__, exc)
        return None
    return {"verdict_type": verdict_type, "changed": changed, "strength": strength}


def _counts_for(net, text: str, context: Optional[Dict[str, Any]] = None):
    """Признаки поста в формате конкретной модели (счётчики или корзины)."""
    if hasattr(net, "feature_counts"):
        try:
            return net.feature_counts(text, context)
        except TypeError:
            return net.feature_counts(text)
    from modules.classifier.zerne.grains import grains

    return grains(text)


def _save_model(net, target: Path) -> None:
    """Атомарно сохранить модель любого поддерживаемого формата."""
    saver = getattr(net, "save", None)
    if saver is not None:
        saver(target)
    else:
        save_net(net, target)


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
    samples: Iterable[Tuple[Any, ...]],
    *,
    weight: int = 1,
    path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Дообучить сеть на пачке новых вердиктов MiniMax/большой модели.

    samples — тройки (text, action, theme) или четвёрки
    (text, action, theme, context), где context — район/владелец/дубль для
    ZernoSP. Учимся только тому, что уже является допустимой меткой:
    действие — из классов головы, тема — только у публикуемых постов и только
    из уже существующих створок. Неизвестную тему онлайн не заводим: новый
    класс создаёт человек (правка/росток), а поток вердиктов приносит и шум
    (неканонические написания вроде «novost»).

    Почему пачкой. Один вызов на вердикт означал бы save/prune на каждый
    пост; пачка из 200 вердиктов обрабатывается одним чтением модели, одной
    обрезкой и одной атомарной записью. Вызывается из record_verdicts
    после commit — ошибки сети не имеют права влиять на запись вердикта.
    """
    if not enabled() or not online_enabled():
        return None
    target = Path(path) if path else _model_path()
    learning_rate = _online_learning_rate()
    with _LEARN_LOCK:
        try:
            with _model_lock(target):
                net = load_cached(target)
                if net is None:
                    return None
                seen = 0
                changed = 0
                skipped_themes = 0
                skipped_correct = 0
                action_head = net.heads[HEAD_ACTION]
                theme_head = net.heads[HEAD_THEME]
                for sample in samples:
                    if len(sample) >= 4:
                        text, action, theme, context = (
                            sample[0],
                            sample[1],
                            sample[2],
                            sample[3],
                        )
                    else:
                        text, action, theme = sample[0], sample[1], sample[2]
                        context = None
                    body = (text or "").strip()
                    if not body or not action:
                        continue
                    counts = _counts_for(net, body, context)
                    learned_here = False
                    if action in action_head.classes:
                        if _learn_needed(action_head, counts, action):
                            changed += _observe(
                                action_head,
                                action_head.classes.index(action),
                                counts,
                                weight=weight,
                                learning_rate=learning_rate,
                            )
                            learned_here = True
                        else:
                            skipped_correct += 1
                    # Новые темы онлайн не заводим: вердикт большой модели знает
                    # лишь те темы, что есть в словаре, а его опечатки и
                    # неканонические написания — шум («novost», «sport»), который
                    # навсегда оседал бы в модели пустой створкой. Новую тему
                    # заводит человек (правка/росток), а не поток вердиктов.
                    if action == "publish" and theme and theme != "мусор":
                        if theme in theme_head.classes:
                            if _learn_needed(theme_head, counts, theme):
                                changed += _observe(
                                    theme_head,
                                    theme_head.classes.index(theme),
                                    counts,
                                    weight=weight,
                                    learning_rate=learning_rate,
                                )
                                learned_here = True
                            else:
                                skipped_correct += 1
                        else:
                            skipped_themes += 1
                    if learned_here:
                        seen += 1
                if not seen:
                    return None
                net.stats["learns"] = net.stats.get("learns", 0) + seen
                net.stats["online_learns"] = net.stats.get("online_learns", 0) + seen
                net.prune()
                _save_model(net, target)
                forget_cache(target)
                return {
                    "learned": seen,
                    "changed": changed,
                    "weight": weight,
                    "skipped_themes": skipped_themes,
                    "skipped_correct": skipped_correct,
                }
        except Exception as exc:  # noqa: BLE001 — фон не имеет права ронять запись
            logger.warning(
                "ЗЕРНО: онлайн-обучение на вердиктах не удалось: %s: %s",
                type(exc).__name__,
                exc,
            )
            return None
