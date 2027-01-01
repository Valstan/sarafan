"""Тесты ZernoCV — локальной микросети конвейера сайтов."""

from __future__ import annotations

from pathlib import Path

from modules.classifier.zerne.conveyor import ConveyorFeatureSpace, ConveyorNet
from modules.conveyor import classify as classify_mod
from modules.conveyor.section_hints import section_hints


def test_features_depend_on_site_and_owner():
    space = ConveyorFeatureSpace(1 << 12)
    text = "В Калинино прошёл концерт"
    a = space.features(text, {"site": "vmalmyzhe", "owner": "1", "theme": "kultura"})
    b = space.features(text, {"site": "kultura", "owner": "1", "theme": "kultura"})
    c = space.features(text, {"site": "vmalmyzhe", "owner": "2", "theme": "kultura"})
    assert a != b and a != c


def test_train_and_decide_accept_with_section():
    net = ConveyorNet(buckets=1 << 12)
    for _ in range(30):
        net.train_example(
            "В Калинино прошёл концерт",
            "accept",
            "kalinino",
            context={"site": "kultura", "theme": "kultura", "owner": "1"},
        )
        net.train_example(
            "Федеральная новость без местной привязки",
            "reject",
            "",
            context={"site": "kultura", "theme": "novosti", "owner": "2"},
        )
    d = net.decide(
        "В Калинино прошёл концерт", {"site": "kultura", "theme": "kultura", "owner": "1"}
    )
    assert d["action"] == "accept"
    assert d["section"] == "kalinino"
    r = net.decide("Федеральная новость без местной привязки", {"site": "kultura"})
    assert r["action"] == "reject"


def test_save_load_roundtrip(tmp_path: Path):
    net = ConveyorNet(buckets=1 << 12)
    for _ in range(10):
        net.train_example(
            "В Малмыже открыли пункт", "accept", "novosti", context={"site": "vmalmyzhe"}
        )
        net.train_example("Федеральная новость", "reject", "", context={"site": "vmalmyzhe"})
    target = net.save(tmp_path / "conveyor.zrn")
    loaded = ConveyorNet.load(target)
    assert loaded is not None
    assert loaded.decide("В Малмыже открыли пункт", {"site": "vmalmyzhe"})["action"] == "accept"
    assert loaded.decide("Федеральная новость", {"site": "vmalmyzhe"})["action"] == "reject"


def test_section_hints():
    assert "kalinino" in section_hints("В селе Калинино прошёл праздник", "kultura")
    assert "rckd" in section_hints("РЦКД приглашает на концерт", "kultura")
    assert "savali" in section_hints("В Савалях открылась выставка", "kultura")
    assert section_hints("Федеральная новость", "vmalmyzhe") == []


def test_fallback_title():
    assert (
        classify_mod.fallback_title("🔥 В Малмыже открыли пункт\n\nТекст")
        == "В Малмыже открыли пункт"
    )
    assert classify_mod.fallback_title("   ") == ""
    long = "а" * 120
    assert len(classify_mod.fallback_title(long)) <= 91


class _FakeNet:
    def __init__(self, action: str, section: str = "novosti"):
        self.action = action
        self.section = section

    def decide(self, text, context=None):
        return {
            "action": self.action,
            "section": self.section,
            "confidence": 0.9,
            "section_confidence": 0.8,
        }


def test_classify_zerne_accept_and_reject(monkeypatch):
    monkeypatch.setenv("CONVEYOR_ENGINE", "zerne")
    post = {
        "lip": "1_2",
        "text": "В Малмыже открыли новый фельдшерский пункт, врач принимает с девяти до семнадцати",
        "theme": "novost",
    }
    monkeypatch.setattr(
        "modules.classifier.zerne.conveyor.ConveyorNet.load", lambda *a, **k: _FakeNet("accept")
    )
    res = classify_mod.classify(post, sections=("novosti",), site="vmalmyzhe")
    assert res["ok"] is True
    assert res["verdict"]["action"] == "accept"
    assert res["verdict"]["title"]
    assert res["verdict"]["text"] == post["text"]

    monkeypatch.setattr(
        "modules.classifier.zerne.conveyor.ConveyorNet.load", lambda *a, **k: _FakeNet("reject")
    )
    res = classify_mod.classify(post, sections=("novosti",), site="vmalmyzhe")
    assert res["ok"] is False
    assert res["reason"].startswith("zerne_reject:")


def test_classify_zerne_without_model_fails_open_to_failed(monkeypatch):
    monkeypatch.setenv("CONVEYOR_ENGINE", "zerne")
    monkeypatch.setattr("modules.classifier.zerne.conveyor.ConveyorNet.load", lambda *a, **k: None)
    res = classify_mod.classify(
        {"lip": "1_2", "text": "Текст поста"}, sections=("novosti",), site="vmalmyzhe"
    )
    assert res["ok"] is False
    assert res["reason"] == "zerne:no_model"
