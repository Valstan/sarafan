"""Контракт API разбора предложек и регистрация фоновых задач.

Проверяем границу между страницей и модулями: какие ответы видит оператор,
какие правки он может оставить и что вообще зарегистрировано в beat.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from web.api import ad_network as api


@pytest.fixture()
def client(db_session):
    app = FastAPI()
    app.include_router(api.router, prefix="/api/ad-network")

    async def _fake_session():
        yield db_session

    app.dependency_overrides[api.get_db_session] = _fake_session
    return TestClient(app)


def test_router_and_page_are_registered():
    """Роутер подключён к приложению, страница разбора — доступна."""
    import main

    paths = {route.path for route in main.app.routes}
    assert "/api/ad-network/feed" in paths
    assert "/ad-network" in paths


def test_api_prefix_is_not_public():
    """Лента разбора — операторская зона: под сессионной cookie, не публичная."""
    from middleware.auth_gate import PUBLIC_EXACT, PUBLIC_PREFIXES

    assert "/api/ad-network" not in PUBLIC_PREFIXES
    assert "/api/ad-network" not in PUBLIC_EXACT


@pytest.mark.asyncio
async def test_feed_returns_items(client, db_session, request_row):
    from modules.ad_network import triage as triage_mod

    request = request_row(ad_network_state=triage_mod.STATE_HOLD)
    db_session.add(request)
    await db_session.commit()

    response = client.get("/api/ad-network/feed")
    assert response.status_code == 200
    data = response.json()
    assert data["count"] == 1
    assert data["items"][0]["id"] == request.id


def test_feed_rejects_unknown_state(client):
    """Фильтр по состоянию — из словаря разбора, а не «что угодно»."""
    response = client.get("/api/ad-network/feed?state=whatever")
    assert response.status_code == 200
    assert response.json()["count"] == 0


@pytest.mark.asyncio
async def test_operator_verdict_is_recorded(client, db_session, request_row):
    request = request_row()
    db_session.add(request)
    await db_session.commit()

    response = client.post(
        f"/api/ad-network/requests/{request.id}/verdict",
        json={"outcome": "trash", "reason": "объявление о мебели"},
    )
    assert response.status_code == 200
    assert response.json()["outcome"] == "trash"

    from sqlalchemy import select

    from database.models import AdNetworkVerdict

    verdict = (
        (
            await db_session.execute(
                select(AdNetworkVerdict).where(AdNetworkVerdict.ad_request_id == request.id)
            )
        )
        .scalars()
        .one()
    )
    assert verdict.source == "operator"
    assert verdict.outcome == "trash"


@pytest.mark.asyncio
async def test_operator_verdict_rejects_bad_outcome(client, db_session, request_row):
    request = request_row()
    db_session.add(request)
    await db_session.commit()

    response = client.post(
        f"/api/ad-network/requests/{request.id}/verdict", json={"outcome": "как-нибудь"}
    )
    assert response.status_code == 400


@pytest.mark.asyncio
async def test_request_card_shows_dialog(client, db_session, request_row):
    from modules.ad_network import dialog as dialog_mod

    request = request_row()
    db_session.add(request)
    await db_session.commit()
    await dialog_mod.log_message(db_session, request.id, "out", "Условия: 350 рублей.")
    await dialog_mod.log_message(db_session, request.id, "in", "Готов оплатить")
    await db_session.commit()

    data = client.get(f"/api/ad-network/requests/{request.id}").json()
    assert len(data["dialog"]) == 2
    assert data["dialog"][0]["direction"] == "out"
    assert data["dialog"][1]["direction"] == "in"


def test_stats_and_rules_endpoints(client):
    assert client.get("/api/ad-network/stats").status_code == 200
    rules = client.get("/api/ad-network/rules")
    assert rules.status_code == 200
    data = rules.json()
    assert "base_chars" in data
    assert "learned_state" in data


def test_tasks_are_registered():
    """Разбор идёт по расписанию: без участия владельца очередь не растёт."""
    from tasks.celery_app import (  # noqa: F401
        ad_network_dialog_step,
        app,
        distill_ad_network_rules,
        triage_ad_network,
    )

    assert "tasks.celery_app.triage_ad_network" in app.tasks
    assert "tasks.celery_app.ad_network_dialog_step" in app.tasks
    assert "tasks.celery_app.distill_ad_network_rules" in app.tasks

    beat = app.conf.beat_schedule
    assert beat["triage-ad-network"]["task"] == "tasks.celery_app.triage_ad_network"
    assert beat["ad-network-dialog-step"]["task"] == "tasks.celery_app.ad_network_dialog_step"
    assert beat["ad-network-distill-weekly"]["task"] == "tasks.celery_app.distill_ad_network_rules"


def test_batch_size_is_configurable(monkeypatch):
    """Размер порции разбора — без правки кода (env)."""
    from modules.ad_network import triage as triage_mod

    monkeypatch.setenv("AD_NETWORK_TRIAGE_BATCH", "5")
    assert triage_mod.batch_size() == 5
    monkeypatch.setenv("AD_NETWORK_TRIAGE_BATCH", "не число")
    assert triage_mod.batch_size() == triage_mod.DEFAULT_BATCH
    monkeypatch.delenv("AD_NETWORK_TRIAGE_BATCH")
    assert triage_mod.batch_size() == triage_mod.DEFAULT_BATCH
