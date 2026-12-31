"""Адаптивное расписание публикаций по охватам аудитории (MVP-пилот).

**Что делает.**
1. ``refresh_published_metrics`` (соседний модуль) собирает метрики наших
   вышедших постов в ``published_post_metrics``.
2. ``compute_plans`` раз в сутки считает по ним лучшие часы (MSK) для пары
   регион/тема и кладёт в ``adaptive_schedule_plans``. Данных мало — берёт
   запасные часы из статического расписания.
3. ``dispatch_due_waves`` раз в 5 минут смотрит план и запускает волну в
   назначенный час. Идемпотентность — короткий Redis-ключ на окно слота.
4. ``adaptive_excluded_regions`` убирает пилотные регионы из статической волны,
   чтобы не публиковать дважды.

**Пилот включается env, а не кодом:**
``ADAPTIVE_SCHEDULE_ENABLED=1``, ``ADAPTIVE_SCHEDULE_REGIONS=mi``,
``ADAPTIVE_SCHEDULE_THEMES=novost``. Без них все точки входа — no-op.
"""

from __future__ import annotations

import logging
import os
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from sqlalchemy import delete, select

from database.models import Region
from database.models_extended import (
    AdaptiveSchedulePlan,
    ParsingStats,
    PublishedPost,
    PublishedPostMetrics,
)

logger = logging.getLogger(__name__)

#: Запасные часы (MSK) по темам. Для новых тем — пусто, пока нет данных.
DEFAULT_HOURS: Dict[str, List[int]] = {
    "novost": [6, 10, 13, 16, 18, 20],
}

#: Окно, в котором диспетчер считает слот наступившим (минуты).
DISPATCH_WINDOW_MINUTES = 15

#: Жизнь ключа идемпотентности слота (секунды). Ключ существует внутри окна
#: слота, но не дольше: 28.12 застрявший ключ на 2 часа съел весь слот 11:40
#: (P306). Пять минут — один пропущенный тик, после него диспетчер повторит
#: попытку в пределах ``DISPATCH_WINDOW_MINUTES``.
DISPATCH_KEY_TTL_SECONDS = 300


def _env_bool(name: str, default: bool = False) -> bool:
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on", "да")


def _env_int(name: str, default: int) -> int:
    try:
        return int((os.getenv(name) or "").strip() or default)
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float((os.getenv(name) or "").strip() or default)
    except (TypeError, ValueError):
        return default


def _env_list(name: str, default: Sequence[str]) -> List[str]:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return [x.strip() for x in default if str(x).strip()]
    return [x.strip() for x in raw.split(",") if x.strip()]


def adaptive_schedule_enabled() -> bool:
    return _env_bool("ADAPTIVE_SCHEDULE_ENABLED")


def published_metrics_enabled() -> bool:
    return _env_bool("PUBLISHED_METRICS_ENABLED")


def adaptive_regions() -> List[str]:
    return _env_list("ADAPTIVE_SCHEDULE_REGIONS", [])


def adaptive_themes() -> List[str]:
    return _env_list("ADAPTIVE_SCHEDULE_THEMES", ["novost"])


def adaptive_lookback_days() -> int:
    # Окно совпадает со сбором метрик (``published_metrics`` по умолчанию 14
    # дней): иначе план объявляет 30 дней, а данные есть только за 14.
    return max(1, _env_int("ADAPTIVE_SCHEDULE_LOOKBACK_DAYS", 14))


def adaptive_top_hours() -> int:
    return max(1, min(_env_int("ADAPTIVE_SCHEDULE_TOP_HOURS", 6), 24))


def adaptive_min_samples() -> int:
    return max(1, _env_int("ADAPTIVE_SCHEDULE_MIN_SAMPLES", 2))


def adaptive_min_total() -> int:
    return max(1, _env_int("ADAPTIVE_SCHEDULE_MIN_TOTAL", 5))


def adaptive_minute() -> int:
    return max(0, min(_env_int("ADAPTIVE_SCHEDULE_MINUTE", 40), 59))


def adaptive_prior_weight() -> float:
    return max(0.0, _env_float("ADAPTIVE_SCHEDULE_PRIOR_WEIGHT", 2.0))


def adaptive_excluded_regions(theme: str) -> Set[str]:
    """Регионы, которых статическая волна темы не должна трогать в пилоте."""
    if not adaptive_schedule_enabled():
        return set()
    if theme not in set(adaptive_themes()):
        return set()
    return set(adaptive_regions())


def engagement_score(
    views: Optional[int],
    likes: Optional[int],
    comments: Optional[int],
    reposts: Optional[int],
) -> Optional[float]:
    """Охват + резонанс: просмотры и взвешенные реакции.

    ``None`` в views = не измерено; такой пост не участвует в оценке, а не
    считается нулевым (иначе «не мерили» тянет час вниз).
    """
    if views is None:
        return None
    return (
        float(views)
        + 5.0 * float(likes or 0)
        + 10.0 * float(comments or 0)
        + 20.0 * float(reposts or 0)
    )


def choose_hours(
    samples: Sequence[Tuple[int, float]],
    *,
    top_hours: int,
    min_samples: int,
    min_total: int,
    prior_weight: float,
    fallback_hours: Sequence[int],
    minute: int,
) -> List[Dict[str, Any]]:
    """Выбрать лучшие часы по (час, score) с запасом на статическое расписание.

    Сглаживание к среднему региона не даёт часу с одним случайным хитом
    обогнать час с устойчивым охватом. Не хватает данных — возвращаем запасные
    часы, а не пустой план.
    """
    if len(samples) < min_total:
        return [
            {
                "hour": int(h),
                "minute": int(minute),
                "score": None,
                "samples": 0,
                "source": "default",
            }
            for h in list(fallback_hours)[:top_hours]
        ]

    scores = [float(s) for _, s in samples]
    prior = sum(scores) / len(scores) if scores else 0.0
    by_hour: Dict[int, List[float]] = defaultdict(list)
    for hour, score in samples:
        by_hour[int(hour)].append(float(score))

    ranked: List[Tuple[float, int, int]] = []
    for hour, values in by_hour.items():
        n = len(values)
        if n < min_samples:
            continue
        smoothed = (sum(values) + prior * prior_weight) / (n + prior_weight)
        ranked.append((smoothed, hour, n))
    ranked.sort(key=lambda x: (-x[0], x[1]))

    chosen: List[Dict[str, Any]] = []
    used: Set[int] = set()
    for smoothed, hour, n in ranked[:top_hours]:
        chosen.append(
            {
                "hour": hour,
                "minute": int(minute),
                "score": round(smoothed, 2),
                "samples": n,
                "source": "metrics",
            }
        )
        used.add(hour)

    for hour in fallback_hours:
        if len(chosen) >= top_hours:
            break
        h = int(hour)
        if h in used:
            continue
        chosen.append(
            {
                "hour": h,
                "minute": int(minute),
                "score": None,
                "samples": 0,
                "source": "default",
            }
        )
        used.add(h)

    chosen.sort(key=lambda x: x["hour"])
    return chosen


async def compute_plans(
    session,
    *,
    regions: Optional[Sequence[str]] = None,
    themes: Optional[Sequence[str]] = None,
    days: Optional[int] = None,
    top_hours: Optional[int] = None,
    min_samples: Optional[int] = None,
    min_total: Optional[int] = None,
    minute: Optional[int] = None,
) -> Dict[str, Any]:
    """Пересчитать планы для регионов/тем. Возвращает сводку записи."""
    days = days if days is not None else adaptive_lookback_days()
    top_hours = top_hours if top_hours is not None else adaptive_top_hours()
    min_samples = min_samples if min_samples is not None else adaptive_min_samples()
    min_total = min_total if min_total is not None else adaptive_min_total()
    minute = minute if minute is not None else adaptive_minute()
    themes = list(themes) if themes is not None else adaptive_themes()

    if regions is None:
        region_rows = (
            await session.execute(select(Region.code).where(Region.is_active.is_(True)))
        ).all()
        region_codes = [str(code) for (code,) in region_rows]
    else:
        region_codes = [str(x) for x in regions]

    cutoff = datetime.utcnow() - timedelta(days=days)
    plans_written = 0
    fallback_count = 0

    for theme in themes:
        fallback = DEFAULT_HOURS.get(theme, [])
        for region_code in region_codes:
            rows = (
                await session.execute(
                    select(
                        PublishedPost.published_url,
                        PublishedPost.published_at,
                        PublishedPostMetrics.views,
                        PublishedPostMetrics.likes,
                        PublishedPostMetrics.comments,
                        PublishedPostMetrics.reposts,
                    )
                    .join(
                        PublishedPostMetrics,
                        PublishedPostMetrics.published_url == PublishedPost.published_url,
                    )
                    .where(
                        PublishedPost.region_code == region_code,
                        PublishedPost.wave_theme == theme,
                        PublishedPost.published_at >= cutoff,
                        PublishedPostMetrics.views.isnot(None),
                    )
                )
            ).all()

            # Одна сводка = несколько строк журнала с одним URL. Считаем её
            # один раз (иначе перевес у сводок с большим числом исходников).
            seen_urls: Set[str] = set()
            samples: List[Tuple[int, float]] = []
            for url, published_at, views, likes, comments, reposts in rows:
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)
                score = engagement_score(views, likes, comments, reposts)
                if score is None or published_at is None:
                    continue
                hour = (published_at + timedelta(hours=3)).hour
                samples.append((hour, score))

            chosen = choose_hours(
                samples,
                top_hours=top_hours,
                min_samples=min_samples,
                min_total=min_total,
                prior_weight=adaptive_prior_weight(),
                fallback_hours=fallback,
                minute=minute,
            )
            if not chosen:
                continue

            await session.execute(
                delete(AdaptiveSchedulePlan).where(
                    AdaptiveSchedulePlan.region_code == region_code,
                    AdaptiveSchedulePlan.theme == theme,
                )
            )
            now = datetime.utcnow()
            for item in chosen:
                session.add(
                    AdaptiveSchedulePlan(
                        region_code=region_code,
                        theme=theme,
                        hour=int(item["hour"]),
                        minute=int(item["minute"]),
                        score=item["score"],
                        samples=int(item["samples"]),
                        source=str(item["source"]),
                        computed_at=now,
                    )
                )
                plans_written += 1
                if item["source"] == "default":
                    fallback_count += 1
            await session.commit()

    return {
        "ok": True,
        "regions": len(region_codes),
        "themes": themes,
        "plans_written": plans_written,
        "fallback_slots": fallback_count,
        "lookback_days": days,
    }


def _async_redis_client():
    """Асинхронный клиент: синхронный Redis в корутине блокирует петлю (P253)."""
    import redis.asyncio as redis

    from config.runtime import REDIS

    return redis.Redis(
        host=REDIS["host"],
        port=REDIS["port"],
        db=REDIS["db"],
        decode_responses=True,
        socket_timeout=2.0,
        socket_connect_timeout=2.0,
    )


async def dispatch_due_waves(session) -> Dict[str, Any]:
    """Запустить волны, час которых наступил по плану (пилотные регионы)."""
    if not adaptive_schedule_enabled():
        return {"ok": True, "skipped": "disabled"}
    regions = adaptive_regions()
    themes = adaptive_themes()
    if not regions or not themes:
        return {"ok": True, "skipped": "no_pilot"}

    now_msk = datetime.utcnow() + timedelta(hours=3)
    hour_start = now_msk.replace(minute=0, second=0, microsecond=0)
    rows = (
        (
            await session.execute(
                select(AdaptiveSchedulePlan).where(
                    AdaptiveSchedulePlan.region_code.in_(regions),
                    AdaptiveSchedulePlan.theme.in_(themes),
                    AdaptiveSchedulePlan.hour == now_msk.hour,
                )
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return {"ok": True, "dispatched": [], "skipped": "no_due_plan"}

    from config.runtime import get_wave_queue
    from tasks.parsing_scheduler_tasks import parse_and_publish_theme

    client = None
    dispatched: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    try:
        client = _async_redis_client()
        for plan in rows:
            minute = int(plan.minute or 40)
            if not (minute <= now_msk.minute < minute + DISPATCH_WINDOW_MINUTES):
                continue
            # Уже была волна в этот час (ручная/предыдущая попытка) — не дублируем.
            existing = (
                await session.execute(
                    select(ParsingStats.id)
                    .where(
                        ParsingStats.region_code == plan.region_code,
                        ParsingStats.theme == plan.theme,
                        ParsingStats.run_date >= hour_start,
                    )
                    .limit(1)
                )
            ).first()
            if existing:
                skipped.append(
                    {
                        "region_code": plan.region_code,
                        "theme": plan.theme,
                        "reason": "already_ran_this_hour",
                    }
                )
                continue
            key = (
                f"setka:adaptive:dispatch:{plan.region_code}:{plan.theme}:"
                f"{now_msk.strftime('%Y-%m-%d-%H')}"
            )
            if not await client.set(key, "1", nx=True, ex=DISPATCH_KEY_TTL_SECONDS):
                # ParsingStats за этот час уже проверен выше и пуст, значит
                # ключ мог остаться от постановки, которая не дала волны (P306).
                logger.warning(
                    "adaptive dispatch: %s/%s skipped by idempotency key %s "
                    "without a ParsingStats row for hour %s",
                    plan.region_code,
                    plan.theme,
                    key,
                    hour_start.isoformat(),
                )
                skipped.append(
                    {
                        "region_code": plan.region_code,
                        "theme": plan.theme,
                        "reason": "already_dispatched",
                    }
                )
                continue
            try:
                parse_and_publish_theme.apply_async(
                    args=[plan.region_code, plan.theme],
                    queue=get_wave_queue(),
                )
            except Exception:
                # Бронь без поставленной волны — тихая потеря слота (P306):
                # снимаем ключ, чтобы следующий тик повторил попытку.
                logger.error(
                    "adaptive dispatch: enqueue failed for %s/%s; releasing key %s",
                    plan.region_code,
                    plan.theme,
                    key,
                    exc_info=True,
                )
                try:
                    await client.delete(key)
                except Exception:
                    logger.warning(
                        "adaptive dispatch: failed to release key %s",
                        key,
                        exc_info=True,
                    )
                raise
            dispatched.append(
                {
                    "region_code": plan.region_code,
                    "theme": plan.theme,
                    "hour": plan.hour,
                    "minute": minute,
                }
            )
    except Exception as exc:  # noqa: BLE001 — диспетчер не должен ронять beat
        logger.error("adaptive dispatch failed: %s", exc, exc_info=True)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "dispatched": dispatched}
    finally:
        if client is not None:
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001
                pass
    return {"ok": True, "dispatched": dispatched, "skipped": skipped}


async def plan_summary(session, *, pilot_only: bool = True) -> List[Dict[str, Any]]:
    """Сводка планов для UI: регион/тема → список часов."""
    query = select(AdaptiveSchedulePlan).order_by(
        AdaptiveSchedulePlan.region_code,
        AdaptiveSchedulePlan.theme,
        AdaptiveSchedulePlan.hour,
    )
    if pilot_only:
        regions = adaptive_regions()
        themes = adaptive_themes()
        if not regions or not themes:
            return []
        query = query.where(
            AdaptiveSchedulePlan.region_code.in_(regions),
            AdaptiveSchedulePlan.theme.in_(themes),
        )
    rows = (await session.execute(query)).scalars().all()
    grouped: Dict[Tuple[str, str], List[AdaptiveSchedulePlan]] = defaultdict(list)
    for row in rows:
        grouped[(row.region_code, row.theme)].append(row)
    out: List[Dict[str, Any]] = []
    for (region_code, theme), items in sorted(grouped.items()):
        samples = sum(int(x.samples or 0) for x in items)
        sources = {x.source for x in items}
        if sources == {"metrics"}:
            source = "metrics"
        elif sources == {"default"}:
            source = "default"
        else:
            source = "mixed"
        computed = [x.computed_at for x in items if x.computed_at]
        out.append(
            {
                "region_code": region_code,
                "theme": theme,
                "hours": [
                    {
                        "hour": int(x.hour),
                        "minute": int(x.minute or 0),
                        "score": x.score,
                        "samples": int(x.samples or 0),
                        "source": x.source,
                    }
                    for x in items
                ],
                "samples": samples,
                "source": source,
                "computed_at": max(computed).isoformat() if computed else None,
            }
        )
    return out


def adaptive_pilot_info() -> Dict[str, Any]:
    return {
        "enabled": adaptive_schedule_enabled(),
        "metrics_enabled": published_metrics_enabled(),
        "regions": adaptive_regions(),
        "themes": adaptive_themes(),
        "lookback_days": adaptive_lookback_days(),
        "top_hours": adaptive_top_hours(),
        "min_samples": adaptive_min_samples(),
        "minute": adaptive_minute(),
    }
