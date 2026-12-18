"""Тесты нейросети-судьи разбора предложек (modules/ad_network/judge.py).

**Про имя функции.** Нейросетевой путь теперь зовётся ``neural_judge``:
``judge`` — переключатель (``AD_NETWORK_ENGINE``: алгоритм / нейросеть / авто),
и его тесты лежат отдельно (``test_algo_engine.py``). Здесь — только поведение
нейросети: разбор JSON, отказ движка, правила файла в промпте.
"""

from __future__ import annotations

import pytest

from modules.ad_network import judge as judge_mod
from modules.ad_network import rules as rules_mod


def test_normalize_verdict_accepts_known_outcome():
    verdict = judge_mod.normalize_verdict(
        {"outcome": "trash", "reason": "объявление о мебели", "confidence": 90}
    )
    assert verdict["outcome"] == "trash"
    assert verdict["reason"] == "объявление о мебели"
    assert verdict["confidence"] == 90


def test_low_confidence_becomes_hold():
    """Сомнение — отдельный исход: спорное решает человек."""
    verdict = judge_mod.normalize_verdict(
        {"outcome": "trash", "reason": "похоже на мусор", "confidence": 20}
    )
    assert verdict["outcome"] == "hold"


def test_unknown_outcome_is_rejected():
    assert judge_mod.normalize_verdict({"outcome": "maybe", "confidence": 99}) is None
    assert judge_mod.normalize_verdict({"confidence": 99}) is None


def test_build_system_prompt_contains_rules_file():
    """Правила в промпте — из файла, а не из кода."""
    prompt = judge_mod.build_system_prompt("ПРАВИЛО-ИЗ-ФАЙЛА")
    assert "ПРАВИЛО-ИЗ-ФАЙЛА" in prompt
    assert "ad_request" in prompt
    assert "hold" in prompt


def test_build_system_prompt_says_so_when_rules_missing():
    """Пустые правила — не повод молчать: промпт честно говорит об этом."""
    prompt = judge_mod.build_system_prompt("")
    assert "не заданы" in prompt


@pytest.mark.asyncio
async def test_judge_returns_verdict(monkeypatch):
    """Судья зовёт движок и разбирает JSON-ответ."""
    captured = {}

    def fake_chat(**kwargs):
        captured.update(kwargs)
        return {
            "ok": True,
            "content": (
                '{"outcome": "ad_request", "reason": "хочет разместить рекламу", '
                '"confidence": 88}'
            ),
        }

    monkeypatch.setattr("modules.classifier.headless.chat", fake_chat)
    verdict = await judge_mod.neural_judge("Хочу разместить рекламу у вас")
    assert verdict["outcome"] == "ad_request"
    assert verdict["confidence"] == 88
    assert "rules" in captured["system"].lower() or "правила" in captured["system"].lower()
    assert captured["label"] == judge_mod.LABEL


@pytest.mark.asyncio
async def test_judge_returns_none_when_engine_fails(monkeypatch):
    """Отказ движка — не вердикт: предложка ждёт, а не отклоняется."""
    monkeypatch.setattr(
        "modules.classifier.headless.chat",
        lambda **kwargs: {"ok": False, "reason": "accounts_exhausted"},
    )
    assert await judge_mod.neural_judge("любой текст") is None


@pytest.mark.asyncio
async def test_judge_returns_none_on_unparseable(monkeypatch):
    monkeypatch.setattr(
        "modules.classifier.headless.chat",
        lambda **kwargs: {"ok": True, "content": "не json вовсе"},
    )
    assert await judge_mod.neural_judge("любой текст") is None


@pytest.mark.asyncio
async def test_judge_uses_file_rules(monkeypatch):
    """В промпт уходят действующие правила файла (в т.ч. утверждённые выученные)."""
    captured = {}

    def fake_chat(**kwargs):
        captured.update(kwargs)
        return {"ok": True, "content": '{"outcome": "regular", "reason": "ок", "confidence": 70}'}

    monkeypatch.setattr("modules.classifier.headless.chat", fake_chat)
    await judge_mod.neural_judge("новость района", rules="ПРАВИЛО-ИЗ-ФАЙЛА")
    assert "ПРАВИЛО-ИЗ-ФАЙЛА" in captured["system"]


@pytest.mark.asyncio
async def test_judge_empty_text_returns_none():
    assert await judge_mod.neural_judge("   ") is None


def test_effective_rules_include_approved_learned_only(tmp_path, monkeypatch):
    """В промпт идёт база + утверждённые выученные, но не черновики."""
    path = tmp_path / "learned.md"
    rules_mod.append_learned_rule("Черновик", rule_id=1, path=path)
    rules_mod.append_learned_rule("Утверждённое", rule_id=2, path=path)
    rules_mod.set_learned_status(2, rules_mod.STATUS_APPROVED, path=path)
    learned = rules_mod.load_learned_rules(path)
    effective = rules_mod.render_effective_rules(base="БАЗА", learned=learned)
    assert "БАЗА" in effective
    assert "Утверждённое" in effective
    assert "Черновик" not in effective
