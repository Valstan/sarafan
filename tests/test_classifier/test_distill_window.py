"""Окно сырья дистилляции и переключатель движка — два дефекта, найденных 08.12.

**Что здесь стережётся.**

1. **Окно сырья** (``CLASSIFIER_DISTILL_WINDOW_DAYS``). Правки оператора идут
   волнами, а не каждый день: в бою они были 30.10 и 06.11, потом поток встал.
   При жёстких 30 сутках на тихом участке дистиллятор видит пустое сырьё и
   рапортует ``not-enough-material`` — исход честный, но слой ``proposed``
   пустеет неделями и выглядит сломанным. Окно стало настраиваемым.

2. **Движок дистилляции.** Раньше дистиллятор звал платный DeepSeek напрямую
   (``modules.deepseek_client.chat``), минуя общий переключатель
   ``CLASSIFIER_ENGINE``. На проде движок — MiniMax, и дистилляция была бы
   единственным местом, где платный движок зовут без флага; теперь она идёт
   тем же путём, что и всё остальное (плюс бесплатная страховка DeepSeek).

3. **Задание агенту.** Без явного ``task`` модель отвечает «вердиктами по
   постам» (дефолтное задание классификатора) вместо обобщения.
"""

from __future__ import annotations

import config.classifier as cfg
from modules.classifier import distill


def test_window_defaults_to_thirty_days(monkeypatch):
    monkeypatch.delenv("CLASSIFIER_DISTILL_WINDOW_DAYS", raising=False)
    assert cfg.get_distill_window_days() == 30


def test_window_is_configurable(monkeypatch):
    monkeypatch.setenv("CLASSIFIER_DISTILL_WINDOW_DAYS", "90")
    assert cfg.get_distill_window_days() == 90


def test_window_is_bounded(monkeypatch):
    monkeypatch.setenv("CLASSIFIER_DISTILL_WINDOW_DAYS", "1")
    assert cfg.get_distill_window_days() == 7  # нижняя граница
    monkeypatch.setenv("CLASSIFIER_DISTILL_WINDOW_DAYS", "9999")
    assert cfg.get_distill_window_days() == 365  # верхняя граница


def test_broken_window_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("CLASSIFIER_DISTILL_WINDOW_DAYS", "не число")
    assert cfg.get_distill_window_days() == 30


def test_distill_uses_shared_engine_switch(monkeypatch):
    """Дистилляция идёт через общий переключатель, а не мимо него."""
    from modules.classifier import headless

    assert distill.chat is headless.chat


def test_distill_passes_explicit_task(monkeypatch):
    """Без своего задания модель ответит вердиктами, а не обобщением правил."""
    calls = []

    def fake_chat(**kwargs):
        calls.append(kwargs)
        return {"ok": True, "content": '{"proposals": []}', "model": "m", "usage": {}}

    monkeypatch.setattr(distill, "chat", fake_chat)
    corrections = [
        {
            "lip": f"1_{i}",
            "region_code": "mi",
            "verdict_type": "action",
            "ai_value": "publish",
            "operator_value": "delete",
            "post_text": f"Продам автомобиль номер {i}",
        }
        for i in range(12)
    ]
    distill.distill(corrections, postulates="x")
    assert calls, "дистиллятор не позвал модель"
    task = str(calls[0].get("task") or "")
    assert "правил" in task.lower()
