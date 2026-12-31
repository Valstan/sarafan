"""Сторож дообучения ZernoSP по накопленным правкам владельца.

**Решение владельца 31.12.2026:** «если я вношу правки то при наличии какого
то количества правок владельца доучивать нейросеть». Порог — 100 правок
(``ZERNE_RETRAIN_CORRECTIONS``), считается с момента последнего успешного
полного переобучения (``last_retrain_at`` в ``retrain_state.json``).

Недельное переобучение по расписанию и онлайн-хук остаются; сторож добавляет
внеплановый запуск, когда правок накопилось достаточно. Состояние живёт в
``classifier_run/zerne/retrain_state.json``:

* ``last_retrain_at`` — точка отсчёта новых правок (обновляется при успешном
  переобучении, в т.ч. недельном);
* ``last_trigger_at`` — когда сторож последний раз запускал переобучение,
  чтобы упавший/занятый запуск не долбил задачу каждые полчаса (кулдаун).
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

#: Сколько правок владельца накапливать до внепланового переобучения.
DEFAULT_CORRECTIONS_THRESHOLD = 100

#: Сколько часов не повторять запуск после предыдущей попытки.
DEFAULT_COOLDOWN_HOURS = 6


def state_path() -> Path:
    """Файл состояния сторожа: рядом с активной моделью ZernoSP."""
    root = Path(__file__).resolve().parents[3]
    return root / "classifier_run" / "zerne" / "retrain_state.json"


def corrections_threshold() -> int:
    """Порог правок (env ``ZERNE_RETRAIN_CORRECTIONS``; ``<=0`` — выкл.)."""
    raw = os.getenv("ZERNE_RETRAIN_CORRECTIONS", "").strip()
    if not raw:
        return DEFAULT_CORRECTIONS_THRESHOLD
    try:
        return int(raw)
    except ValueError:
        logger.warning("ЗЕРНО-переобучение: ZERNE_RETRAIN_CORRECTIONS=%r — не число", raw)
        return DEFAULT_CORRECTIONS_THRESHOLD


def cooldown_hours() -> float:
    """Кулдаун между попытками запуска (env ``ZERNE_RETRAIN_COOLDOWN_HOURS``)."""
    raw = os.getenv("ZERNE_RETRAIN_COOLDOWN_HOURS", "").strip()
    if not raw:
        return float(DEFAULT_COOLDOWN_HOURS)
    try:
        return max(0.0, float(raw))
    except ValueError:
        logger.warning("ЗЕРНО-переобучение: ZERNE_RETRAIN_COOLDOWN_HOURS=%r — не число", raw)
        return float(DEFAULT_COOLDOWN_HOURS)


def load_state(path: Optional[Path] = None) -> Dict[str, Any]:
    target = Path(path) if path else state_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(state: Dict[str, Any], path: Optional[Path] = None) -> None:
    target = Path(path) if path else state_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        logger.warning("ЗЕРНО-переобучение: состояние не сохранено (%s)", target)


def _parse(value: Any) -> Optional[datetime]:
    """ISO-строка → naive UTC (как ``created_at`` в БД)."""
    if not value:
        return None
    try:
        text = str(value)
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def mark_retrained(
    when: Optional[datetime] = None,
    path: Optional[Path] = None,
) -> None:
    """Записать момент успешного переобучения — точка отсчёта новых правок."""
    now = when or datetime.utcnow()
    state = load_state(path)
    state["last_retrain_at"] = now.isoformat()
    state.pop("last_trigger_at", None)
    save_state(state, path)


async def run_watch(
    session,
    *,
    now: Optional[datetime] = None,
    trigger: Optional[Callable[[], Any]] = None,
    path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Проверить накопление правок и при пороге запустить переобучение."""
    from sqlalchemy import func, select

    from database.models_extended import ClassificationCorrection

    threshold = corrections_threshold()
    if threshold <= 0:
        return {"status": "disabled", "threshold": threshold}
    now = now or datetime.utcnow()
    state = load_state(path)
    baseline = _parse(state.get("last_retrain_at"))
    if baseline is None:
        # Точки отсчёта нет: берём время последнего полного переобучения из
        # модели, если оно там есть; иначе стартуем счёт с этого запуска.
        try:
            from modules.classifier.zerne.hook import load_cached

            net = load_cached()
            baseline = _parse((getattr(net, "stats", {}) or {}).get("retrained_at"))
        except Exception:  # noqa: BLE001 — модель не обязана загрузиться
            baseline = None
        if baseline is None:
            state["last_retrain_at"] = now.isoformat()
            save_state(state, path)
            return {"status": "initialized", "threshold": threshold}
        state["last_retrain_at"] = baseline.isoformat()
        save_state(state, path)
    count = (
        await session.execute(
            select(func.count())
            .select_from(ClassificationCorrection)
            .where(
                ClassificationCorrection.outcome == "correct",
                ClassificationCorrection.created_at > baseline,
            )
        )
    ).scalar() or 0
    count = int(count)
    if count < threshold:
        return {"status": "waiting", "corrections": count, "threshold": threshold}
    last_trigger = _parse(state.get("last_trigger_at"))
    cooldown = cooldown_hours()
    if last_trigger and cooldown > 0 and (now - last_trigger).total_seconds() < cooldown * 3600:
        return {"status": "cooldown", "corrections": count, "threshold": threshold}
    if trigger is not None:
        trigger()
    state["last_trigger_at"] = now.isoformat()
    save_state(state, path)
    return {"status": "triggered", "corrections": count, "threshold": threshold}


__all__ = [
    "DEFAULT_CORRECTIONS_THRESHOLD",
    "DEFAULT_COOLDOWN_HOURS",
    "cooldown_hours",
    "corrections_threshold",
    "load_state",
    "mark_retrained",
    "run_watch",
    "save_state",
    "state_path",
]
