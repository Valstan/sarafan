"""Судья разбора предложек рекламной сети (промт КАРМАНА #282).

**Два судьи, один переключатель.** Разбор ведёт либо **нейросеть** по файлу
правил (``neural_judge``), либо **алгоритм** по сигналам из файла
(``modules/ad_network/algo_judge.py``). Какой из них работает — решает
``AD_NETWORK_ENGINE`` (см. :mod:`modules.ad_network.engine`); по умолчанию
``algo``, потому что движок может быть недоступен, а продажа рекламы — живая
работа, которая не должна вставать из-за чужого сбоя.

**Зачем отдельный судья, а не классификатор ленты.** Классификатор отвечает на
другой вопрос: «постить это в сводку района или нет». Предложенный пост —
это ровно то, что в сводку **не** должно попасть, поэтому движок сказал бы на
рекламную заявку «удали», и мы не отличили бы заявку от мусора. Здесь другой
вопрос и другой промпт: **что делать с предложкой**.

**Правила — из файла, а не из кода.** Судья читает ``rules/ad_network.md``
(плюс утверждённые выученные правила) и получает их текстом. Правило добавляется
правкой файла — без релиза кода. Пустой файл правил — не ошибка: судья тогда
работает на голой схеме ответа и склоняется к ``hold`` (решает человек).

**Что делает отказ движка.** Если модель не ответила или ответ не разобрался —
вердикта нет (``None``). Это **не** «мусор»: заявка остаётся неразобранной и
попадёт в разбор снова. Молчаливый отказ не должен ни отклонить чужой пост, ни
начать переписку.

**Сомнение — отдельный исход.** Уверенность ниже ``MIN_CONFIDENCE`` даёт
``hold``: спорное уходит человеку, а не в отказ и не в публикацию.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

#: Рекламная заявка — автор хочет размещение.
OUTCOME_AD_REQUEST = "ad_request"
#: Мусор — отклоняем сразу, с причиной.
OUTCOME_TRASH = "trash"
#: Обычный пост — по общим правилам, агент не вмешивается.
OUTCOME_REGULAR = "regular"
#: Сомнение — решает человек.
OUTCOME_HOLD = "hold"

OUTCOMES = (OUTCOME_AD_REQUEST, OUTCOME_TRASH, OUTCOME_REGULAR, OUTCOME_HOLD)

#: Ниже этой уверенности вердикт не принимается — исход ``hold``.
MIN_CONFIDENCE = 60

#: Сколько символов текста отдаём движку (заявка — пара абзацев).
TEXT_LIMIT = 1500

#: Метка потока для панели расхода: «куда уходят деньги».
LABEL = "ad_network_judge"

_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)

#: Каркас системного промпта. Правила подставляются текстом файла — сам
#: вердикт и его формат описаны здесь, а редакционные решения — в файле.
SYSTEM_TEMPLATE = """Ты — судья разбора предложенных постов рекламной сети «Сарафан».

Вопрос, на который ты отвечаешь: что делать с этой предложкой?

{rules_block}

Ты НЕ решаешь, публиковать ли пост в ленту района, и НЕ обещаешь автору ничего
сверх прайса. Ты выбираешь один из четырёх исходов и объясняешь решение одной
фразой.

Отвечай СТРОГО JSON, без markdown и без пояснений:
{{"outcome": "ad_request|trash|regular|hold", "reason": "кратко, по-русски", "confidence": 0-100}}
"""

#: Задание агенту. Отдельное от классификаторского: движок отвечает «по схеме
#: из системного промпта», и чужое задание он выполняет по привычке.
TASK_TEXT = (
    "Определи по тексту из прикреплённого файла, что делать с этим предложенным "
    "постом: рекламная заявка (ad_request), мусор (trash), обычный пост (regular) "
    "или сомнение (hold). Ответ — только JSON по схеме из системного промпта, "
    "без пояснений."
)


def _rules_block(rules: str) -> str:
    """Блок правил в промпте. Пустые правила — честная фраза, а не молчание."""
    text = (rules or "").strip()
    if not text:
        return (
            "Правила разбора не заданы (файл правил пуст или недоступен). В этом "
            "случае не отклоняй и не начинай переписку: выбирай hold, если не "
            "уверен, и ad_request, только если автор прямо просит размещение "
            "рекламы."
        )
    return "Правила разбора (авторитетны, при конфликте побеждают более поздние):\n\n" + text


def _extract_json(content: str) -> Optional[Dict[str, Any]]:
    """Достать JSON из ответа: модель может завернуть его в markdown."""
    text = (content or "").strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        pass
    match = _JSON_RE.search(text)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def build_system_prompt(rules: str) -> str:
    """Системный промпт судьи: каркас + текст правил из файла."""
    return SYSTEM_TEMPLATE.format(rules_block=_rules_block(rules))


def normalize_verdict(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Привести ответ модели к виду ``{"outcome", "reason", "confidence"}``.

    ``None`` — ответ не разобран (неизвестный исход, нечисловая уверенность).
    Низкая уверенность — не отказ, а ``hold``: спорное решает человек.
    """
    outcome = str(payload.get("outcome") or "").strip().lower()
    if outcome not in OUTCOMES:
        return None
    try:
        confidence = int(payload.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0
    reason = str(payload.get("reason") or "").strip()
    if confidence < MIN_CONFIDENCE:
        outcome = OUTCOME_HOLD
    return {
        "outcome": outcome,
        "reason": reason[:400],
        "confidence": max(0, min(100, confidence)),
    }


async def neural_judge(
    text: str,
    *,
    rules: Optional[str] = None,
    timeout: float = 60.0,
) -> Optional[Dict[str, Any]]:
    """Спросить движок: что делать с предложкой.

    Возвращает ``{"outcome", "reason", "confidence"}`` либо ``None`` — движок не
    ответил или ответ не разобрался (``None`` и «мусор» — разные вещи: первое
    означает «решает человек, разбор повторим»).
    """
    prompt_text = (text or "").strip()[:TEXT_LIMIT]
    if not prompt_text:
        return None

    from modules.ad_network import rules as rules_mod

    effective = rules if rules is not None else rules_mod.render_effective_rules()

    try:
        from modules.classifier import headless

        result = await asyncio.to_thread(
            headless.chat,
            system=build_system_prompt(effective),
            user=prompt_text,
            task=TASK_TEXT,
            posts=1,
            label=LABEL,
        )
    except Exception as e:  # noqa: BLE001 — отказ движка не должен ронять разбор
        logger.warning("ad network judge: движок не ответил (%s) — предложка ждёт", e)
        return None

    if not isinstance(result, dict) or not result.get("ok"):
        logger.info(
            "ad network judge: движок не ответил (%s) — предложка ждёт",
            (result or {}).get("reason") if isinstance(result, dict) else "unknown",
        )
        return None

    payload = _extract_json(str(result.get("content") or ""))
    if payload is None:
        # Ответ без разбора — это наша ошибка промпта или формата, а не «пост
        # непонятный». Без куска ответа найти причину нельзя, поэтому пишем
        # его в лог (обрезанный): по логу видно, где разбор ошибся.
        logger.warning(
            "ad network judge: ответ не разобран (%s) — предложка ждёт",
            str(result.get("content") or "")[:300],
        )
        return None

    verdict = normalize_verdict(payload)
    if verdict is None:
        logger.warning(
            "ad network judge: неизвестный исход %r — предложка ждёт",
            payload.get("outcome"),
        )
        return None
    # Отпечаток правил — чтобы вердикт помнил, по каким правилам он вынесен.
    verdict["rules_version"] = rules_mod.rules_version()
    return verdict


async def judge(
    text: str,
    *,
    rules: Optional[str] = None,
    timeout: float = 60.0,
) -> Optional[Dict[str, Any]]:
    """Судья разбора предложки: алгоритм или нейросеть.

    Кто отвечает — решает ``AD_NETWORK_ENGINE`` (:mod:`modules.ad_network.engine`):

    - ``algo`` (по умолчанию) — алгоритмический судья по файлу сигналов; движок
      не зовётся вообще;
    - ``neural`` — нейросеть по файлу правил (прежнее поведение);
    - ``auto`` — сначала нейросеть, при отказе движка — алгоритм.

    Контракт один: ``{"outcome", "reason", "confidence"}`` либо ``None``
    («вердикта нет — предложка ждёт»).
    """
    from modules.ad_network import engine as engine_mod

    current = engine_mod.engine()
    if current == engine_mod.ENGINE_ALGO:
        from modules.ad_network import algo_judge

        return await algo_judge.judge(text, rules=rules)

    if current == engine_mod.ENGINE_NEURAL:
        return await neural_judge(text, rules=rules, timeout=timeout)

    verdict = await neural_judge(text, rules=rules, timeout=timeout)
    if verdict is not None:
        return verdict
    from modules.ad_network import algo_judge

    logger.warning("ad network judge: движок не ответил — решает алгоритм")
    return await algo_judge.judge(text, rules=rules)


__all__ = (
    "LABEL",
    "MIN_CONFIDENCE",
    "OUTCOMES",
    "OUTCOME_AD_REQUEST",
    "OUTCOME_HOLD",
    "OUTCOME_REGULAR",
    "OUTCOME_TRASH",
    "TASK_TEXT",
    "TEXT_LIMIT",
    "build_system_prompt",
    "judge",
    "neural_judge",
    "normalize_verdict",
)
