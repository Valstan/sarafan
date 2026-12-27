"""Тесты сбора метрик наших публикаций."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database.connection import Base
from database.models_extended import PublishedPost, PublishedPostMetrics
from modules import published_metrics as pm


@pytest.mark.asyncio
async def test_refresh_published_metrics_upserts_by_url(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://")
    tables = [PublishedPost.__table__, PublishedPostMetrics.__table__]
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=tables))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.utcnow() - timedelta(days=1)

    async with maker() as session:
        session.add_all(
            [
                PublishedPost(
                    lip="1_1",
                    region_code="mi",
                    wave_theme="novost",
                    kind="regular",
                    published_url="https://vk.com/wall-1_1",
                    published_at=now,
                ),
                PublishedPost(
                    lip="1_2",
                    region_code="mi",
                    wave_theme="novost",
                    kind="regular",
                    published_url="https://vk.com/wall-1_1",
                    published_at=now,
                ),
                PublishedPost(
                    lip="1_3",
                    region_code="mi",
                    wave_theme="novost",
                    kind="regular",
                    published_url="https://vk.com/club123",
                    published_at=now,
                ),
            ]
        )
        await session.commit()

        async def fake_token():
            return "tok"

        def fake_fetch(api, refs, *, token, workers=1, **kwargs):
            return {ref: {"views": 500, "likes": 7, "comments": 3, "reposts": 2} for ref in refs}

        class FakeVkApi:
            def __init__(self, token):
                self.token = token

            def get_api(self):
                return object()

        monkeypatch.setattr("modules.vk_token_router.get_healthy_read_token", fake_token)
        monkeypatch.setattr("modules.vk_monitor.post_metrics.fetch_metrics_for_token", fake_fetch)
        monkeypatch.setattr("vk_api.VkApi", FakeVkApi)

        out = await pm.refresh_published_metrics(session, days=14)
        assert out["ok"] is True
        assert out["checked"] == 1
        assert out["inserted"] == 1
        assert out["unparsable_urls"] == 1

        row = (
            await session.execute(
                select(PublishedPostMetrics).where(
                    PublishedPostMetrics.published_url == "https://vk.com/wall-1_1"
                )
            )
        ).scalar_one()
        assert (row.views, row.likes, row.comments, row.reposts) == (500, 7, 3, 2)

        def fake_fetch_updated(api, refs, *, token, workers=1, **kwargs):
            return {ref: {"views": 600, "likes": 8, "comments": 4, "reposts": 3} for ref in refs}

        monkeypatch.setattr(
            "modules.vk_monitor.post_metrics.fetch_metrics_for_token",
            fake_fetch_updated,
        )
        out2 = await pm.refresh_published_metrics(session, days=14)
        assert out2["ok"] is True
        assert out2["updated"] == 1
        assert out2["inserted"] == 0
        await session.refresh(row)
        assert row.views == 600

    await engine.dispose()
