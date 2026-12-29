"""Тесты ZernoSP-фильтра волны (режим «фильтр», P300)."""

from __future__ import annotations

import pytest

from modules.classifier.zerne import filter as zfilter
from modules.classifier.zerne.net import HEAD_ACTION
from modules.classifier.zerne.sortpost import ZernoSP

DELETE_TEXT = "Продам аэрогриль, всего 4500 рублей, звоните, привезу по городу"
PUBLISH_TEXT = "В Малмыже открыли новый фельдшерский пункт, врач принимает с девяти до семнадцати"


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _Session:
    def __init__(self, rows=()):
        self.rows = list(rows)

    async def execute(self, _stmt):
        return _Result(self.rows)


@pytest.fixture
def net() -> ZernoSP:
    model = ZernoSP(buckets=1 << 12)
    for name in ("publish", "delete", "hold"):
        model.add_class(HEAD_ACTION, name)
    for _ in range(40):
        model.train_example(DELETE_TEXT, "delete", context={"region": "mi", "owner": "100"})
        model.train_example(
            PUBLISH_TEXT,
            "publish",
            "новости",
            context={"region": "mi", "owner": "100"},
        )
    return model


def test_filter_gate_default_off(monkeypatch):
    monkeypatch.delenv("ZERNE_FILTER_ENABLED", raising=False)
    assert zfilter.filter_enabled() is False
    monkeypatch.setenv("ZERNE_FILTER_ENABLED", "1")
    assert zfilter.filter_enabled() is True


def test_filter_threshold_default_and_env(monkeypatch):
    monkeypatch.delenv("ZERNE_FILTER_THRESHOLD", raising=False)
    assert zfilter.get_filter_threshold() == zfilter.DEFAULT_THRESHOLD
    monkeypatch.setenv("ZERNE_FILTER_THRESHOLD", "0.9")
    assert zfilter.get_filter_threshold() == 0.9
    monkeypatch.setenv("ZERNE_FILTER_THRESHOLD", "abc")
    assert zfilter.get_filter_threshold() == zfilter.DEFAULT_THRESHOLD


def test_filter_region_allowlist(monkeypatch):
    monkeypatch.setenv("ZERNE_FILTER_REGION_CODES", "mi, novost;ur")
    assert zfilter.get_filter_region_allowlist() == ["mi", "novost", "ur"]


def test_blocked_by_model_blocks_confident_delete_only(net):
    posts = [
        {"owner_id": -100, "id": 1, "text": DELETE_TEXT},
        {"owner_id": -100, "id": 2, "text": PUBLISH_TEXT},
    ]
    blocked = zfilter.blocked_by_model(posts, "mi", net, 0.5)
    assert "100_1" in blocked
    assert "100_2" not in blocked


def test_operator_publish_override_unblocks():
    blocked = {"100_1", "100_2"}
    assert zfilter.apply_operator_overrides(blocked, {"100_1": "publish"}) == {"100_2"}


async def test_filter_wave_blocks_confident_delete(net, monkeypatch):
    monkeypatch.setenv("ZERNE_FILTER_ENABLED", "1")
    monkeypatch.setenv("ZERNE_FILTER_THRESHOLD", "0.5")
    monkeypatch.delenv("ZERNE_FILTER_REGION_CODES", raising=False)
    monkeypatch.setattr("modules.classifier.zerne.hook.load_cached", lambda *a, **k: net)
    posts = [{"owner_id": -100, "id": 1, "text": DELETE_TEXT}]
    assert await zfilter.filter_wave_with_zerne(_Session(), posts, region_code="mi") == {"100_1"}


async def test_filter_wave_respects_operator_publish(net, monkeypatch):
    monkeypatch.setenv("ZERNE_FILTER_ENABLED", "1")
    monkeypatch.setenv("ZERNE_FILTER_THRESHOLD", "0.5")
    monkeypatch.setattr("modules.classifier.zerne.hook.load_cached", lambda *a, **k: net)

    async def fake_actions(_session, _lips):
        return {"100_1": "publish"}

    monkeypatch.setattr(zfilter, "_operator_actions_for", fake_actions)
    posts = [{"owner_id": -100, "id": 1, "text": DELETE_TEXT}]
    assert await zfilter.filter_wave_with_zerne(_Session(), posts, region_code="mi") == set()


async def test_filter_wave_respects_region_allowlist(net, monkeypatch):
    monkeypatch.setenv("ZERNE_FILTER_ENABLED", "1")
    monkeypatch.setenv("ZERNE_FILTER_THRESHOLD", "0.5")
    monkeypatch.setenv("ZERNE_FILTER_REGION_CODES", "ur")
    monkeypatch.setattr("modules.classifier.zerne.hook.load_cached", lambda *a, **k: net)
    posts = [{"owner_id": -100, "id": 1, "text": DELETE_TEXT}]
    assert await zfilter.filter_wave_with_zerne(_Session(), posts, region_code="mi") == set()


async def test_filter_wave_fail_open_on_model_error(monkeypatch):
    monkeypatch.setenv("ZERNE_FILTER_ENABLED", "1")

    def boom(*_a, **_k):
        raise RuntimeError("broken")

    monkeypatch.setattr("modules.classifier.zerne.hook.load_cached", boom)
    posts = [{"owner_id": -100, "id": 1, "text": DELETE_TEXT}]
    assert await zfilter.filter_wave_with_zerne(_Session(), posts, region_code="mi") == set()


async def test_filter_wave_disabled_returns_empty(net, monkeypatch):
    monkeypatch.delenv("ZERNE_FILTER_ENABLED", raising=False)
    monkeypatch.setattr("modules.classifier.zerne.hook.load_cached", lambda *a, **k: net)
    posts = [{"owner_id": -100, "id": 1, "text": DELETE_TEXT}]
    assert await zfilter.filter_wave_with_zerne(_Session(), posts, region_code="mi") == set()
