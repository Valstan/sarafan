"""Алгоритмический выбор решения в переписке с автором рекламной заявки.

**Зачем.** Переписку вёл агент-нейросеть: она читала ответ автора и отвечала
в JSON — ``pays`` (готов оплатить), ``declines`` (не оплачивает) или ``continue``
(вопрос — отвечаем и ждём). Пока движок недоступен, автор задавал вопрос и
получал тишину, а диалог висел.

**Как решает алгоритм.** Сигналы — в файле ``rules/ad_network_dialog.json``:
что в ответе автора означает «оплачу», что означает «не буду» и на какой вопрос
(author asks) нужно ответить шаблоном. Решение — по весам, спорное уходит в
``continue``: алгоритм не отказывает человеку и не записывает оплату, которой
не было.

**Чего алгоритм не обещает.** Рамки — те же, что у нейросетевого агента и в
``rules/ad_network.md``: цены только из прайса (``config/ad_landing.py``), срок
выхода не обещаем, публикация — после согласования и оплаты, скидок «от себя»
не выдумываем. Шаблоны ответов собираются из прайса и реквизитов, а не
пишутся текстом.

**Отказ — не отказ автору.** Нет файла сигналов → ``None``: агент молчит и ждёт
следующего сообщения (ровно как при отказе движка — выдуманный ответ живому
человеку хуже паузы).
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from modules.ad_network import algo_signals as signals_mod

logger = logging.getLogger(__name__)

#: Решения агента по ответу автора (те же значения, что у диалога).
DECISION_PAYS = "pays"
DECISION_DECLINES = "declines"
DECISION_CONTINUE = "continue"

DECISIONS = (DECISION_PAYS, DECISION_DECLINES, DECISION_CONTINUE)

#: Файл сигналов переписки (в каталоге ``rules/``).
DIALOG_SIGNALS_FILE = "ad_network_dialog.json"

#: Переопределение пути к файлу (на боевой машине — вне git).
ENV_DIALOG_SIGNALS_PATH = "AD_NETWORK_DIALOG_SIGNALS_PATH"

#: Пороги по умолчанию, если в файле их нет.
DEFAULT_THRESHOLDS: Dict[str, int] = {DECISION_PAYS: 2, DECISION_DECLINES: 2}

#: Тип ответа: на какой вопрос отвечаем шаблоном.
ANSWER_PRICE = "price"
ANSWER_PAYMENT = "payment"
ANSWER_TERMS = "terms"
ANSWER_COMMUNITIES = "communities"
ANSWER_TIMING = "timing"
ANSWER_DEFAULT = "default"


@dataclass
class DialogSignal:
    """Сигнал ответа автора: решение, вес, причина и шаблоны."""

    id: str
    decision: str
    weight: int
    reason: str
    answer: str = ""
    patterns: List[str] = field(default_factory=list)
    compiled: List["re.Pattern[str]"] = field(default_factory=list)


@dataclass
class DialogSignals:
    """Набор сигналов переписки с порогами."""

    signals: List[DialogSignal]
    thresholds: Dict[str, int]
    version: str


def get_dialog_signals_path() -> Path:
    """Путь к файлу сигналов переписки: env либо ``rules/``."""
    raw = (os.getenv(ENV_DIALOG_SIGNALS_PATH) or "").strip()
    if raw:
        return Path(raw)
    return signals_mod.get_rules_dir() / DIALOG_SIGNALS_FILE


def _build(payload: Dict[str, Any], source: str) -> Optional[DialogSignals]:
    """Собрать набор сигналов переписки из разобранного JSON."""
    raw_signals = payload.get("decisions")
    if not isinstance(raw_signals, list) or not raw_signals:
        logger.error("ad network: в файле сигналов переписки %s нет ни одного сигнала", source)
        return None

    thresholds = dict(DEFAULT_THRESHOLDS)
    raw_thresholds = payload.get("thresholds")
    if isinstance(raw_thresholds, dict):
        for key, value in raw_thresholds.items():
            try:
                thresholds[str(key)] = int(value)
            except (TypeError, ValueError):
                logger.warning(
                    "ad network: порог %r в %s не число — беру дефолт %s",
                    key,
                    source,
                    DEFAULT_THRESHOLDS.get(str(key)),
                )

    signals: List[DialogSignal] = []
    for item in raw_signals:
        if not isinstance(item, dict):
            continue
        signal_id = str(item.get("id") or "").strip()
        decision = str(item.get("decision") or "").strip()
        if not signal_id or decision not in DECISIONS:
            logger.warning(
                "ad network: сигнал переписки %r пропущен (нет id или неизвестное решение)",
                item,
            )
            continue
        try:
            weight = int(item.get("weight", 1))
        except (TypeError, ValueError):
            weight = 1
        patterns = item.get("patterns")
        patterns = [str(p) for p in patterns] if isinstance(patterns, list) else []
        compiled, _broken = signals_mod.compile_patterns(signal_id, patterns)
        signals.append(
            DialogSignal(
                id=signal_id,
                decision=decision,
                weight=weight,
                reason=str(item.get("reason") or "").strip()[:400],
                answer=str(item.get("answer") or "").strip(),
                patterns=patterns,
                compiled=compiled,
            )
        )

    if not signals:
        logger.error("ad network: в файле сигналов переписки %s не осталось ни одного", source)
        return None

    version = signals_mod._fingerprint(  # noqa: SLF001 — отпечаток набора сигналов
        [
            signals_mod.Signal(
                id=sig.id,
                outcome=sig.decision,
                weight=sig.weight,
                reason=sig.reason,
                patterns=sig.patterns,
            )
            for sig in signals
        ],
        thresholds,
    )
    return DialogSignals(signals=signals, thresholds=thresholds, version=version)


def load_dialog_signals(path: Optional[Path] = None) -> Optional[DialogSignals]:
    """Загрузить сигналы переписки. ``None`` — файла нет или он нечитаем."""
    target = path if path is not None else get_dialog_signals_path()
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        logger.error("ad network: файл сигналов переписки не найден: %s", target)
        return None
    except (OSError, ValueError) as e:
        logger.error("ad network: файл сигналов переписки не прочитан (%s): %s", e, target)
        return None
    try:
        payload = json.loads(raw)
    except ValueError as e:
        logger.error("ad network: файл сигналов переписки не разобран (%s): %s", e, target)
        return None
    if not isinstance(payload, dict):
        logger.error("ad network: файл сигналов переписки — не объект: %s", target)
        return None
    return _build(payload, str(target))


def _matched(text: str, signals: DialogSignals) -> List[DialogSignal]:
    """Сигналы, которые сработали на тексте ответа автора."""
    body = signals_mod.normalize(text)
    out: List[DialogSignal] = []
    if not body:
        return out
    for sig in signals.signals:
        for pattern in sig.compiled:
            if pattern.search(body):
                out.append(sig)
                break
    return out


def _price_reply(client_id: Optional[int]) -> str:
    """Ответ на вопрос о ценах — только из прайса."""
    from modules.ad_network import dialog as dialog_mod

    lines = ["Условия и цены:", dialog_mod.price_block(client_id)]
    link = dialog_mod.services_link()
    if link:
        lines.append(f"Услуги и прайс: {link}")
    lines.append("Напишите, в каком сообществе и когда размещать — оформим размещение.")
    return "\n".join(lines)


def _payment_reply() -> str:
    """Ответ на вопрос об оплате — реквизиты из лендинга."""
    from config.ad_landing import PAYMENTS, RECEIPT_NOTE

    lines = ["Оплата переводом на карту:"]
    for row in PAYMENTS:
        holder = str(row.get("holder") or "").strip()
        lines.append(
            f"- {row.get('bank')}: {row.get('phone')}" + (f" ({holder})" if holder else "")
        )
    if RECEIPT_NOTE:
        lines.append(RECEIPT_NOTE)
    lines.append("Напишите, в каком сообществе и когда размещать — оформим размещение.")
    return "\n".join(lines)


def _terms_reply() -> str:
    """Ответ на вопрос «что входит» — услуги и правила из лендинга."""
    from config.ad_landing import EXTRAS, SINGLE_SERVICES

    lines = ["Что входит в размещение:"]
    for row in SINGLE_SERVICES:
        lines.append(f"- {row.get('title')}: {row.get('price')}.")
    for extra in list(EXTRAS)[:3]:
        lines.append(f"- {extra}")
    lines.append("Напишите, в каком сообществе и когда размещать — оформим размещение.")
    return "\n".join(lines)


def _communities_reply(community_name: Optional[str]) -> str:
    """Ответ на вопрос «где размещать» — без обещаний конкретных сообществ."""
    lines = ["Размещаем рекламу в районных сообществах сети «Сарафан»."]
    if community_name:
        lines.append(f"Ваш пост предложен в сообществе «{community_name}».")
    lines.append("Напишите, в каких сообществах размещать и когда — оформим размещение.")
    return "\n".join(lines)


def _timing_reply() -> str:
    """Ответ на вопрос о сроке: срок выхода не обещаем (рамки файла правил)."""
    return (
        "Срок выхода поста мы не обещаем: публикация идёт после согласования "
        "и оплаты. Напишите, в каком сообществе и когда размещать — оформим размещение."
    )


def _default_reply() -> str:
    """Ответ, когда вопрос не распознан: просим недостающее, не выдумываем."""
    return "Уточните, в каком сообществе и когда размещать, и как оплатить — " "оформим размещение."


def _reply_for(answer: str, client_id: Optional[int], community_name: Optional[str]) -> str:
    """Собрать ответ по типу вопроса."""
    if answer == ANSWER_PRICE:
        return _price_reply(client_id)
    if answer == ANSWER_PAYMENT:
        return _payment_reply()
    if answer == ANSWER_TERMS:
        return _terms_reply()
    if answer == ANSWER_COMMUNITIES:
        return _communities_reply(community_name)
    if answer == ANSWER_TIMING:
        return _timing_reply()
    return _default_reply()


async def decide_reply(
    text: str,
    *,
    client_id: Optional[int] = None,
    community_name: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Что ответить автору и каков вывод — без нейросети.

    Возвращает ``{"decision": "pays|declines|continue", "reply": str}`` либо
    ``None`` — сигналов нет (тогда агент молчит и ждёт).
    """
    body = (text or "").strip()
    if not body:
        return None

    signals = load_dialog_signals()
    if signals is None:
        logger.error("ad network: сигналы переписки недоступны — ждём")
        return None

    matched = _matched(body, signals)
    pays_score = sum(sig.weight for sig in matched if sig.decision == DECISION_PAYS)
    declines_score = sum(sig.weight for sig in matched if sig.decision == DECISION_DECLINES)

    pays_ok = pays_score >= int(signals.thresholds.get(DECISION_PAYS, 99))
    declines_ok = declines_score >= int(signals.thresholds.get(DECISION_DECLINES, 99))

    answer = ""
    best_weight = 0
    for sig in matched:
        if sig.decision != DECISION_CONTINUE or not sig.answer:
            continue
        if sig.weight > best_weight:
            best_weight = sig.weight
            answer = sig.answer

    if pays_ok and declines_ok:
        # Спорно: и «готов оплатить», и «дорого» в одном сообщении. Не отказываем
        # и не записываем оплату — уточняем.
        logger.info(
            "ad network: ответ автора спорный (оплата %s, отказ %s) — уточняем",
            pays_score,
            declines_score,
        )
        return {
            "decision": DECISION_CONTINUE,
            "reply": _default_reply(),
            "confidence": 0,
        }

    if pays_ok:
        logger.info("ad network: автор готов оплатить (вес %s)", pays_score)
        return {"decision": DECISION_PAYS, "reply": "", "confidence": pays_score}
    if declines_ok:
        logger.info("ad network: автор отказался (вес %s)", declines_score)
        return {"decision": DECISION_DECLINES, "reply": "", "confidence": declines_score}

    reply = _reply_for(answer, client_id, community_name)
    return {"decision": DECISION_CONTINUE, "reply": reply, "confidence": 0}


__all__ = (
    "ANSWER_COMMUNITIES",
    "ANSWER_DEFAULT",
    "ANSWER_PAYMENT",
    "ANSWER_PRICE",
    "ANSWER_TERMS",
    "ANSWER_TIMING",
    "DECISIONS",
    "DECISION_CONTINUE",
    "DECISION_DECLINES",
    "DECISION_PAYS",
    "DEFAULT_THRESHOLDS",
    "DIALOG_SIGNALS_FILE",
    "ENV_DIALOG_SIGNALS_PATH",
    "DialogSignal",
    "DialogSignals",
    "decide_reply",
    "get_dialog_signals_path",
    "load_dialog_signals",
)
