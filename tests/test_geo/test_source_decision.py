"""Разбор источников публикации: чужой район — не публикуем (P292).

**Заказ владельца 06.12:** в ленте и в вечернем сборнике «Короткой строкой»
должны быть только свои источники. Жалоба была про Малмыж: в сборник попал
пост группы «ОБЪЯВЛЕНИЯ НОЛИНСК КИР ОБЛ» (в базе она значилась как «ОБЪЯВЛЕНИЯ
г МАЛМЫЖ» — то есть чужак, выглядящий своим), и пост чужого автора, принесённый
репостом нашего донора.

Здесь проверяется ядро решения — ``modules.region_locality.decide_sources``:

* **чужой источник вне нашего пула** — публиковать нельзя;
* **свой донор с чужим адресом в VK** — можно, но с пометкой «не из нашего
  района» (решение человека о пуле важнее ошибки в данных VK);
* **«не знаю»** — можно, без пометки: район неизвестен ≠ «чужая»;
* **вердикт строится по официальному имени VK**, а не по имени в базе: имя в
  базе стареет, и по старому имени чужак выглядит своим.

БД — в памяти (SQLite), VK подменён фальшивым ``api_call``.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database.models import Base, Community, Region
from database.models_extended import RegionConfig
from modules.region_locality import (
    VERDICT_FOREIGN,
    VERDICT_UNKNOWN,
    SourceDecision,
    decide_sources,
    filter_posts_by_decisions,
    foreign_owner_keys,
    reset_cache,
)

#: id районов в тестовой базе.
MI_ID = 1
NOL_ID = 2
OBL_ID = 3

#: id сообществ.
MI_DONOR_ID = 1  # «ОБЪЯВЛЕНИЯ г МАЛМЫЖ» — в базе своё имя, в VK чужое
MI_SDK_ID = 2  # свой донор, но город в VK чужой
NOL_DONOR_ID = 3  # донор чужого района
COLOMNA_ID = 4  # «СВОи СТИХИ» — вне всякого пула
UNKNOWN_ID = 5  # город неизвестен

CITIES = [
    {"id": 10685, "title": "Малмыж", "area": "Малмыжский район", "region": "Кировская область"},
    {"id": 10686, "title": "Нолинск", "area": "Нолинский район", "region": "Кировская область"},
    {"id": 99999, "title": "Коломна", "area": "Коломенский район", "region": "Московская область"},
]

GROUPS = [
    # Главные группы районов — по ним определяется «наш район».
    {"id": 1001, "name": "МАЛМЫЖ - ИНФО", "city": {"id": 10685, "title": "Малмыж"}},
    {"id": 1002, "name": "НОЛИНСК - ИНФО", "city": {"id": 10686, "title": "Нолинск"}},
    # Донор Малмыжа: в базе «ОБЪЯВЛЕНИЯ г МАЛМЫЖ», в VK — «ОБЪЯВЛЕНИЯ НОЛИНСК
    # КИР ОБЛ», и стоит он в пуле mi.
    {
        "id": 24611937,
        "name": "ОБЪЯВЛЕНИЯ НОЛИНСК КИР ОБЛ",
        "city": {"id": 10686, "title": "Нолинск"},
        "description": "Объявления для жителей НОЛИНСКОГО р-она",
    },
    # Свой донор Малмыжа, но город в VK чужой (как «Мелетский СДК» с Казанью).
    {
        "id": 555001,
        "name": "Мелетский сельский дом культуры",
        "city": {"id": 99999, "title": "Коломна"},
    },
    # Донор Нолинска.
    {
        "id": 69476722,
        "name": "ОБЪЯВЛЕНИЯ  НОЛИНСК",
        "city": {"id": 10686, "title": "Нолинск"},
    },
    # Автор, которого в сети нет: принёс репостом нашего донора.
    {
        "id": 222637213,
        "name": "СВОи СТИХИ",
        "city": {"id": 99999, "title": "Коломна"},
    },
    # Город неизвестен.
    {"id": 999001, "name": "Заборная артель", "city": {}},
]


def _fake_api():
    """Подмена VK: ``groups.getById`` и ``database.getCities``."""

    def api_call(method, params):
        if method == "groups.getById":
            wanted = [int(x) for x in str(params.get("group_ids") or "").split(",") if x.strip()]
            return [g for g in GROUPS if g["id"] in wanted]
        if method == "database.getCities":
            title = str(params.get("q") or "")
            return [c for c in CITIES if c["title"] == title]
        raise AssertionError("неожиданный вызов VK: %s" % method)

    return api_call


@pytest.fixture(autouse=True)
def _clean_place_cache():
    """Кэш мест живёт в процессе — тесты не должны видеть чужие ответы VK."""
    reset_cache()
    yield
    reset_cache()


@pytest_asyncio.fixture()
async def db_session():
    engine = create_async_engine("sqlite+aiosqlite://")
    tables = [
        Region.__table__,
        Community.__table__,
        RegionConfig.__table__,
    ]
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=tables))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        yield session
    await engine.dispose()


@pytest_asyncio.fixture()
async def seeded(db_session):
    """База с районами и пулом доноров — как в боевой, но маленькая."""
    session = db_session
    session.add_all(
        [
            Region(
                id=MI_ID,
                code="mi",
                name="МАЛМЫЖ - ИНФО",
                kind="raion",
                vk_group_id=1001,
                parent_region_id=OBL_ID,
            ),
            Region(
                id=NOL_ID,
                code="nolinsk",
                name="НОЛИНСК - ИНФО",
                kind="raion",
                vk_group_id=1002,
                parent_region_id=OBL_ID,
            ),
            Region(
                id=OBL_ID,
                code="kirov_obl",
                name="КИРОВСКАЯ ОБЛАСТЬ - ИНФО",
                kind="oblast",
            ),
            RegionConfig(id=1, region_code="mi", localities=["Цепочкино"]),
            # Пулы доноров.
            Community(
                id=MI_DONOR_ID,
                region_id=MI_ID,
                vk_id=-24611937,
                name="ОБЪЯВЛЕНИЯ г МАЛМЫЖ",
                category="reklama",
                is_active=True,
            ),
            Community(
                id=MI_SDK_ID,
                region_id=MI_ID,
                vk_id=-555001,
                name="Мелетский сельский дом культуры",
                category="admin",
                is_active=True,
            ),
            Community(
                id=NOL_DONOR_ID,
                region_id=NOL_ID,
                vk_id=-69476722,
                name="ОБЪЯВЛЕНИЯ  НОЛИНСК",
                category="reklama",
                is_active=True,
            ),
        ]
    )
    await session.commit()
    return session


async def _decide(session, owner_ids):
    return await decide_sources(session, _fake_api(), "mi", owner_ids)


async def test_foreign_source_outside_pool_is_not_publishable(seeded):
    """Автор, которого в сети нет, публиковаться не может."""
    decisions = await _decide(seeded, [222637213])

    decision = decisions["222637213"]
    assert decision.verdict == VERDICT_FOREIGN
    assert decision.publishable is False
    assert decision.from_pool is False
    assert "не из нашего района" not in decision.note
    assert foreign_owner_keys(decisions) == {"222637213"}


async def test_own_donor_with_foreign_city_stays_publishable_with_note(seeded):
    """Свой донор с чужим адресом в VK — можно, но с пометкой (решение человека)."""
    decisions = await _decide(seeded, [555001])

    decision = decisions["555001"]
    assert decision.verdict == VERDICT_FOREIGN
    assert decision.publishable is True
    assert decision.from_pool is True
    assert "не из нашего района" in decision.note
    # Свой донор в выбрасываемые не попадает.
    assert foreign_owner_keys(decisions) == set()


async def test_donor_of_another_region_is_foreign_for_us(seeded):
    """Донор соседнего района — не наш: в нашей ленте ему не место."""
    decisions = await _decide(seeded, [69476722])

    decision = decisions["69476722"]
    assert decision.verdict == VERDICT_FOREIGN
    assert decision.publishable is False
    assert decision.from_pool is False
    assert decision.in_pool_region == "nolinsk"


async def test_unknown_source_stays_publishable_without_note(seeded):
    """«Не знаю» — не «чужая»: район неизвестен, публикуем и без пометки."""
    decisions = await _decide(seeded, [999001])

    decision = decisions["999001"]
    assert decision.verdict == VERDICT_UNKNOWN
    assert decision.publishable is True
    assert decision.note == ""
    assert foreign_owner_keys(decisions) == set()


async def test_verdict_is_built_on_official_vk_name(seeded):
    """Вердикт — по официальному имени VK: имя в базе стареет.

    Пока донор-чежак стоит в пуле района, он «свой» (якорь — наш активный
    пул) и получает пометку; выключит его человек — и тогда он выбрасывается.
    """
    decisions = await _decide(seeded, [24611937])

    decision = decisions["24611937"]
    assert decision.official_name == "ОБЪЯВЛЕНИЯ НОЛИНСК КИР ОБЛ"
    assert decision.verdict == VERDICT_FOREIGN
    assert decision.from_pool is True
    assert decision.publishable is True
    assert "не из нашего района" in decision.note


async def test_disabled_donor_is_dropped_from_publication(seeded):
    """Донор, выключенный из пула (решение человека), публиковаться не может."""
    community = await seeded.get(Community, MI_DONOR_ID)
    community.is_active = False
    await seeded.commit()

    decisions = await _decide(seeded, [24611937])

    decision = decisions["24611937"]
    assert decision.from_pool is False
    assert decision.publishable is False
    assert decision.note == ""
    assert foreign_owner_keys(decisions) == {"24611937"}


async def test_no_api_call_no_decisions(seeded):
    """Без VK разбора нет — решение не принимается (fail-open)."""
    assert await decide_sources(seeded, None, "mi", [24611937]) == {}


# ───────── отсев постов волны ─────────


def _post(owner_id: int, post_id: int) -> dict:
    return {"owner_id": owner_id, "id": post_id, "text": "Новость"}


def test_filter_drops_posts_of_foreign_owner():
    """Пост чужого источника из волны уходит, свои остаются."""
    decisions = {
        "222637213": SourceDecision(
            owner_key="222637213",
            verdict=VERDICT_FOREIGN,
            publishable=False,
        ),
        "555001": SourceDecision(
            owner_key="555001",
            verdict=VERDICT_FOREIGN,
            publishable=True,
        ),
    }
    posts = [
        _post(-222637213, 1),  # id сообщества в VK — отрицательный
        _post(-555001, 2),
        _post(-1001, 3),
    ]

    kept = filter_posts_by_decisions(posts, decisions)

    assert [p["id"] for p in kept] == [2, 3]


def test_filter_keeps_post_without_owner():
    """Пост без владельца остаётся: выбрасывать неизвестное нельзя."""
    decisions = {
        "222637213": SourceDecision(
            owner_key="222637213",
            verdict=VERDICT_FOREIGN,
            publishable=False,
        )
    }
    posts = [{"id": 9, "text": "Новость без владельца"}]

    assert filter_posts_by_decisions(posts, decisions) == posts


def test_filter_with_no_decisions_keeps_everything():
    """Разбор не состоялся — волна идёт как была."""
    posts = [_post(-222637213, 1)]

    assert filter_posts_by_decisions(posts, {}) == posts
