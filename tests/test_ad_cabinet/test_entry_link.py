"""Одноразовая ссылка входа в кабинет рекламодателя (P291).

**Какой отказ это ловит.** После переезда ЕСА на бокс портала (27.11) аккаунты
посетителей живут в её БД, а наша копия ``radar_users`` заморожена: у 82 из 84
карточек ``radar_users``-связки нет. Приложение узнаёт человека только по
строке в своей таблице, поэтому клиент из рекламной рассылки, нажавший
«🏠 Кабинет», уходил на вход ЕСА — а там его не было, и кабинет не открывался
никому из рассылки.

**Что проверяем.** Подпись (чужой токен не принимается), одноразовость (вторая
попытка — отказ), привязку к карточке (локальная строка заводится один раз и
карточка ссылается на неё), и честный отказ вместо «вроде открылось».
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from starlette.requests import Request

from database.models import AdClient
from database.models_extended import RadarUser
from modules.ad_cabinet import entry_link
from web.api import advertiser_cabinet

SECRET = "test-secret-entry-link"


class _FakeRedis:
    """Мини-хранилище с теми же двумя командами, что у Redis."""

    def __init__(self):
        self.data: dict[str, str] = {}

    def setex(self, key, ttl, value):  # noqa: ARG002 — ttl тут не важен
        self.data[key] = str(value)

    def getdel(self, key):
        return self.data.pop(key, None)


@pytest.fixture()
def redis_store(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(entry_link, "_redis", lambda: fake)
    return fake


@pytest.fixture()
def secret(monkeypatch):
    monkeypatch.setenv("SETKA_WEB_SECRET", SECRET)


def _request(token: str) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": entry_link.ENTRY_PATH,
        "query_string": f"token={token}".encode(),
        "headers": [],
        "client": ("127.0.0.1", 1234),
        "server": ("testserver", 80),
        "scheme": "http",
    }
    return Request(scope)


# ───────────────────────────── подпись и одноразовость


def test_token_roundtrip(redis_store, secret):
    """Выданный токен проверяется и отдаёт карточку, для которой выдан."""
    token = entry_link.issue(13, ttl_seconds=60)
    assert token
    payload = entry_link.verify(token)
    assert payload is not None
    assert payload["cid"] == 13
    assert entry_link.consume(payload) == 13


def test_second_use_is_refused(redis_store, secret):
    """Одноразовость: ссылка сгорает при первом открытии."""
    token = entry_link.issue(13, ttl_seconds=60)
    payload = entry_link.verify(token)
    assert entry_link.consume(payload) == 13
    assert entry_link.consume(payload) is None


def test_foreign_signature_is_refused(redis_store, secret):
    """Подпись чужим секретом — не наш токен."""
    from modules.radar import auth as radar_auth

    other = radar_auth.issue_session_token(1, "operator", radar_auth.password_fragment("x"))
    assert entry_link.verify(other) is None


def test_session_token_is_not_an_entry_token(redis_store, secret, monkeypatch):
    """Сессионный токен нельзя выдать за ссылку входа (тип в payload)."""
    from modules.radar import auth as radar_auth

    monkeypatch.setattr(
        entry_link,
        "configured_secret",
        lambda: radar_auth.configured_secret(),
    )
    token = radar_auth.issue_session_token(1, "operator", radar_auth.password_fragment("x"))
    assert entry_link.verify(token) is None


def test_expired_token_is_refused(redis_store, secret, monkeypatch):
    """Просроченная ссылка не входит."""
    import time as time_mod

    token = entry_link.issue(13, ttl_seconds=1)
    real_time = time_mod.time
    monkeypatch.setattr(time_mod, "time", lambda: real_time() + 10_000)
    assert entry_link.verify(token) is None


def test_without_secret_no_token(monkeypatch):
    """Нет секрета подписи — ссылку выдать нельзя (иначе она не проверится)."""
    monkeypatch.delenv("SETKA_WEB_SECRET", raising=False)
    monkeypatch.setattr(entry_link, "_redis", lambda: _FakeRedis())
    assert entry_link.issue(13, ttl_seconds=60) is None
    # …и вызывающий получает обычную ссылку на кабинет, а не битую.
    assert entry_link.link(13, ttl_seconds=60).endswith("/cabinet")


def test_redis_down_falls_back_to_plain_cabinet_url(monkeypatch, secret):
    """Redis лежит — ссылка не выдаётся, но и кабинет не ломается."""
    monkeypatch.setattr(entry_link, "_redis", lambda: None)
    assert entry_link.issue(13, ttl_seconds=60) is None
    assert entry_link.link(13, ttl_seconds=60) == f"{entry_link.CABINET_BASE}/cabinet"


def test_link_carries_token(redis_store, secret):
    """Ссылка — это наш путь входа с токеном в query."""
    link = entry_link.link(13, ttl_seconds=60)
    assert link.startswith(entry_link.CABINET_BASE + entry_link.ENTRY_PATH + "?token=")


# ───────────────────────────── эндпоинт входа


@pytest.mark.asyncio
async def test_entry_creates_user_links_card_and_sets_cookie(db_session, redis_store, secret):
    """Клиент без строки в radar_users входит по ссылке: строка заводится, карточка привязана."""
    card = AdClient(author_vk_id=555001, name="Клиент Тестов", stage="detected")
    db_session.add(card)
    await db_session.commit()
    await db_session.refresh(card)

    token = entry_link.issue(card.id, ttl_seconds=60)
    response = await advertiser_cabinet.entry(_request(token), db_session)

    assert response.status_code == 302
    assert response.headers["location"].endswith("/cabinet")
    assert "setka_session=" in response.headers.get("set-cookie", "")

    await db_session.refresh(card)
    assert card.radar_user_id is not None
    user = await db_session.get(RadarUser, card.radar_user_id)
    assert user is not None
    assert user.role == "advertiser"
    assert user.vk_user_id == 555001


@pytest.mark.asyncio
async def test_entry_does_not_duplicate_user(db_session, redis_store, secret):
    """Второй вход по новой ссылке не заводит вторую строку: карточка уже привязана."""
    card = AdClient(author_vk_id=555002, name="Клиент Второй", stage="detected")
    db_session.add(card)
    await db_session.commit()
    await db_session.refresh(card)

    for _ in range(2):
        token = entry_link.issue(card.id, ttl_seconds=60)
        response = await advertiser_cabinet.entry(_request(token), db_session)
        assert response.status_code == 302

    await db_session.refresh(card)
    users = (
        (await db_session.execute(select(RadarUser).where(RadarUser.vk_user_id == 555002)))
        .scalars()
        .all()
    )
    assert len(users) == 1


@pytest.mark.asyncio
async def test_two_cards_of_one_vk_get_separate_users(db_session, redis_store, secret):
    """Одна карточка ↔ один юзер: вторая карточка того же VK-id не вешается на первого юзера.

    Иначе выборка карточек по `radar_user_id` вернула бы две строки и кабинет
    клиента упал бы в 500 — то есть в зоне денег.
    """
    card_a = AdClient(author_vk_id=555004, name="Первый", stage="detected")
    card_b = AdClient(author_vk_id=555004, name="Второй", stage="detected")
    db_session.add_all([card_a, card_b])
    await db_session.commit()
    await db_session.refresh(card_a)
    await db_session.refresh(card_b)

    for card in (card_a, card_b):
        token = entry_link.issue(card.id, ttl_seconds=60)
        response = await advertiser_cabinet.entry(_request(token), db_session)
        assert response.status_code == 302

    await db_session.refresh(card_a)
    await db_session.refresh(card_b)
    assert card_a.radar_user_id is not None
    assert card_b.radar_user_id is not None
    assert card_a.radar_user_id != card_b.radar_user_id


@pytest.mark.asyncio
async def test_entry_redirects_to_ascii_canonical(db_session, redis_store, secret):
    """Редирект — в ASCII-виде канона (punycode), а не percent-encoded IDN.

    Живая приёмка 04.12: Location с процентным кодированием кириллицы браузер
    проходит, а обычный HTTP-клиент (urllib, превью-боты) — нет: он не умеет
    отправлять такой Host. Канонический адрес — один источник
    (`modules.radar_id.vk_upstream::ad_cabinet_canonical_url`).
    """
    card = AdClient(author_vk_id=555005, name="Пятый", stage="detected")
    db_session.add(card)
    await db_session.commit()
    await db_session.refresh(card)

    token = entry_link.issue(card.id, ttl_seconds=60)
    response = await advertiser_cabinet.entry(_request(token), db_session)
    assert response.status_code == 302
    location = response.headers["location"]
    assert location.isascii(), location
    assert location.endswith("/cabinet")


@pytest.mark.asyncio
async def test_entry_refuses_used_link(db_session, redis_store, secret):
    """Ссылка одноразовая: второе открытие — отказ, а не второй вход."""
    card = AdClient(author_vk_id=555003, name="Клиент Третий", stage="detected")
    db_session.add(card)
    await db_session.commit()
    await db_session.refresh(card)

    token = entry_link.issue(card.id, ttl_seconds=60)
    first = await advertiser_cabinet.entry(_request(token), db_session)
    assert first.status_code == 302

    second = await advertiser_cabinet.entry(_request(token), db_session)
    assert second.status_code == 410
    assert "уже использована" in second.body.decode("utf-8")


@pytest.mark.asyncio
async def test_entry_refuses_bad_token(db_session, redis_store, secret):
    """Чужой/испорченный токен — отказ, а не пустой кабинет."""
    response = await advertiser_cabinet.entry(_request("мусор.мусор"), db_session)
    assert response.status_code == 410
    assert "недействительна" in response.body.decode("utf-8")


@pytest.mark.asyncio
async def test_entry_refuses_unknown_card(db_session, redis_store, secret):
    """Ссылка на несуществующую карточку — отказ, а не сессия в никуда."""
    token = entry_link.issue(999999, ttl_seconds=60)
    response = await advertiser_cabinet.entry(_request(token), db_session)
    assert response.status_code == 404


# ───────────────────────────── граница гейта


def test_entry_path_is_public_exact_only():
    """Путь входа публичный ТОЧНО: под префиксом не должно открыться ничего другого."""
    from middleware.auth_gate import PUBLIC_EXACT, PUBLIC_PREFIXES

    assert "/api/advertiser/entry" in PUBLIC_EXACT
    assert "/api/advertiser" not in PUBLIC_PREFIXES


def test_entry_path_is_covered_by_box_whitelist():
    """Путь входа закрыт белым списком бокса портала — иначе клиент получит 404."""
    from pathlib import Path

    reference = Path(__file__).resolve().parents[2] / "config" / "nginx_sarafan_public_paths.conf"
    text = reference.read_text(encoding="utf-8")
    assert "location /api/advertiser {" in text
