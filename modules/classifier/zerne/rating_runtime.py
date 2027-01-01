"""Рантайм ZernoR: подставить рейтинг постам волны и строкам аудита.

Рейтинг считается один раз и кладётся в пост как ``_zerno_rating`` — тот же
ключ читают квота тем, сборщик сводки и хедлайнер. Иначе три места считали бы
три разных рейтинга, и «самый популярный» значило бы разное в одном конвейере.

Контекст (размер сообщества и главной группы района) тянется пачкой на волну,
а не запросом на каждый пост. Модель грузится с кэшем по mtime: переобучение
подхватывается без рестарта процесса. Любой отказ — fail-open: посты остаются
с прежней формулой, волна не встаёт.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Iterable, Optional, Sequence

from modules.classifier.zerne.rating import RatingFeatures, features_from_post, load_cached

logger = logging.getLogger(__name__)

_MISSING = object()


def zerne_rating_enabled() -> bool:
    """Гейт ZernoR (env ``ZERNE_RATING_ENABLED``), дефолт выкл — откат без деплоя."""
    import os

    return os.getenv("ZERNE_RATING_ENABLED", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def owner_id_from_lip(lip: Any) -> int:
    """``{abs(owner_id)}_{post_id}`` → abs(owner_id); 0, если lip кривой."""
    try:
        return abs(int(str(lip).split("_", 1)[0]))
    except (TypeError, ValueError, AttributeError):
        return 0


def owner_id_from_post(post: Dict[str, Any]) -> int:
    """Владелец поста из словаря ВК (owner_id/from_id) или из lip."""
    for key in ("owner_id", "from_id"):
        value = post.get(key)
        if value is not None:
            try:
                return abs(int(value))
            except (TypeError, ValueError):
                pass
    return owner_id_from_lip(post.get("lip"))


async def _community_members(session, owner_ids: Iterable[int]) -> Dict[int, Optional[int]]:
    """abs(vk_id) → members_count (дубль группы в регионах — max)."""
    owners = {int(o) for o in owner_ids if int(o) > 0}
    if not owners:
        return {}
    try:
        from sqlalchemy import select

        from database.models import Community

        rows = (
            await session.execute(
                select(Community.vk_id, Community.members_count).where(
                    Community.vk_id.in_([-o for o in owners])
                )
            )
        ).all()
    except Exception as exc:  # noqa: BLE001 — контекст не важен волне
        logger.warning("ZernoR: размеры сообществ не прочитаны: %s", exc)
        return {}
    out: Dict[int, Optional[int]] = {}
    for vk_id, members in rows:
        try:
            key = abs(int(vk_id))
        except (TypeError, ValueError):
            continue
        if members is None:
            out.setdefault(key, None)
            continue
        current = out.get(key)
        if current is None or int(members) > int(current):
            out[key] = int(members)
    return out


async def _region_members(session, region_code: str) -> Optional[int]:
    """Подписчики главной группы региона (последний снимок); None — не знаем."""
    try:
        from sqlalchemy import select

        from database.models import Region, RegionMemberSnapshot

        value = (
            await session.execute(
                select(RegionMemberSnapshot.members_count)
                .join(Region, Region.id == RegionMemberSnapshot.region_id)
                .where(Region.code == region_code)
                .order_by(RegionMemberSnapshot.snapshot_date.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return int(value) if value is not None else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("ZernoR: размер района не прочитан (%s): %s", region_code, exc)
        return None


async def attach_rating_scores(
    session,
    posts: Sequence[Dict[str, Any]],
    *,
    region_code: str,
    now: Optional[float] = None,
) -> int:
    """Проставить ``post["_zerno_rating"]`` постам волны. Возвращает число оценённых.

    Гейт выключен или модели нет — ничего не делает и возвращает 0.
    Оценка поста без измеренных просмотров — ``None``: он уходит в хвост,
    как и раньше (не ноль и не выдуманный балл).
    """
    if not posts or not zerne_rating_enabled():
        return 0
    net = load_cached()
    if net is None:
        logger.warning("ZernoR включён, но модель не найдена — остаёмся на формуле")
        return 0
    try:
        owner_ids = {owner_id_from_post(p) for p in posts}
        community = await _community_members(session, owner_ids)
        region = await _region_members(session, region_code)
        current = time.time() if now is None else float(now)
        scored = 0
        for post in posts:
            try:
                features = features_from_post(
                    post,
                    community_members=community.get(owner_id_from_post(post)),
                    region_members=region,
                    now=current,
                )
                post["_zerno_rating"] = net.score(features)
                if post["_zerno_rating"] is not None:
                    scored += 1
            except Exception as exc:  # noqa: BLE001 — один пост не валит волну
                post["_zerno_rating"] = None
                logger.warning("ZernoR: пост не оценён: %s", exc)
        return scored
    except Exception as exc:  # noqa: BLE001
        logger.error("ZernoR: расчёт рейтинга волны не удался — формула: %s", exc)
        return 0


def features_from_audit_row(
    row: Any,
    *,
    community_members: Optional[int],
    region_members: Optional[int],
) -> RatingFeatures:
    """Признаки из строки ``collected_post_audit`` (сборник/витрина)."""
    published_at = getattr(row, "published_at", None)
    measured_at = getattr(row, "metrics_updated_at", None) or getattr(row, "collected_at", None)
    age_hours = None
    if published_at and measured_at:
        age_hours = max(0.0, (measured_at - published_at).total_seconds() / 3600.0)
    return RatingFeatures(
        views=getattr(row, "views", None),
        age_hours=age_hours,
        has_media=bool(getattr(row, "has_media", False)),
        text_len=len(getattr(row, "post_text", None) or ""),
        likes=getattr(row, "likes", None),
        comments=getattr(row, "comments", None),
        reposts=getattr(row, "reposts", None),
        community_members=community_members,
        region_members=region_members,
    )


async def score_audit_rows(
    session,
    rows: Sequence[Any],
    *,
    region_code: str,
) -> Dict[str, Optional[float]]:
    """lip → балл ZernoR для строк аудита (сборник). Пусто — гейт/модель недоступны."""
    if not rows or not zerne_rating_enabled():
        return {}
    net = load_cached()
    if net is None:
        return {}
    try:
        owner_ids = {owner_id_from_lip(getattr(r, "lip", "")) for r in rows}
        community = await _community_members(session, owner_ids)
        region = await _region_members(session, region_code)
        out: Dict[str, Optional[float]] = {}
        for row in rows:
            lip = str(getattr(row, "lip", "") or "")
            if not lip:
                continue
            features = features_from_audit_row(
                row,
                community_members=community.get(owner_id_from_lip(lip)),
                region_members=region,
            )
            out[lip] = net.score(features)
        return out
    except Exception as exc:  # noqa: BLE001
        logger.error("ZernoR: расчёт рейтинга строк аудита не удался: %s", exc)
        return {}
