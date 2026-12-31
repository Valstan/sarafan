"""Тесты адаптивного расписания публикаций (MVP-пилот)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database.connection import Base
from database.models_extended import (
    AdaptiveSchedulePlan,
    ParsingStats,
    PublishedPost,
    PublishedPostMetrics,
)
from modules import adaptive_schedule as sched
from modules.published_metrics import parse_published_url


def test_parse_published_url_keeps_owner_sign():
    assert parse_published_url("https://vk.com/wall-158787639_123") == (-158787639, 123)
    assert parse_published_url("https://vk.com/wall158787639_123") == (158787639, 123)
    assert parse_published_url("https://vk.com/club123") is None
    assert parse_published_url(None) is None


def test_engagement_score_requires_views_and_weights_reactions():
    assert sched.engagement_score(None, 10, 10, 10) is None
    assert sched.engagement_score(100, 0, 0, 0) == 100.0
    assert sched.engagement_score(100, 2, 3, 4) == 100 + 10 + 30 + 80


def test_choose_hours_falls_back_when_data_is_thin():
    out = sched.choose_hours(
        [(7, 100.0)],
        top_hours=3,
        min_samples=2,
        min_total=5,
        prior_weight=2.0,
        fallback_hours=[6, 10, 13],
        minute=40,
    )
    assert [x["hour"] for x in out] == [6, 10, 13]
    assert {x["source"] for x in out} == {"default"}


def test_choose_hours_prefers_smoothed_engagement():
    samples = [(7, 1000.0), (7, 1200.0), (10, 100.0), (10, 150.0)]
    out = sched.choose_hours(
        samples,
        top_hours=2,
        min_samples=2,
        min_total=4,
        prior_weight=2.0,
        fallback_hours=[6, 10, 13, 16, 18, 20],
        minute=40,
    )
    assert [x["hour"] for x in out] == [7, 10]
    assert [x["source"] for x in out] == ["metrics", "metrics"]


def test_adaptive_excluded_regions_only_for_enabled_pilot(monkeypatch):
    monkeypatch.setenv("ADAPTIVE_SCHEDULE_ENABLED", "1")
    monkeypatch.setenv("ADAPTIVE_SCHEDULE_REGIONS", "mi, ur")
    monkeypatch.setenv("ADAPTIVE_SCHEDULE_THEMES", "novost")
    assert sched.adaptive_excluded_regions("novost") == {"mi", "ur"}
    assert sched.adaptive_excluded_regions("kultura") == set()

    monkeypatch.setenv("ADAPTIVE_SCHEDULE_ENABLED", "0")
    assert sched.adaptive_excluded_regions("novost") == set()


@pytest.mark.asyncio
async def test_compute_plans_empty_themes_is_noop():
    """Пустой список тем — не «возьми темы пилота», а именно ничего не считать."""
    out = await sched.compute_plans(None, regions=["mi"], themes=[])
    assert out["plans_written"] == 0


@pytest.mark.asyncio
async def test_plan_summary_marks_mixed_source(monkeypatch):
    monkeypatch.setenv("ADAPTIVE_SCHEDULE_REGIONS", "mi")
    monkeypatch.setenv("ADAPTIVE_SCHEDULE_THEMES", "novost")
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda c: Base.metadata.create_all(c, tables=[AdaptiveSchedulePlan.__table__])
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        session.add_all(
            [
                AdaptiveSchedulePlan(
                    region_code="mi",
                    theme="novost",
                    hour=7,
                    minute=40,
                    score=100.0,
                    samples=2,
                    source="metrics",
                ),
                AdaptiveSchedulePlan(
                    region_code="mi",
                    theme="novost",
                    hour=10,
                    minute=40,
                    score=None,
                    samples=0,
                    source="default",
                ),
            ]
        )
        await session.commit()
        out = await sched.plan_summary(session, pilot_only=True)
        assert out and out[0]["source"] == "mixed"
        assert out[0]["samples"] == 2
    await engine.dispose()


@pytest.mark.asyncio
async def test_compute_plans_uses_msk_hour_and_dedupes_url():
    engine = create_async_engine("sqlite+aiosqlite://")
    tables = [
        PublishedPost.__table__,
        PublishedPostMetrics.__table__,
        AdaptiveSchedulePlan.__table__,
    ]
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=tables))
    maker = async_sessionmaker(engine, expire_on_commit=False)

    now = datetime.utcnow()
    # MSK = UTC+3: 04:10 UTC = 07:10 MSK, 07:10 UTC = 10:10 MSK.
    h7 = now.replace(hour=4, minute=10, second=0, microsecond=0) - timedelta(days=1)
    h10 = now.replace(hour=7, minute=10, second=0, microsecond=0) - timedelta(days=1)

    async with maker() as session:
        # Один URL — две строки журнала (два исходника), метрика одна.
        for idx, (url, at) in enumerate(
            [
                ("https://vk.com/wall-1_1", h7),
                ("https://vk.com/wall-1_1", h7),
                ("https://vk.com/wall-1_2", h7),
                ("https://vk.com/wall-1_3", h10),
                ("https://vk.com/wall-1_4", h10),
            ]
        ):
            session.add(
                PublishedPost(
                    lip=f"1_{idx}",
                    region_code="mi",
                    wave_theme="novost",
                    kind="regular",
                    published_url=url,
                    published_at=at,
                )
            )
        session.add_all(
            [
                PublishedPostMetrics(
                    published_url="https://vk.com/wall-1_1", region_code="mi", views=1200
                ),
                PublishedPostMetrics(
                    published_url="https://vk.com/wall-1_2", region_code="mi", views=1000
                ),
                PublishedPostMetrics(
                    published_url="https://vk.com/wall-1_3", region_code="mi", views=100
                ),
                PublishedPostMetrics(
                    published_url="https://vk.com/wall-1_4", region_code="mi", views=150
                ),
            ]
        )
        await session.commit()

        out = await sched.compute_plans(
            session,
            regions=["mi"],
            themes=["novost"],
            days=30,
            top_hours=2,
            min_samples=2,
            min_total=4,
            minute=40,
        )
        assert out["ok"] is True
        rows = (
            (
                await session.execute(
                    select(AdaptiveSchedulePlan).order_by(AdaptiveSchedulePlan.hour)
                )
            )
            .scalars()
            .all()
        )
        assert [(r.hour, r.source, r.samples) for r in rows] == [
            (7, "metrics", 2),
            (10, "metrics", 2),
        ]

    await engine.dispose()


@pytest.mark.asyncio
async def test_dispatch_retries_after_idempotency_key_expires(monkeypatch, caplog):
    """Застрявший ключ не должен съедать слот целиком (P306).

    Первый тик видит ключ и пропускает слот; после истечения TTL следующий
    тик в том же окне обязан поставить волну.
    """
    monkeypatch.setenv("ADAPTIVE_SCHEDULE_ENABLED", "1")
    monkeypatch.setenv("ADAPTIVE_SCHEDULE_REGIONS", "mi")
    monkeypatch.setenv("ADAPTIVE_SCHEDULE_THEMES", "novost")
    caplog.set_level("WARNING", logger="modules.adaptive_schedule")

    class _FrozenDateTime(datetime):
        @classmethod
        def utcnow(cls):
            return datetime(2026, 12, 28, 8, 40, 0)  # 11:40 MSK

    monkeypatch.setattr(sched, "datetime", _FrozenDateTime)

    engine = create_async_engine("sqlite+aiosqlite://")
    tables = [AdaptiveSchedulePlan.__table__, ParsingStats.__table__]
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=tables))
    maker = async_sessionmaker(engine, expire_on_commit=False)

    calls = []

    class _FakeTask:
        @staticmethod
        def apply_async(*args, **kwargs):
            calls.append((args, kwargs))

    import tasks.parsing_scheduler_tasks as pst

    monkeypatch.setattr(pst, "parse_and_publish_theme", _FakeTask)
    monkeypatch.setattr("config.runtime.get_wave_queue", lambda: "wave")

    class _FakeRedis:
        def __init__(self, exists: bool):
            self.exists = exists

        async def set(self, key, value, nx=False, ex=None):
            if self.exists:
                return False
            self.exists = True
            return True

        async def aclose(self):
            return None

    state = {"exists": True}
    monkeypatch.setattr(sched, "_async_redis_client", lambda: _FakeRedis(state["exists"]))

    async with maker() as session:
        session.add(
            AdaptiveSchedulePlan(
                region_code="mi",
                theme="novost",
                hour=11,
                minute=40,
                score=100.0,
                samples=2,
                source="metrics",
            )
        )
        await session.commit()

        first = await sched.dispatch_due_waves(session)
        state["exists"] = False  # TTL истёк
        second = await sched.dispatch_due_waves(session)

    assert first["dispatched"] == []
    assert first["skipped"] == [
        {"region_code": "mi", "theme": "novost", "reason": "already_dispatched"}
    ]
    assert second["dispatched"] == [
        {"region_code": "mi", "theme": "novost", "hour": 11, "minute": 40}
    ]
    assert len(calls) == 1
    assert "without a ParsingStats row for hour" in caplog.text
    await engine.dispose()


@pytest.mark.asyncio
async def test_dispatch_releases_key_when_enqueue_fails(monkeypatch):
    """Ошибка постановки не оставляет бронь без волны (P306)."""
    monkeypatch.setenv("ADAPTIVE_SCHEDULE_ENABLED", "1")
    monkeypatch.setenv("ADAPTIVE_SCHEDULE_REGIONS", "mi")
    monkeypatch.setenv("ADAPTIVE_SCHEDULE_THEMES", "novost")

    class _FrozenDateTime(datetime):
        @classmethod
        def utcnow(cls):
            return datetime(2026, 12, 28, 8, 40, 0)  # 11:40 MSK

    monkeypatch.setattr(sched, "datetime", _FrozenDateTime)

    engine = create_async_engine("sqlite+aiosqlite://")
    tables = [AdaptiveSchedulePlan.__table__, ParsingStats.__table__]
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=tables))
    maker = async_sessionmaker(engine, expire_on_commit=False)

    calls = []

    class _FlakyTask:
        @staticmethod
        def apply_async(*args, **kwargs):
            calls.append((args, kwargs))
            if len(calls) == 1:
                raise RuntimeError("broker unavailable")

    import tasks.parsing_scheduler_tasks as pst

    monkeypatch.setattr(pst, "parse_and_publish_theme", _FlakyTask)
    monkeypatch.setattr("config.runtime.get_wave_queue", lambda: "wave")

    class _FakeRedis:
        def __init__(self):
            self.store = {}

        async def set(self, key, value, nx=False, ex=None):
            if nx and key in self.store:
                return False
            self.store[key] = value
            return True

        async def delete(self, *keys):
            removed = 0
            for key in keys:
                if key in self.store:
                    del self.store[key]
                    removed += 1
            return removed

        async def aclose(self):
            return None

    redis = _FakeRedis()
    monkeypatch.setattr(sched, "_async_redis_client", lambda: redis)

    async with maker() as session:
        session.add(
            AdaptiveSchedulePlan(
                region_code="mi",
                theme="novost",
                hour=11,
                minute=40,
                score=100.0,
                samples=2,
                source="metrics",
            )
        )
        await session.commit()

        first = await sched.dispatch_due_waves(session)
        assert first["ok"] is False
        assert "broker unavailable" in first["error"]
        assert first["dispatched"] == []
        assert redis.store == {}

        second = await sched.dispatch_due_waves(session)

    assert second["ok"] is True
    assert second["dispatched"] == [
        {"region_code": "mi", "theme": "novost", "hour": 11, "minute": 40}
    ]
    assert len(calls) == 2
    await engine.dispose()
