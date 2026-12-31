"""DeepSeek-based categoriser for VK community discovery candidates.

Input: snapshot of a VK group (name, description, members_count, recent posts).
Output: `{success, category, confidence, reasoning, is_info_page}` —
serialisable straight into ``community_candidates`` columns.

Designed defensively: any failure (no API key, network/429, malformed JSON,
empty answer) returns ``{success: False, error}`` and never raises. The caller
stores ``ai_category=None`` and lets the moderator pick the category by hand in
the UI.

**Движок — MiniMax** (переключено 23.11 по заказу владельца). Раньше здесь был
DeepSeek: еженедельный recheck платил 2 701 вызов и 2,29 млн prompt-токенов за
один прогон — а классификация и переписывание уже живут на бесплатном free-тире
MiniMax. Дипсик остался **платной страховкой**: если бесплатный движок не
ответил, категоризация всё равно выполняется (задача не должна молча перестать
проверять сеть), и это видно в отчёте прогона — по числу вызовов на каждом
движке.

**Исключение — отказ по ёмкости бокса** (``DISCOVERY_PAID_FALLBACK=auto``,
дефолт с 25.11): если MiniMax не ответил из-за того, что **бокс не дал место**
под CLI (``insufficient_memory`` / ``cli_slot_busy`` / ``oom_killed`` /
``timeout``), платная страховка **не срабатывает**. «Бокс не дал место» — это не
поломка движка; платить за него нечего, а сообщество и без вердикта остаётся
«active» (fail-safe в ``modules/discovery/health_check.py``) и получит вердикт в
следующем срезе. Замер 25.11: 122 платных вызова в сутки именно на этом пути.
Ручки: ``=1`` — прежнее поведение (платим за любой отказ), ``=0`` — не платим
никогда; общая ``CLASSIFIER_PAID_FALLBACK=0`` сильнее обеих.

⚠️ **Цена переключения — время, а не деньги.** Вызов через CLI MiniMax занимает
~10 с против ~1,7 с у Дипсика: еженедельный прогон всех регионов разом
растягивается с 32 минут до нескольких часов и начинает забирать воркер у
утренней волны (ADR-0020, P233). Поэтому recheck разложен по ночам
(``DISCOVERY_RECHECK_SLICES``): каждый регион всё так же проверяется раз в
неделю, но сеть не проверяется вся за одну ночь.

Разбор ответа остался терпимым к обёрткам (```json, текст вокруг): MiniMax Code
не умеет строгий JSON-схемой, поэтому JSON ловится из текста. Терпимость к
СОДЕРЖИМОМУ по-прежнему нулевая — категория вне списка схлопывается в
``other``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from typing import Any, Dict, Iterable, List, Optional

#: Импорт на уровне модуля — не только для красоты: тесты подменяют именно
#: ``ai_categorizer.chat`` (точка подмены одна и общая для обоих движков).
from modules.deepseek_client import chat
from modules.minimax_capacity import CAPACITY_REASONS

logger = logging.getLogger(__name__)

#: Движок категоризации: ``minimax`` (бесплатный free-тир, по умолчанию),
#: ``deepseek`` (платный) или ``zerne`` (локальная ZernoDC). Переопределяется
#: переменной окружения.
ENV_ENGINE = "DISCOVERY_ENGINE"
DEFAULT_ENGINE = "minimax"
#: Платный фолбэк на Дипсик, если бесплатный движок не ответил.
#:
#: Режимы: ``auto`` (дефолт) — на отказ **по ёмкости бокса** платная страховка
#: не срабатывает; ``always`` (``1``) — прежнее поведение, платим за любой
#: отказ; ``never`` (``0``) — не платим никогда.
ENV_PAID_FALLBACK = "DISCOVERY_PAID_FALLBACK"
DEFAULT_PAID_FALLBACK = "auto"

#: Сколько карточек сообществ класть в один вызов движка (партия).
#:
#: ``1`` — прежнее поведение (один вызов на сообщество). Дефолт — 8: ночной
#: срез 25.11 звал движок 129 раз за ночь на 450 минут слота и не влезал в
#: свою трёхчасовую рамку; партия из 8 сообществ укладывает тот же объём в
#: ~16–30 вызовов.
ENV_AI_BATCH_SIZE = "DISCOVERY_AI_BATCH_SIZE"
DEFAULT_AI_BATCH_SIZE = 8
MIN_AI_BATCH_SIZE = 1
MAX_AI_BATCH_SIZE = 20

#: Ошибка «в ответе на партию нет вердикта по этому сообществу».
#:
#: Отдельная от прочих отказов намеренно: она означает, что **движок ответил**,
#: а потерялась часть карточек — такой случай можно и нужно добрать одиночным
#: вызовом. Отказ движка целиком одиночными вызовами перебивать бессмысленно.
BATCH_MISSING_VERDICT_ERROR = "no verdict for this community in the batch answer"

_TEMPERATURE = 0.2  # категоризация — задача с одним «правильным» ответом
_MAX_TOKENS = 300

# Категории, которые модель должна выбирать. Совпадают с beat-schedule и
# Community.category. ``other`` — escape hatch для всего, что не подходит ни
# к одной теме (модератор решит, что с этим делать).
ALLOWED_CATEGORIES: tuple[str, ...] = (
    "admin",
    "novost",
    "reklama",
    "sosed",
    "kultura",
    "sport",
    "detsad",
    # Расширенная областная повестка (community-mode oblast)
    "proisshestviya",
    "molodezh",
    "nauka",
    "promyshlennost",
    "selhoz",
    "zdorovie",
    "zhkh",
    "priroda",
    "union",
    "other",
)


#: Роль и порядок изложения — одинаковые для обоих движков.
_ROLE = (
    "Ты — модератор сети региональных пабликов ВКонтакте. Тебе показывают "
    "VK-сообщество, его кратко надо классифицировать по тематике. "
)

#: Инструкция: список категорий и расшифровки.
_CATEGORY_DEFS = (
    "Выбери одну категорию из этого списка (строго ровно одно слово):\n"
    "  {cats}\n\n"
    "Где:\n"
    "  admin   — официальные органы (администрация района, депутаты, госорганы);\n"
    "  novost  — новостной паблик района/города;\n"
    "  reklama — объявления, барахолка, доска, куплю/продам;\n"
    "  sosed   — соседи, ДТП, происшествия, флуд жителей;\n"
    "  kultura — культура, афиша, дом культуры, библиотеки;\n"
    "  sport   — спорт, фитнес, секции, команды;\n"
    "  detsad  — детский сад, школа, родительские чаты;\n"
    "  union   — союзы, ассоциации, общественные объединения и движения;\n"
    "  other   — ничего из перечисленного не подходит.\n\n"
)

#: Что ещё спросить и в каком виде ответить.
_JSON_SCHEMA = (
    "Также определи: похоже ли это сообщество на ГЛАВНУЮ ИНФО-страницу "
    "района (универсальный паблик, центр коммуникации, обычно тысячи "
    "подписчиков, постит и новости, и объявления). Если да — is_info_page=true.\n\n"
    "Верни ТОЛЬКО валидный JSON-объект, БЕЗ markdown-ограждений, "
    "БЕЗ префикса 'json':\n"
    '{"category": "<one of the list>", "confidence": <0-100 integer>, '
    '"is_info_page": <true|false>, "reasoning": "<одна короткая фраза>"}'
)


def _region_part(region_name: Optional[str]) -> str:
    return (
        f"Регион (район), к которому хотим привязать сообщество: «{region_name}». "
        if region_name
        else ""
    )


def _build_instructions() -> str:
    """Инструкция без данных: список категорий, расшифровки, форма ответа."""
    return _CATEGORY_DEFS.format(cats=", ".join(ALLOWED_CATEGORIES)) + _JSON_SCHEMA


def _build_card(
    *,
    name: str,
    description: Optional[str],
    members_count: Optional[int],
    recent_posts: Iterable[str],
) -> str:
    """Карточка сообщества — данные, без инструкций.

    Отдельной частью нужна для MiniMax: CLI получает системный промт файлом и
    карточку файлом (см. ``_call_minimax``), а Дипсик — один общий промт.
    """
    members_part = f" (~{members_count} подписчиков)" if members_count else ""
    posts_block = "\n".join(
        f"- {p.strip()[:250]}" for p in list(recent_posts)[:10] if (p or "").strip()
    )
    if not posts_block:
        posts_block = "(нет доступных постов для анализа)"
    return (
        f"Сообщество: «{(name or '').strip()}»{members_part}.\n"
        f"Описание: «{(description or '').strip()[:600] or '—'}».\n"
        f"Последние посты:\n{posts_block}\n\n"
    )


def _build_system_prompt(*, region_name: Optional[str] = None) -> str:
    """Системный промт MiniMax: роль + инструкция (без карточки)."""
    return _ROLE + _region_part(region_name) + _build_instructions()


def _build_prompt(
    *,
    name: str,
    description: Optional[str],
    members_count: Optional[int],
    recent_posts: Iterable[str],
    region_name: Optional[str] = None,
) -> str:
    """Полный промт для Дипсика: роль, карточка, инструкция (как раньше)."""
    return (
        _ROLE
        + _region_part(region_name)
        + _build_card(
            name=name,
            description=description,
            members_count=members_count,
            recent_posts=recent_posts,
        )
        + _build_instructions()
    )


def _strip_json_fences(text: str) -> str:
    """Если модель всё-таки обернула JSON в ```json ... ``` — снимем обёртку."""
    t = (text or "").strip()
    if t.startswith("```"):
        # remove leading ``` or ```json
        t = re.sub(r"^```(?:json)?\s*\n?", "", t)
        t = re.sub(r"\n?```\s*$", "", t)
    return t


def _build_batch_card(cards: List[Dict[str, Any]]) -> str:
    """Карточки нескольких сообществ — одним блоком, с номерами.

    Номера нужны для разбора ответа: по ним видно, какому сообществу принадлежит
    вердикт, даже если модель переставила элементы.
    """
    blocks: List[str] = []
    for index, card in enumerate(cards, start=1):
        body = _build_card(
            name=str(card.get("name") or ""),
            description=card.get("description"),
            members_count=card.get("members_count"),
            recent_posts=list(card.get("recent_posts") or []),
        )
        blocks.append("=== Сообщество #%d ===\n%s" % (index, body))
    return "\n".join(blocks)


def _build_batch_system_prompt(*, region_name: Optional[str] = None) -> str:
    """Системный промт партии: роль, список категорий, форма ответа."""
    return (
        _ROLE
        + _region_part(region_name)
        + _build_instructions()
        + "Тебе даны несколько карточек сообществ. Верни вердикт **по каждой** "
        "карточке, в том же порядке, в виде JSON-объекта:\n"
        '{"results": [{"id": 1, "category": "<one of the list>", '
        '"confidence": <0-100 integer>, "is_info_page": <true|false>, '
        '"reasoning": "<одна короткая фраза>"}, ...]}\n'
        "Поле id — номер карточки из её заголовка. Вердиктов должно быть "
        "столько же, сколько карточек.\n"
    )


def _build_batch_prompt(
    cards: List[Dict[str, Any]],
    *,
    region_name: Optional[str] = None,
) -> str:
    """Полный промт партии для Дипсика: роль, карточки, инструкция."""
    return (
        _ROLE
        + _region_part(region_name)
        + _build_batch_card(cards)
        + _build_batch_system_prompt(region_name=region_name)
    )


def _parse_batch_response(content: str, count: int) -> List[Optional[Dict[str, Any]]]:
    """Разобрать ответ партии: вердикт на каждое сообщество.

    Возвращает список длиной ``count``; ``None`` на месте сообщества, вердикт
    которого не нашёлся (или не распарсился). Терпимость здесь важнее строгости:
    потерянный вердикт — это «сообщество без категории», а не падение среза.
    """
    out: List[Optional[Dict[str, Any]]] = [None] * max(0, int(count))
    if not out:
        return out

    stripped = _strip_json_fences(content)
    payload: Any = None
    try:
        payload = json.loads(stripped)
    except (json.JSONDecodeError, TypeError):
        match = re.search(r"\{.*\}", stripped, re.DOTALL)
        if match:
            try:
                payload = json.loads(match.group(0))
            except json.JSONDecodeError:
                payload = None

    items: List[Any] = []
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        for key in ("results", "verdicts", "items", "communities"):
            value = payload.get(key)
            if isinstance(value, list):
                items = value
                break

    for position, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        raw_id = item.get("id")
        try:
            index = int(raw_id) - 1
        except (TypeError, ValueError):
            index = position
        if 0 <= index < len(out) and out[index] is None:
            out[index] = item
    return out


def _parse_response(content: str) -> Optional[Dict[str, Any]]:
    """Robust JSON parsing — иногда LLM возвращает с лишним текстом до/после.

    Если сразу не парсится, пытаемся вытащить первое ``{ ... }``.
    """
    stripped = _strip_json_fences(content)
    try:
        return json.loads(stripped)
    except (json.JSONDecodeError, TypeError):
        pass
    match = re.search(r"\{.*\}", stripped, re.DOTALL)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return None


def _normalise(parsed: Dict[str, Any]) -> Dict[str, Any]:
    """Clamp/sanitize модельный ответ. Возвращает то, что пойдёт в БД."""
    cat = str(parsed.get("category") or "").strip().lower()
    if cat not in ALLOWED_CATEGORIES:
        cat = "other"
    try:
        confidence = int(parsed.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0
    confidence = max(0, min(100, confidence))
    is_info = bool(parsed.get("is_info_page"))
    reasoning = str(parsed.get("reasoning") or "").strip()[:400] or None
    return {
        "category": cat,
        "confidence": confidence,
        "is_info_page": is_info,
        "reasoning": reasoning,
    }


def _engine_name() -> str:
    """Какой движок звать: ``minimax`` (по умолчанию) или ``deepseek``."""
    name = (os.getenv(ENV_ENGINE) or DEFAULT_ENGINE).strip().lower()
    return name or DEFAULT_ENGINE


def ai_batch_size() -> int:
    """Сколько сообществ класть в один вызов движка.

    ``DISCOVERY_AI_BATCH_SIZE`` (по умолчанию 8). Значение 1 возвращает прежнее
    поведение — один вызов на сообщество; это и откат без деплоя.
    """
    raw = (os.getenv(ENV_AI_BATCH_SIZE) or "").strip()
    if not raw:
        return DEFAULT_AI_BATCH_SIZE
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_AI_BATCH_SIZE
    return max(MIN_AI_BATCH_SIZE, min(MAX_AI_BATCH_SIZE, value))


def _paid_fallback_mode() -> str:
    """Режим платной страховки подбора: ``auto`` | ``always`` | ``never``.

    - ``auto`` (дефолт) — платная страховка **не срабатывает** на отказы по
      ёмкости бокса (:data:`modules.minimax_capacity.CAPACITY_REASONS`): «бокс не
      дал место под CLI» — это не поломка движка, и платить за него нечего.
      Сообщество остаётся «active», вердикт придёт в следующем срезе;
    - ``always`` (``1``) — прежнее поведение: любой отказ MiniMax закрывается
      платным Дипсиком;
    - ``never`` (``0``) — не платим никогда.
    """
    raw = (os.getenv(ENV_PAID_FALLBACK) or DEFAULT_PAID_FALLBACK).strip().lower()
    if raw in ("0", "false", "no", "off", "never"):
        return "never"
    if raw in ("1", "true", "yes", "on", "always"):
        return "always"
    return "auto"


def _paid_fallback_enabled() -> bool:
    """Разрешён ли платный фолбэк на Дипсик, если бесплатный движок не ответил."""
    return _paid_fallback_mode() != "never"


def _global_paid_fallback_enabled() -> bool:
    """Общая ручка проекта ``CLASSIFIER_PAID_FALLBACK`` — сильнее ручки потока.

    «Платить нельзя вообще» значит «вообще»: ручка потока (``DISCOVERY_PAID_FALLBACK``)
    может запретить платить, но не может разрешить платить, когда счёт закрыт.
    """
    from config.opencode import paid_fallback_enabled

    return paid_fallback_enabled()


async def _apply_paid_fallback(
    result: Dict[str, Any],
    engine: str,
    prompt: str,
) -> tuple[Dict[str, Any], str]:
    """Решение по платной страховке: платить за отказ или нет.

    Возвращает ``(ответ, движок)``. Ответ без вердикта помечается причиной
    отказа — её потом видит и лог, и отчёт прогона.

    **Одно решение на одиночный вызов и на партию:** иначе партия сообществ
    платила бы там, где одиночный вызов не платит (или наоборот) — расхождение
    в правиле денег выглядит как «иногда платим, иногда нет».
    """
    if result.get("ok") or engine == "deepseek":
        return result, engine

    reason = str(result.get("reason") or "unknown")
    detail = str(result.get("detail") or "")[:160]
    mode = _paid_fallback_mode()

    if not _global_paid_fallback_enabled():
        logger.warning(
            "discovery: %s не ответил (%s%s) — платная страховка выключена "
            "(CLASSIFIER_PAID_FALLBACK), вердикта нет",
            engine,
            reason,
            (" %s" % detail) if detail else "",
        )
        return {"ok": False, "reason": reason}, engine

    if mode == "never":
        logger.warning(
            "discovery: %s не ответил (%s%s) — этот поток не платит, вердикта нет",
            engine,
            reason,
            (" %s" % detail) if detail else "",
        )
        return {"ok": False, "reason": reason}, engine

    if mode == "auto" and reason in CAPACITY_REASONS:
        logger.warning(
            "discovery: %s не ответил (%s%s) — отказ по ёмкости бокса, "
            "платная страховка пропущена, вердикта нет",
            engine,
            reason,
            (" %s" % detail) if detail else "",
        )
        return {"ok": False, "reason": reason}, engine

    logger.warning(
        "discovery: %s не ответил (%s%s) — закрываем платным Дипсиком",
        engine,
        reason,
        (" %s" % detail) if detail else "",
    )
    paid = await asyncio.to_thread(_call_engine, "deepseek", prompt)
    return paid, "deepseek"


def _call_minimax(
    prompt: str,
    *,
    system: str = "",
    card: str = "",
    task: str = "",
) -> Dict[str, Any]:
    """Вызов MiniMax Code (free-тир). Контракт тот же, что у Дипсика.

    ⚠️ **Системный промт обязателен.** CLI MiniMax отказывается работать с
    пустым файлом промта («--system-prompt-file ... is empty») — и это выглядит
    как поломка движка, а не как ошибка вызывающего. 24.11 это стоило 385
    отказов и отката всего ночного среза discovery на платный Дипсик: путь
    «discovery на MiniMax» не отработал ни разу с переключения 23.11.

    Файлы для CLI: системный промт — инструкция, вложение — карточка
    сообщества (её же ждёт задание ``TASK_TEXT_DISCOVERY``).

    ``task`` — своё задание для CLI (партия сообществ ждёт другое: см.
    ``TASK_TEXT_DISCOVERY_BATCH``).
    """
    from modules.minimax_engine import chat as _minimax_chat

    # ``label`` задаёт и метку в журнале расхода, и текст задания для CLI
    # (у discovery он свой — см. ``TASK_BY_LABEL`` в minimax_engine).
    return _minimax_chat(
        system=system,
        user=card or prompt,
        label="discovery",
        task=task,
    )


def _call_deepseek(prompt: str, *, max_tokens: Optional[int] = None) -> Dict[str, Any]:
    """Вызов платного Дипсика (страховка и режим ``DISCOVERY_ENGINE=deepseek``)."""
    return chat(
        user=prompt,
        temperature=_TEMPERATURE,
        max_tokens=int(max_tokens or _MAX_TOKENS),
        json_object=True,
        label="discovery",
    )


def _call_engine(
    engine: str,
    prompt: str,
    *,
    system: str = "",
    card: str = "",
    task: str = "",
    max_tokens: Optional[int] = None,
) -> Dict[str, Any]:
    if engine == "minimax":
        return _call_minimax(prompt, system=system, card=card, task=task)
    if engine == "deepseek":
        if max_tokens:
            return _call_deepseek(prompt, max_tokens=max_tokens)
        return _call_deepseek(prompt)
    raise RuntimeError("неизвестный движок категоризации: %s" % engine)


def _categorize_with_zerne(
    *,
    name: str,
    description: Optional[str] = None,
    members_count: Optional[int] = None,
    recent_posts: Optional[List[str]] = None,
    region_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Локальная ZernoDC: категория сообщества без внешнего движка."""
    from modules.classifier.zerne import discovery as zerne_discovery

    net = zerne_discovery.load_cached()
    if net is None:
        return {"success": False, "error": "zerne model not loaded", "engine": "zerne"}
    text = zerne_discovery.build_text(name, description, recent_posts)
    try:
        result = net.assess(text, {"region": region_name or "", "owner": "", "lip": ""})
    except Exception as exc:  # noqa: BLE001 — движок не точка отказа
        return {
            "success": False,
            "error": "zerne: %s: %s" % (type(exc).__name__, exc),
            "engine": "zerne",
        }
    category = str(result.get("category") or "other").strip().lower()
    if category not in ALLOWED_CATEGORIES:
        category = "other"
    confidence = int(round(float(result.get("confidence") or 0.0)))
    confidence = max(0, min(100, confidence))
    return {
        "success": True,
        "category": category,
        "confidence": confidence,
        "is_info_page": False,
        "reasoning": str(result.get("reasoning") or ""),
        "model": zerne_discovery.MODEL_NAME,
        "engine": "zerne",
        "tokens_prompt": 0,
        "tokens_completion": 0,
    }


async def categorize_candidate(
    *,
    name: str,
    description: Optional[str] = None,
    members_count: Optional[int] = None,
    recent_posts: Optional[List[str]] = None,
    region_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Categorise via the configured engine. Always returns a dict — never raises.

    Success: ``{success: True, category, confidence, is_info_page, reasoning,
              model, engine}``.
    Failure: ``{success: False, error, engine}``.
    """
    if not (name or "").strip():
        return {"success": False, "error": "name is empty"}

    engine = _engine_name()
    if engine == "zerne":
        return _categorize_with_zerne(
            name=name,
            description=description,
            members_count=members_count,
            recent_posts=recent_posts,
            region_name=region_name,
        )

    prompt = _build_prompt(
        name=name,
        description=description,
        members_count=members_count,
        recent_posts=recent_posts or [],
        region_name=region_name,
    )
    # MiniMax получает инструкцию и карточку по отдельности: системный промт
    # файлом, карточка — вложением (см. ``_call_minimax``).
    system_prompt = _build_system_prompt(region_name=region_name)
    card = _build_card(
        name=name,
        description=description,
        members_count=members_count,
        recent_posts=recent_posts or [],
    )

    # Движки синхронные (urllib / CLI) — уводим в поток, чтобы не блокировать
    # event loop.
    try:
        result = await asyncio.to_thread(
            _call_engine, engine, prompt, system=system_prompt, card=card
        )
    except RuntimeError as exc:
        return {"success": False, "error": str(exc), "engine": engine}

    if not result.get("ok") and engine != "deepseek":
        result, engine = await _apply_paid_fallback(result, engine, prompt)

    if not result.get("ok"):
        reason = str(result.get("reason") or "unknown")
        detail = result.get("detail")
        logger.warning(
            "%s categorize failed: %s%s", engine, reason, f" ({detail})" if detail else ""
        )
        error = "DEEPSEEK_API_KEY is not configured" if reason == "no_api_key" else reason
        return {"success": False, "error": error, "engine": engine}

    content = str(result.get("content") or "")
    parsed = _parse_response(content)
    if parsed is None:
        return {
            "success": False,
            "error": "AI response is not valid JSON",
            "raw": content[:300],
            "engine": engine,
        }

    out = _normalise(parsed)
    out["success"] = True
    out["engine"] = engine
    # Имя модели — фактическое из ответа клиента, а не константа модуля: оно
    # ложится в БД рядом с вердиктом, и «какой моделью размечено» должно быть
    # правдой, даже если DEEPSEEK_MODEL переопределён через env.
    out["model"] = str(result.get("model") or "")
    out["tokens_prompt"], out["tokens_completion"] = usage_tokens(result)
    return out


async def categorize_candidates_bulk(
    cards: List[Dict[str, Any]],
    *,
    region_name: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Категоризировать несколько сообществ **одним** вызовом движка.

    **Зачем.** Ночной срез звал движок по одному разу на сообщество: 129 вызовов
    за ночь 25.11, из них 7 успешных, а слот-время — 450 минут. При медиане
    успешного вызова ~2 минуты срез не влезал в собственную трёхчасовую рамку
    (``time_limit=3*3600``) и умирал без отчёта. Партия кладёт N карточек в один
    вызов: вызовов становится в N раз меньше, и вердиктов — по-прежнему по
    одному на сообщество.

    Возвращает список **той же длины**, что и ``cards``: на каждое сообщество
    либо вердикт (``success: True``), либо отказ (``success: False`` с
    ``error``). Пропусков быть не может — иначе вызывающий не поймёт, кому
    принадлежит вердикт.

    Платная страховка решается **одним** правилом с одиночным вызовом (см.
    :func:`_apply_paid_fallback`): отказ по ёмкости бокса не оплачивается.
    """
    count = len(cards)
    if count == 0:
        return []

    results: List[Optional[Dict[str, Any]]] = [None] * count
    live: List[int] = []
    for index, card in enumerate(cards):
        if not str((card or {}).get("name") or "").strip():
            results[index] = {"success": False, "error": "name is empty"}
        else:
            live.append(index)
    if not live:
        return [item or {"success": False, "error": "name is empty"} for item in results]

    batch = [cards[index] for index in live]
    engine = _engine_name()
    if engine == "zerne":
        out: List[Dict[str, Any]] = []
        for card in cards:
            item = card or {}
            if not str(item.get("name") or "").strip():
                out.append({"success": False, "error": "name is empty", "engine": "zerne"})
                continue
            out.append(
                _categorize_with_zerne(
                    name=str(item.get("name") or ""),
                    description=item.get("description"),
                    members_count=item.get("members_count"),
                    recent_posts=list(item.get("recent_posts") or []),
                    region_name=region_name,
                )
            )
        return out
    prompt = _build_batch_prompt(batch, region_name=region_name)
    system_prompt = _build_batch_system_prompt(region_name=region_name)
    card_text = _build_batch_card(batch)

    # Импорт внутри функции — как и в ``_call_minimax``: движок тянет за собой
    # контур Кармана, и модуль не должен требовать его при импорте.
    from modules.minimax_engine import TASK_TEXT_DISCOVERY_BATCH

    try:
        result = await asyncio.to_thread(
            _call_engine,
            engine,
            prompt,
            system=system_prompt,
            card=card_text,
            task=TASK_TEXT_DISCOVERY_BATCH,
            # Дипсику нужен потолок ответа на **все** вердикты: 300 токенов на
            # карточку не хватит на партию из 8 сообществ.
            max_tokens=_MAX_TOKENS * len(batch),
        )
    except RuntimeError as exc:
        message = str(exc)
        return [item or {"success": False, "error": message, "engine": engine} for item in results]

    if not result.get("ok"):
        result, engine = await _apply_paid_fallback(result, engine, prompt)
        if not result.get("ok"):
            reason = str(result.get("reason") or "unknown")
            detail = result.get("detail")
            logger.warning(
                "discovery: партия из %d сообществ не получила вердикта (%s%s)",
                len(batch),
                reason,
                (" %s" % detail) if detail else "",
            )
            for index in live:
                results[index] = {"success": False, "error": reason, "engine": engine}
            return [
                item or {"success": False, "error": reason, "engine": engine} for item in results
            ]

    content = str(result.get("content") or "")
    parsed = _parse_batch_response(content, len(batch))
    model = str(result.get("model") or "")
    tokens_prompt, tokens_completion = usage_tokens(result)
    # Токены партии делим между её вердиктами: иначе отчёт сложил бы **весь**
    # расход партии в каждый вердикт и показал расход в N раз больше правды
    # (замер 25.11: 8 карточек на вызов ⇒ отчёт «стоил» в 8 раз дороже).
    # Точность деления — до N токенов на партию, что на фоне тысяч не видно.
    count = len(batch)
    share_prompt = (tokens_prompt // count) if tokens_prompt is not None else None
    share_completion = (tokens_completion // count) if tokens_completion is not None else None

    missing = 0
    for position, item in enumerate(parsed):
        if not item:
            missing += 1
            results[live[position]] = {
                "success": False,
                "error": BATCH_MISSING_VERDICT_ERROR,
                "engine": engine,
            }
            continue
        verdict = _normalise(item)
        verdict["success"] = True
        verdict["engine"] = engine
        verdict["model"] = model
        verdict["tokens_prompt"] = share_prompt
        verdict["tokens_completion"] = share_completion
        results[live[position]] = verdict

    if missing:
        # Ответ пришёл, но вердиктов не хватает: это разбор ответа, а не отказ
        # движка — вердикты недостающих сообществ можно добрать одиночными
        # вызовами (вызывающий решает это сам).
        logger.warning(
            "discovery: в ответе на партию из %d сообществ не хватает %d вердиктов",
            len(batch),
            missing,
        )

    return [item or {"success": False, "error": "no verdict", "engine": engine} for item in results]


def usage_tokens(result: Dict[str, Any]) -> tuple[Optional[int], Optional[int]]:
    """``(prompt_tokens, completion_tokens)`` из ответа клиента.

    Провайдер вправе не вернуть счётчики, и тогда честное значение — ``None``,
    а не ``0``: «нечем померить» не должно выглядеть как «вызов стоил ноль».
    Иначе сумма расхода по прогону тихо занижается, и решение «включать ли
    авто-подбор» принимается по неверной цене (P001).

    Имена полей у движков разные: Дипсик — ``prompt_tokens``/``completion_tokens``,
    MiniMax Code — ``inputTokens``/``outputTokens``. Здесь берётся любое из
    известных начертаний: «движок сменился» не должно обнулять учёт расхода.

    Отдельной функцией потому, что ``usage`` кладёт в результат клиент, а
    разбирают его два независимых потребителя (отбор кандидатов и recheck).
    """
    usage = result.get("usage")
    if not isinstance(usage, dict):
        return None, None
    return (
        _usage_int(usage, "prompt_tokens", "inputTokens"),
        _usage_int(usage, "completion_tokens", "outputTokens"),
    )


def _usage_int(usage: Dict[str, Any], *names: str) -> Optional[int]:
    """Первое из известных начертаний поля, которое есть и число."""
    for name in names:
        value = usage.get(name)
        if isinstance(value, (int, float)):
            return int(value)
    return None


def sum_ai_tokens(results: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """Сумма токенов по набору результатов + признак полноты замера.

    ``tokens_measured`` отвечает на вопрос, который сумма сама не скажет: «это
    весь расход или нижняя оценка». Частичный замер (провайдер не вернул
    ``usage`` хотя бы по части вызовов) — это не ноль и не полная сумма, а
    третье состояние; без флага его приходится угадывать по отчёту.

    Провал вызова тоже попадает в ``tokens_unmeasured_calls``: неизвестно, был
    ли он оплачен провайдером (сеть оборвалась после отправки — не наш расход,
    но и не наш ноль).
    """
    prompt = 0
    completion = 0
    missing = 0
    for item in results:
        p = item.get("tokens_prompt")
        c = item.get("tokens_completion")
        if isinstance(p, (int, float)) and isinstance(c, (int, float)):
            prompt += int(p)
            completion += int(c)
        else:
            missing += 1
    return {
        "tokens_prompt": prompt,
        "tokens_completion": completion,
        "tokens_measured": missing == 0,
        "tokens_unmeasured_calls": missing,
    }
