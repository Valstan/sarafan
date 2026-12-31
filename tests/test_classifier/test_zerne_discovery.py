"""Тесты ZernoDC — категоризации сообществ-доноров."""

from __future__ import annotations

import asyncio
import json

from modules.classifier.zerne import discovery as zd
from modules.discovery import ai_categorizer


def _trained_net(classes=("admin", "novost", "other")):
    net = zd.ZernoDC(buckets=2048, classes=classes)
    samples = [
        ("Администрация района официальные новости и постановления", "admin"),
        ("Администрация сельского поселения отчёт главы", "admin"),
        ("Новости посёлка, происшествия и ДТП", "novost"),
        ("Свежие новости района за сегодня", "novost"),
        ("Объявления куплю продам барахолка", "other"),
        ("Продам гараж, звоните", "other"),
    ]
    for _ in range(8):
        for text, category in samples:
            net.train_example(text, category)
    return net


def test_build_text_includes_name_description_and_posts():
    text = zd.build_text("Дом культуры", "Афиша и кружки", ["Концерт в субботу"])
    assert "Дом культуры" in text
    assert "Афиша и кружки" in text
    assert "Концерт в субботу" in text


def test_assess_returns_category_and_confidence():
    net = _trained_net()
    result = net.assess("Новости района и происшествия за сегодня")
    assert result["category"] == "novost"
    assert 0.0 <= result["confidence"] <= 100.0
    assert "margin" in result


def test_save_load_roundtrip(tmp_path):
    net = _trained_net()
    net.margin_calibration = {"a": 2.0, "b": -0.5, "scale": 1000.0}
    target = tmp_path / "discovery.zrn"
    net.save(target)
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["format"] == zd.FORMAT
    assert payload["classes"] == net.classes
    loaded = zd.ZernoDC.load(target)
    assert loaded is not None
    before = net.assess("Администрация района отчёт главы")
    after = loaded.assess("Администрация района отчёт главы")
    assert before["category"] == after["category"]
    assert before["confidence"] == after["confidence"]


def test_missing_model_returns_none(tmp_path):
    assert zd.ZernoDC.load(tmp_path / "absent.zrn") is None
    assert zd.load_cached(tmp_path / "absent.zrn") is None


def test_fit_margin_calibration_returns_monotone_probability():
    pairs = [(100.0, False), (200.0, False), (400.0, True), (700.0, True), (900.0, True)]
    calibration = zd.fit_margin_calibration(pairs)
    assert calibration is not None
    assert zd._calibrated_confidence(900.0, calibration) > zd._calibrated_confidence(
        100.0, calibration
    )


def test_zerne_engine_categorizes_candidate(tmp_path, monkeypatch):
    net = _trained_net()
    target = tmp_path / "discovery.zrn"
    net.save(target)
    monkeypatch.setenv("DISCOVERY_ENGINE", "zerne")
    monkeypatch.setenv("ZERNE_DISCOVERY_MODEL_PATH", str(target))
    zd.forget_cache()
    result = asyncio.run(
        ai_categorizer.categorize_candidate(
            name="Администрация района",
            recent_posts=["Официальные новости и постановления"],
            region_name="Малмыжский район",
        )
    )
    assert result["success"] is True
    assert result["engine"] == "zerne"
    assert result["category"] in ai_categorizer.ALLOWED_CATEGORIES
    assert 0 <= result["confidence"] <= 100


def test_zerne_engine_bulk_keeps_length_and_order(tmp_path, monkeypatch):
    net = _trained_net()
    target = tmp_path / "discovery.zrn"
    net.save(target)
    monkeypatch.setenv("DISCOVERY_ENGINE", "zerne")
    monkeypatch.setenv("ZERNE_DISCOVERY_MODEL_PATH", str(target))
    zd.forget_cache()
    cards = [
        {"name": "Новости района", "recent_posts": ["происшествия и ДТП"]},
        {"name": "", "recent_posts": []},
        {"name": "Администрация", "recent_posts": ["отчёт главы"]},
    ]
    results = asyncio.run(ai_categorizer.categorize_candidates_bulk(cards))
    assert len(results) == 3
    assert results[1]["success"] is False
    assert results[0]["engine"] == "zerne"
    assert results[2]["engine"] == "zerne"


def test_zerne_engine_without_model_fails_open(monkeypatch, tmp_path):
    monkeypatch.setenv("DISCOVERY_ENGINE", "zerne")
    monkeypatch.setenv("ZERNE_DISCOVERY_MODEL_PATH", str(tmp_path / "absent.zrn"))
    zd.forget_cache()
    result = asyncio.run(ai_categorizer.categorize_candidate(name="Тест"))
    assert result["success"] is False
    assert result["engine"] == "zerne"


def test_union_is_an_allowed_category():
    assert "union" in ai_categorizer.ALLOWED_CATEGORIES
