"""Тесты рантайма ZernoR и единого ключа рейтинга в конвейере."""

from __future__ import annotations

import pytest

from modules.classifier.zerne import rating_runtime
from modules.classifier.zerne.rating import RatingNet
from modules.publisher.bulletin_builder import BulletinBuilder
from modules.publisher.headliner import pick_headliner


class _FakeSession:
    pass


def _post(pid: int, **extra):
    post = {
        "owner_id": -100,
        "id": pid,
        "text": "Текст поста " + ("о" * 100),
        "date": 1700000000,
        "views": {"count": 100},
        "likes": {"count": 5},
        "comments": {"count": 0},
        "reposts": {"count": 0},
    }
    post.update(extra)
    return post


@pytest.mark.asyncio
async def test_gate_off_does_not_touch_posts(monkeypatch):
    monkeypatch.delenv("ZERNE_RATING_ENABLED", raising=False)
    posts = [_post(1)]
    assert await rating_runtime.attach_rating_scores(_FakeSession(), posts, region_code="mi") == 0
    assert "_zerno_rating" not in posts[0]


@pytest.mark.asyncio
async def test_attach_uses_model_and_context(monkeypatch):
    monkeypatch.setenv("ZERNE_RATING_ENABLED", "1")
    monkeypatch.setattr(
        rating_runtime, "load_cached", lambda: RatingNet(weights=[1.0] + [0.0] * 15)
    )

    async def fake_communities(_session, _owners):
        return {100: 500}

    async def fake_region(_session, _region_code):
        return 3000

    monkeypatch.setattr(rating_runtime, "_community_members", fake_communities)
    monkeypatch.setattr(rating_runtime, "_region_members", fake_region)
    posts = [_post(1), _post(2, views=None)]
    scored = await rating_runtime.attach_rating_scores(_FakeSession(), posts, region_code="mi")
    assert scored == 1
    assert posts[0]["_zerno_rating"] is not None
    assert posts[1]["_zerno_rating"] is None


def test_builder_prefers_attached_zerno_rating():
    low = _post(1, _zerno_rating=0.1)
    high = _post(2, _zerno_rating=0.9)
    out = BulletinBuilder(header="")._sort_by_popularity([low, high])
    assert [p["id"] for p in out] == [2, 1]


def test_headliner_prefers_attached_zerno_rating():
    posts = [
        _post(1, _zerno_rating=0.1),
        _post(2, _zerno_rating=0.9),
        _post(3, _zerno_rating=0.5),
    ]
    assert pick_headliner(posts)["id"] == 2


def test_owner_id_parsing():
    assert rating_runtime.owner_id_from_lip("123_45") == 123
    assert rating_runtime.owner_id_from_post({"owner_id": -77, "id": 1}) == 77
    assert rating_runtime.owner_id_from_post({"lip": "55_9"}) == 55
    assert rating_runtime.owner_id_from_lip("bad") == 0
