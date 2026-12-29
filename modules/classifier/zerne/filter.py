"""ZernoSP как фильтр волны: сеть сама убирает посты, которые считает мусором.

**Решение владельца 29.12.2026** (P300): режим ввода ЗЕРНО — «фильтр».
Микросеть отвечает на вопрос «этот пост точно в мусор?» и блокирует только
уверенный ``delete``; остальные действия (``publish``, ``hold``) она не
трогает — отбор и вердикты большой модели остаются как были.

**Порог — из данных.** 29.12.2026 на holdout 20–27.12 (15 773 поста):
при пороге 0.95 фильтр убирает 14,4 % постов, точность блокировки
``delete`` — 98,6 %, теряется 0,39 % публикуемых (31 из 7969). Порог
переопределяется ``ZERNE_FILTER_THRESHOLD``.

**Правила.**

* **Fail-open.** Модели нет / ошибка / гейт выключен → набор пустой, волна
  идёт как шла.
* **HITL главнее.** Правка оператора ``action=publish`` снимает блокировку
  (как в ``enforce``): человек не должен спорить с сетью.
* **Гейт.** ``ZERNE_FILTER_ENABLED=1`` включает фильтр; по умолчанию выкл.
  ``ZERNE_FILTER_REGION_CODES`` (CSV) сужает регионы, пусто — все.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Sequence, Set

logger = logging.getLogger(__name__)

#: Уверенность, с которой ``delete`` считается достаточно надёжным для блокировки.
DEFAULT_THRESHOLD = 0.95


def filter_enabled() -> bool:
    """Включён ли фильтр ZernoSP (env ``ZERNE_FILTER_ENABLED``). Дефолт — выкл."""
    return os.getenv("ZERNE_FILTER_ENABLED", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def get_filter_threshold() -> float:
    """Порог уверенности ``delete``: env ``ZERNE_FILTER_THRESHOLD`` или 0.95."""
    raw = os.getenv("ZERNE_FILTER_THRESHOLD", "").strip()
    if raw:
        try:
            value = float(raw)
            if 0.0 <= value <= 1.0:
                return value
        except ValueError:
            pass
        logger.warning(
            "ЗЕРНО-фильтр: ZERNE_FILTER_THRESHOLD=%r — не число 0..1, беру %.2f",
            raw,
            DEFAULT_THRESHOLD,
        )
    return DEFAULT_THRESHOLD


def get_filter_region_allowlist() -> List[str]:
    """Регионы, где фильтр включён (CSV; пусто = все)."""
    raw = os.getenv("ZERNE_FILTER_REGION_CODES", "") or ""
    return [code.strip() for code in raw.replace(";", ",").split(",") if code.strip()]


def _as_action(value: Any) -> str:
    """Строка-действие из значения правки оператора."""
    if isinstance(value, str):
        return value.strip().lower()
    if isinstance(value, dict):
        for key in ("action", "value"):
            inner = value.get(key)
            if isinstance(inner, str) and inner:
                return inner.strip().lower()
    return ""


def blocked_by_model(
    posts: Sequence[Dict[str, Any]],
    region_code: str,
    net: Any,
    threshold: float,
) -> Set[str]:
    """lip'ы, которые сеть уверенно считает ``delete``."""
    from utils.post_utils import post_lip

    blocked: Set[str] = set()
    for post in posts:
        lip = post_lip(post)
        if not lip:
            continue
        text = str(post.get("text") or "").strip()
        if not text:
            continue
        owner = lip.split("_")[0]
        suggestion = net.assess(text, {"region": region_code, "owner": owner, "lip": lip})
        if suggestion.get("action") != "delete":
            continue
        if float(suggestion.get("confidence") or 0.0) >= threshold:
            blocked.add(lip)
    return blocked


def apply_operator_overrides(blocked: Set[str], operator_actions: Dict[str, str]) -> Set[str]:
    """Правка оператора ``action=publish`` снимает блокировку сети."""
    return {lip for lip in blocked if operator_actions.get(lip) != "publish"}


async def _operator_actions_for(session, lips: Set[str]) -> Dict[str, str]:
    """Последняя правка действия оператора по каждому lip."""
    if session is None or not lips:
        return {}
    from sqlalchemy import select

    import database.models  # noqa: F401
    from database.models_extended import ClassificationCorrection, ContentClassification

    rows = (
        await session.execute(
            select(
                ContentClassification.lip,
                ClassificationCorrection.operator_value,
                ClassificationCorrection.created_at,
            )
            .join(
                ClassificationCorrection,
                ClassificationCorrection.classification_id == ContentClassification.id,
            )
            .where(
                ClassificationCorrection.verdict_type == "action",
                ClassificationCorrection.outcome == "correct",
                ContentClassification.lip.in_(list(lips)),
            )
            .order_by(ClassificationCorrection.created_at.asc())
        )
    ).all()
    out: Dict[str, str] = {}
    for lip, value, _created_at in rows:
        action = _as_action(value)
        if action:
            out[str(lip)] = action
    return out


async def filter_wave_with_zerne(
    session,
    posts: Sequence[Dict[str, Any]],
    *,
    region_code: str,
) -> Set[str]:
    """lip'ы постов волны, которые ZernoSP уверенно отправляет в мусор.

    Никогда не бросает: ошибка модели — это пустой набор (fail-open).
    """
    if not filter_enabled() or not posts or not region_code:
        return set()
    allow = get_filter_region_allowlist()
    if allow and region_code not in allow:
        return set()
    try:
        from modules.classifier.zerne.hook import load_cached
        from modules.classifier.zerne.sortpost import ZernoSP

        net = load_cached()
        if net is None or not isinstance(net, ZernoSP):
            return set()
        blocked = blocked_by_model(posts, region_code, net, get_filter_threshold())
        if blocked:
            overrides = await _operator_actions_for(session, blocked)
            blocked = apply_operator_overrides(blocked, overrides)
        return blocked
    except Exception as exc:  # noqa: BLE001 — фильтр не имеет права ронять волну
        logger.warning("ЗЕРНО-фильтр не отработал — fail-open: %s: %s", type(exc).__name__, exc)
        return set()


__all__ = [
    "DEFAULT_THRESHOLD",
    "apply_operator_overrides",
    "blocked_by_model",
    "filter_enabled",
    "filter_wave_with_zerne",
    "get_filter_region_allowlist",
    "get_filter_threshold",
]
