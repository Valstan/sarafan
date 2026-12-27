"""Метрики наших собственных публикаций для адаптивного расписания.

**Зачем отдельно от ``collected_post_audit``.** Там метрики исходных постов
доноров, а нам нужны охваты/лайки/комментарии/репосты **наших** постов в наших
группах. ``published_posts`` хранит только факт выхода и URL; ``posts``
мониторит сообщества-доноры, а наши группы туда не входят. Поэтому — своя
таблица ``published_post_metrics`` (ключ — уникальный URL) и свой фоновый круг.

**Почему ключ URL, а не id журнала.** На одну сводку в ``published_posts``
может быть несколько строк (по числу исходников), но URL у них один. Метрика
принадлежит вышедшему посту, а не строке-исходнику.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import select

from database.models_extended import PublishedPost, PublishedPostMetrics

logger = logging.getLogger(__name__)

_WALL_RE = re.compile(r"wall(-?\d+)_(\d+)")


def parse_published_url(url: Optional[str]) -> Optional[Tuple[int, int]]:
    """``https://vk.com/wall-158787639_123`` → ``(-158787639, 123)``.

    Возвращает ``None`` для не-стеновых ссылок и пустых значений. Знак owner_id
    сохраняется: без него ``wall.getById`` отдаст чужой пост.
    """
    if not url:
        return None
    m = _WALL_RE.search(str(url))
    if not m:
        return None
    try:
        return int(m.group(1)), int(m.group(2))
    except (TypeError, ValueError):
        return None


async def select_candidates(session, *, days: int = 14) -> Tuple[List[Tuple[str, str]], int]:
    """Уникальные URL наших публикаций за окно + число неразобранных.

    Возвращает ``[(url, region_code), ...]`` и ``unparsable``.
    """
    cutoff = datetime.utcnow() - timedelta(days=max(1, int(days)))
    rows = (
        await session.execute(
            select(PublishedPost.published_url, PublishedPost.region_code)
            .where(
                PublishedPost.published_url.isnot(None),
                PublishedPost.published_at >= cutoff,
            )
            .distinct()
        )
    ).all()
    out: List[Tuple[str, str]] = []
    unparsable = 0
    for url, region_code in rows:
        if not url:
            continue
        if parse_published_url(url) is None:
            unparsable += 1
            continue
        out.append((str(url), str(region_code or "")))
    return out, unparsable


def _chunks(items: Iterable[Any], size: int = 500) -> Iterable[List[Any]]:
    buf: List[Any] = []
    for item in items:
        buf.append(item)
        if len(buf) >= size:
            yield buf
            buf = []
    if buf:
        yield buf


async def _load_existing(session, urls: List[str]) -> Dict[str, PublishedPostMetrics]:
    existing: Dict[str, PublishedPostMetrics] = {}
    for chunk in _chunks(urls):
        rows = (
            await session.execute(
                select(PublishedPostMetrics).where(PublishedPostMetrics.published_url.in_(chunk))
            )
        ).scalars()
        for row in rows:
            existing[row.published_url] = row
    return existing


async def refresh_published_metrics(session, *, days: int = 14) -> Dict[str, Any]:
    """Один круг обновления метрик наших постов.

    Исключения не ловит — их ловит Celery-обвязка (как у ``refresh_metrics``).
    Нет токена / ВК не отдал ни одной метрики — явный ``ok=False``, а не
    молчаливый успех.
    """
    import vk_api

    from config.classifier import get_metrics_fetch_workers
    from modules.vk_monitor.post_metrics import fetch_metrics_for_token
    from modules.vk_token_router import get_healthy_read_token

    candidates, unparsable = await select_candidates(session, days=days)
    if not candidates:
        return {
            "ok": True,
            "checked": 0,
            "updated": 0,
            "inserted": 0,
            "unparsable_urls": unparsable,
        }

    # Один ref может встретиться в нескольких URL-вариантах — тянем его один раз.
    urls_by_ref: Dict[Tuple[int, int], List[Tuple[str, str]]] = {}
    for url, region_code in candidates:
        ref = parse_published_url(url)
        if ref is None:
            continue
        urls_by_ref.setdefault(ref, []).append((url, region_code))
    refs = list(urls_by_ref.keys())

    token = await get_healthy_read_token()
    if not token:
        logger.warning("refresh_published_metrics: живого READ-токена нет, круг пропущен")
        return {
            "ok": False,
            "error": "no_read_token",
            "checked": len(candidates),
            "updated": 0,
            "inserted": 0,
            "unparsable_urls": unparsable,
        }

    # Отпускаем соединение перед ВК: круг может идти десятки секунд.
    await session.commit()
    api = vk_api.VkApi(token=token).get_api()
    metrics = fetch_metrics_for_token(
        api,
        refs,
        token=token,
        workers=get_metrics_fetch_workers(),
    )
    if not metrics:
        logger.warning(
            "refresh_published_metrics: %d постов проверено, ни одной метрики не пришло",
            len(candidates),
        )
        return {
            "ok": False,
            "error": "no_metrics_fetched",
            "checked": len(candidates),
            "updated": 0,
            "inserted": 0,
            "unparsable_urls": unparsable,
        }

    existing = await _load_existing(session, [u for u, _ in candidates])
    now = datetime.utcnow()
    updated = 0
    inserted = 0
    for ref, urls in urls_by_ref.items():
        data = metrics.get(ref)
        if not data:
            continue
        for url, region_code in urls:
            row = existing.get(url)
            if row is None:
                row = PublishedPostMetrics(
                    published_url=url,
                    region_code=region_code or None,
                )
                session.add(row)
                inserted += 1
            else:
                updated += 1
            row.region_code = region_code or row.region_code
            row.views = data.get("views")
            row.likes = data.get("likes")
            row.comments = data.get("comments")
            row.reposts = data.get("reposts")
            row.measured_at = now
    await session.commit()
    return {
        "ok": True,
        "checked": len(candidates),
        "updated": updated,
        "inserted": inserted,
        "unparsable_urls": unparsable,
    }
