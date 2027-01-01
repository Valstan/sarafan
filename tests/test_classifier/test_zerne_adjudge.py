"""Тесты ZernoAJ — локального судьи рекламных заявок."""

from __future__ import annotations

import asyncio
from pathlib import Path

from modules.ad_cabinet import neural_classifier as neural
from modules.classifier.zerne.adjudge import AdJudgeFeatureSpace, AdJudgeNet

AD_TEXT = "Хочу разместить рекламу вашего канала у вас, какой прайс?"
NOT_TEXT = "Добрый день, спасибо большое за помощь с автобусом"


def test_features_depend_on_score_and_reasons():
    space = AdJudgeFeatureSpace(1 << 12)
    a = space.features(AD_TEXT, {"score": 2, "reasons": ["контакт: номер телефона"]})
    b = space.features(AD_TEXT, {"score": 0, "reasons": []})
    assert a != b


def test_train_and_decide():
    net = AdJudgeNet(buckets=1 << 12)
    for _ in range(30):
        net.train_example(AD_TEXT, True, context={"score": 2, "reasons": ["слово «реклама»"]})
        net.train_example(NOT_TEXT, False, context={"score": 0, "reasons": []})
    assert net.decide(AD_TEXT, {"score": 2, "reasons": ["слово «реклама»"]})["is_ad"] is True
    assert net.decide(NOT_TEXT, {"score": 0, "reasons": []})["is_ad"] is False


def test_save_load_roundtrip(tmp_path: Path):
    net = AdJudgeNet(buckets=1 << 12)
    for _ in range(10):
        net.train_example(AD_TEXT, True, context={"score": 2})
        net.train_example(NOT_TEXT, False, context={"score": 0})
    target = net.save(tmp_path / "adjudge.zrn")
    loaded = AdJudgeNet.load(target)
    assert loaded is not None
    assert loaded.decide(AD_TEXT, {"score": 2})["is_ad"] is True
    assert loaded.decide(NOT_TEXT, {"score": 0})["is_ad"] is False


class _FakeNet:
    def __init__(self, is_ad: bool, confidence: float = 0.9):
        self.is_ad = is_ad
        self.confidence = confidence

    def decide(self, text, context=None):
        return {"is_ad": self.is_ad, "confidence": self.confidence, "action": "ad"}


def _patch_judge_env(monkeypatch):
    monkeypatch.setenv("AD_NEURAL_MODE", "assist")
    monkeypatch.setenv("AD_NEURAL_ENGINE", "zerne")
    monkeypatch.setattr(neural, "already_judged", lambda key: False)
    monkeypatch.setattr(neural, "mark_judged", lambda key: None)


def test_judge_uses_local_model(monkeypatch):
    _patch_judge_env(monkeypatch)
    monkeypatch.setattr(
        "modules.classifier.zerne.adjudge.load_cached", lambda *a, **k: _FakeNet(True)
    )
    verdict = asyncio.run(neural.judge(AD_TEXT, score=2, reasons=["контакт"]))
    assert verdict is not None
    assert verdict["is_ad"] is True
    assert verdict["confidence"] == 90


def test_judge_low_confidence_falls_back_to_algorithm(monkeypatch):
    _patch_judge_env(monkeypatch)
    monkeypatch.setattr(
        "modules.classifier.zerne.adjudge.load_cached",
        lambda *a, **k: _FakeNet(True, confidence=0.4),
    )
    verdict = asyncio.run(neural.judge(AD_TEXT, score=2))
    assert verdict is None


def test_judge_without_model_returns_none(monkeypatch):
    _patch_judge_env(monkeypatch)
    monkeypatch.setattr("modules.classifier.zerne.adjudge.load_cached", lambda *a, **k: None)
    verdict = asyncio.run(neural.judge(AD_TEXT, score=2))
    assert verdict is None
