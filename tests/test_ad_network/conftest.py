"""Фикстуры разбора предложек сети: in-memory async БД с настоящими таблицами.

Паттерн tests/test_ad_cabinet/conftest.py: настоящие запросы вместо
mock-сессий — изоляционные тесты обязаны уметь краснеть на настоящем SQL.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import database.models  # noqa: F401 — конфигурация мапперов
from database.connection import Base
from database.models import (
    AdClient,
    AdInteraction,
    AdNetworkDialogMessage,
    AdNetworkRule,
    AdNetworkVerdict,
    AdOutreachBlacklist,
    AdRequest,
    Region,
)
from database.models_extended import RadarUser


@pytest_asyncio.fixture()
async def db_session():
    engine = create_async_engine("sqlite+aiosqlite://")
    tables = [
        Region.__table__,
        # AdClient ссылается на radar_users — без таблицы create_all падает.
        RadarUser.__table__,
        AdClient.__table__,
        AdRequest.__table__,
        AdNetworkVerdict.__table__,
        AdNetworkDialogMessage.__table__,
        AdNetworkRule.__table__,
        AdOutreachBlacklist.__table__,
        AdInteraction.__table__,
    ]
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=tables))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        yield session
    await engine.dispose()


@pytest.fixture()
def request_row():
    """Заготовка заявки из предложки.

    id проставляется явно: у ``ad_requests`` PK — BIGINT без sqlite-варианта,
    поэтому SQLite не умеет автоинкремент (тесты на реальной схеме).
    """
    counter = {"n": 0}

    def _make(**kwargs):
        counter["n"] += 1
        data = {
            "id": counter["n"],
            "origin": "suggested",
            "community_vk_id": -100,
            "community_name": "Малмыж",
            "vk_post_id": 555,
            "author_vk_id": 12345,
            "signer_id": 12345,
            "peer_id": 12345,
            "author_name": "Иван Иванов",
            "text_snapshot": "Куплю диван, отдам заберу сам",
            "score": 0,
            "status": "new",
        }
        data.update(kwargs)
        return AdRequest(**data)

    return _make
