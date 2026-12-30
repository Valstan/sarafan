"""Тесты очереди чистки меток ZernoSP."""

from __future__ import annotations

from pathlib import Path

import pytest

from modules.classifier.zerne import cleaning
from modules.classifier.zerne.corpus import LabeledPost
from modules.classifier.zerne.net import HEAD_ACTION
from modules.classifier.zerne.sortpost import ZernoSP

PUBLISH_TEXT = "В Малмыже открыли новый фельдшерский пункт, врач принимает с девяти до семнадцати"
DELETE_TEXT = "Продам аэрогриль, всего 4500 рублей, звоните, привезу по городу"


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


def test_candidates_include_confident_action_disagreement(net):
    post = LabeledPost(
        lip="100_1", text=DELETE_TEXT, action="publish", theme="новости", region_code="mi"
    )
    items = cleaning.build_candidates([post], net, min_confidence=0.5)
    assert len(items) == 1
    assert items[0]["reason"] == "action"
    assert items[0]["label_action"] == "publish"
    assert items[0]["zerne_action"] == "delete"


def test_candidates_include_theme_disagreement_when_action_matches(net):
    post = LabeledPost(
        lip="100_1", text=PUBLISH_TEXT, action="publish", theme="спорт", region_code="mi"
    )
    items = cleaning.build_candidates([post], net, min_confidence=0.5)
    assert len(items) == 1
    assert items[0]["reason"] == "theme"
    assert items[0]["label_theme"] == "спорт"


def test_correct_label_is_not_a_candidate(net):
    post = LabeledPost(
        lip="100_1", text=PUBLISH_TEXT, action="publish", theme="новости", region_code="mi"
    )
    assert cleaning.build_candidates([post], net, min_confidence=0.5) == []


def test_candidates_respect_confidence_threshold(net):
    post = LabeledPost(
        lip="100_1", text=DELETE_TEXT, action="publish", theme="новости", region_code="mi"
    )
    assert cleaning.build_candidates([post], net, min_confidence=1.01) == []


def test_queue_round_trip(tmp_path: Path):
    items = [{"lip": "1_2", "score": 0.9}, {"lip": "1_1", "score": 0.8}]
    target = cleaning.save_queue(items, tmp_path / "q.json", meta={"candidates": 2})
    loaded = cleaning.load_queue(target)
    assert [item["lip"] for item in loaded] == ["1_2", "1_1"]


def test_load_queue_missing_or_broken_is_empty(tmp_path: Path):
    assert cleaning.load_queue(tmp_path / "absent.json") == []
    broken = tmp_path / "broken.json"
    broken.write_text("не json", encoding="utf-8")
    assert cleaning.load_queue(broken) == []
