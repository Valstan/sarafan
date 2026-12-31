"""Тесты сторожа дообучения ZernoSP по накопленным правкам владельца."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from modules.classifier.zerne import retrain


class _Result:
    def __init__(self, value):
        self._value = value

    def scalar(self):
        return self._value


class _Session:
    def __init__(self, count):
        self.count = count

    async def execute(self, _stmt):
        return _Result(self.count)


def _state(tmp_path: Path, **extra):
    path = tmp_path / "retrain_state.json"
    state = {"last_retrain_at": "2026-12-20T00:00:00"}
    state.update(extra)
    retrain.save_state(state, path)
    return path


def test_threshold_default_and_env(monkeypatch):
    monkeypatch.delenv("ZERNE_RETRAIN_CORRECTIONS", raising=False)
    assert retrain.corrections_threshold() == 100
    monkeypatch.setenv("ZERNE_RETRAIN_CORRECTIONS", "50")
    assert retrain.corrections_threshold() == 50
    monkeypatch.setenv("ZERNE_RETRAIN_CORRECTIONS", "abc")
    assert retrain.corrections_threshold() == 100


@pytest.mark.asyncio
async def test_watch_initializes_baseline_when_state_missing(tmp_path, monkeypatch):
    monkeypatch.setattr("modules.classifier.zerne.hook.load_cached", lambda *a, **k: None)
    path = tmp_path / "state.json"
    called = []
    out = await retrain.run_watch(
        _Session(100),
        now=datetime(2026, 12, 31, 12),
        trigger=lambda: called.append(1),
        path=path,
    )
    assert out["status"] == "initialized"
    assert called == []
    assert retrain.load_state(path)["last_retrain_at"] == "2026-12-31T12:00:00"


@pytest.mark.asyncio
async def test_watch_waits_below_threshold(tmp_path):
    path = _state(tmp_path)
    called = []
    out = await retrain.run_watch(
        _Session(99),
        now=datetime(2026, 12, 31, 12),
        trigger=lambda: called.append(1),
        path=path,
    )
    assert out == {"status": "waiting", "corrections": 99, "threshold": 100}
    assert called == []


@pytest.mark.asyncio
async def test_watch_triggers_at_threshold_and_respects_cooldown(tmp_path):
    path = _state(tmp_path)
    called = []
    out = await retrain.run_watch(
        _Session(100),
        now=datetime(2026, 12, 31, 12),
        trigger=lambda: called.append(1),
        path=path,
    )
    assert out["status"] == "triggered"
    assert called == [1]
    out2 = await retrain.run_watch(
        _Session(100),
        now=datetime(2026, 12, 31, 13),
        trigger=lambda: called.append(1),
        path=path,
    )
    assert out2["status"] == "cooldown"
    assert called == [1]


def test_mark_retrained_resets_trigger_and_baseline(tmp_path):
    path = _state(tmp_path, last_trigger_at="2026-12-31T12:00:00")
    retrain.mark_retrained(datetime(2026, 12, 31, 15), path=path)
    state = retrain.load_state(path)
    assert state["last_retrain_at"] == "2026-12-31T15:00:00"
    assert "last_trigger_at" not in state
