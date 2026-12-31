"""Тесты ZernoSP-движка классификатора (решение владельца 31.12.2026)."""

from __future__ import annotations

import pytest

from modules.classifier.zerne import engine
from modules.classifier.zerne.net import HEAD_ACTION
from modules.classifier.zerne.sortpost import ZernoSP

DELETE_TEXT = "Продам аэрогриль, всего 4500 рублей, звоните, привезу по городу"
PUBLISH_TEXT = "В Малмыже открыли новый фельдшерский пункт, врач принимает с девяти до семнадцати"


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


def test_engine_gate_default_off(monkeypatch):
    monkeypatch.delenv("ZERNE_ENGINE_ENABLED", raising=False)
    assert engine.engine_enabled() is False
    monkeypatch.setenv("ZERNE_ENGINE_ENABLED", "1")
    assert engine.engine_enabled() is True


def test_verdicts_from_net_returns_action_and_theme(net):
    posts = [
        {"lip": "100_1", "text": PUBLISH_TEXT, "region_code": "mi"},
        {"lip": "100_2", "text": DELETE_TEXT, "region_code": "mi"},
    ]
    run = engine.verdicts_from_net(posts, "mi", net)
    by_lip = {v.lip: v for v in run["verdicts"]}
    assert by_lip["100_1"].normalized_action() == "publish"
    assert by_lip["100_1"].theme == "новости"
    assert by_lip["100_2"].normalized_action() == "delete"
    assert by_lip["100_2"].theme == "мусор"
    assert 0 <= by_lip["100_1"].confidence <= 100
    assert by_lip["100_1"].model == engine.MODEL_NAME
    assert run["skipped_no_text"] == 0


def test_verdicts_from_net_skips_empty_text(net):
    run = engine.verdicts_from_net(
        [{"lip": "100_1", "text": "   ", "region_code": "mi"}], "mi", net
    )
    assert run["verdicts"] == []
    assert run["skipped_no_text"] == 1


def test_verdicts_use_post_region_when_batch_has_many(net):
    run = engine.verdicts_from_net(
        [{"lip": "100_1", "text": PUBLISH_TEXT, "region_code": "vp"}], "mi", net
    )
    assert run["verdicts"][0].region_code == "vp"


def test_classify_posts_fail_open_without_model(monkeypatch):
    monkeypatch.setattr("modules.classifier.zerne.hook.load_cached", lambda *a, **k: None)
    run = engine.classify_posts([{"lip": "1_1", "text": "текст"}], region_code="mi")
    assert run["verdicts"] == []
    assert run["failures"]


def test_classify_posts_uses_cached_model(monkeypatch, net):
    monkeypatch.setattr("modules.classifier.zerne.hook.load_cached", lambda *a, **k: net)
    run = engine.classify_posts(
        [{"lip": "100_1", "text": PUBLISH_TEXT, "region_code": "mi"}], region_code="mi"
    )
    assert len(run["verdicts"]) == 1
    assert run["verdicts"][0].lip == "100_1"
