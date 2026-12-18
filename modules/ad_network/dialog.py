"""Переписка с автором рекламной заявки (промт КАРМАНА #282).

**Зачем.** Рекламная заявка не публикуется сразу: агент сначала выясняет, готов
ли автор оплатить размещение именно этого поста. То есть агент **сам общается с
живым человеком от имени сообщества** — и потому рамки заданы жёстко.

**Цены берутся только из лендинга.** ``config/ad_landing.py`` — единственное
место, где живут цены, скидки и контакты. Текст переписки собирается из него
(через ``modules.ad_cabinet.pricing.quote_for_client`` — единственная точка,
где к тарифу применяются скидки клиента и пол). Никакой цены «от себя» в
переписке быть не может: если число не взято из прайса, оно не попадёт в текст.

**Чего агент не обещает.** Рамки — в файле правил (``rules/ad_network.md``,
раздел «Переписка»), а не в коде: их правка не должна требовать релиза. Ответ
агента — JSON ``{"decision": "pays|declines|continue", "reply": "..."}``.
``continue`` означает «ответили, но решение не принято» — агент ждёт следующего
сообщения и **ничего не выдумывает**.

**Отказ движка — это не отказ автору.** Если модель не ответила, агент молчит:
выдуманный ответ живому человеку хуже, чем пауза.

**Если VK не даёт сообществу написать первым** (ошибка 901 — правило VK),
автоматическая переписка невозможна: заявка уходит человеку с deeplink на
личный диалог. Это не «сломанная фича», а честная граница: обещать автору
ответ от имени Валентина Савиных через API нельзя.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select

from database.models import AdNetworkDialogMessage, AdRequest

logger = logging.getLogger(__name__)

#: Состояния разбора заявки (колонка ``ad_requests.ad_network_state``).
STATE_PENDING = "pending"
STATE_DIALOGUE = "dialogue"
STATE_PAYS = "pays"
STATE_DECLINES = "declines"

#: Решения агента по ответу автора.
DECISION_PAYS = "pays"
DECISION_DECLINES = "declines"
DECISION_CONTINUE = "continue"

#: Метка потока для панели расхода.
LABEL = "ad_network_dialog"

#: Сколько последних сообщений диалога читаем из VK.
HISTORY_COUNT = 30

#: Сколько символов ответа автора отдаём агенту.
TEXT_LIMIT = 1200

_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)

SYSTEM_TEMPLATE = """Ты — администратор рекламной сети «Сарафан» (районные сообщества ВКонтакте).
Ты ведёшь переписку с автором, который предложил свой пост как рекламу.

{rules_block}

Прайс (актуальные цены, других нет):
{price_block}

ЧТО ТЫ ДЕЛАЕШЬ. Ты отвечаешь автору от имени сообщества:
- отвечаешь на вопросы о размещении, тарифах и оплате;
- называешь цены из прайса выше и только их;
- даёшь ссылку на услуги, если она указана;
- выясняешь, готов ли автор ОПЛАТИТЬ размещение именно этого поста.

ЧЕГО ТЫ НЕ ДЕЛАЕШЬ:
- не обещаешь публикацию до оплаты, не обещаешь срок выхода и скидки, которых нет в прайсе;
- не пишешь от имени человека (владельца) — ты администратор сообщества;
- не выдумываешь факты о районе и не рассказываешь о размещении в других сообществах, кроме прайса.

ТОН: вежливо, коротко, по-делу. Без эмодзи и без восторгов.

Отвечай СТРОГО JSON, без markdown:
{{"decision": "pays|declines|continue", "reply": "текст ответа автору"}}

- "pays" — автор явно согласился оплатить размещение этого поста (назвал сообщество/готов платить);
- "declines" — автор отказался, не готов платить, просит бесплатно, или это вообще не реклама;
- "continue" — автор задал вопрос или ответ неясен: ответь в "reply" и жди дальше.
"""


def _extract_json(content: str) -> Optional[Dict[str, Any]]:
    """Достать JSON из ответа модели (она может завернуть его в markdown)."""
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


def price_block(client_id: Optional[int] = None, *, n: int = 1) -> str:
    """Текстовый блок с ценами — только из лендинга.

    Собирается из ``config.ad_landing`` (единственное место с ценами) и скидок
    клиента. Ни одна цифра здесь не написана текстом.
    """
    from config.ad_landing import (
        DISCOUNT_MONTH_CAP_PCT,
        DISCOUNT_STEP_PCT,
        DISCOUNT_STEP_POSTS,
        PACKAGES,
        PIN_PRICE_RUB,
        PRICE_FLOOR_RUB,
        PRICE_SINGLE_RUB,
        REGULAR_PCT,
        UNLIMITED_PRICE_RUB,
        quote_price,
    )

    q = quote_price(max(1, int(n)))
    lines = [
        f"- Один пост в одном районном сообществе: {PRICE_SINGLE_RUB} ₽.",
        f"- Минимальная цена одного размещения: {PRICE_FLOOR_RUB} ₽ (ниже не опускаемся).",
        f"- Закреп поста на сутки: +{PIN_PRICE_RUB} ₽.",
        f"- Безлимит на 30 дней (все сообщества сети): {UNLIMITED_PRICE_RUB} ₽.",
    ]
    for pkg in PACKAGES:
        covers = pkg.get("covers")
        where = "вся сеть" if covers is None else f"{covers} сообществ"
        lines.append(f"- Пакет «{pkg.get('title')}» ({where}): {pkg.get('price')} ₽.")
    lines.append(
        f"- Накопительная скидка: за каждые {DISCOUNT_STEP_POSTS} оплаченных поста "
        f"минус {DISCOUNT_STEP_PCT} %, максимум {DISCOUNT_MONTH_CAP_PCT} %."
    )
    lines.append(f"- Постоянным клиентам — ещё минус {REGULAR_PCT} %.")
    if client_id is not None:
        lines.append(
            f"- Для этого клиента скидка сейчас: {q.get('price')} ₽ за {q.get('n')} размещение."
        )
    return "\n".join(lines)


def services_link() -> str:
    """Ссылка на страницу услуг (из лендинга, не из кода)."""
    try:
        from modules.max_notifier import services_url

        return services_url()
    except Exception:  # pragma: no cover — ссылка необязательна
        return ""


def build_offer_text(
    request: AdRequest,
    *,
    n: int = 1,
    client_id: Optional[int] = None,
) -> str:
    """Первое сообщение автору: условия, цены из прайса, ссылка на услуги, вопрос.

    Тон и рамки — из файла правил; числа — из лендинга. Текст собирается здесь,
    а не «пишется текстом» в промпте: цена, названная автору, должна быть той
    же, что в прайсе и в счёте.
    """
    name = (request.author_name or "").strip()
    greeting = f"{name}, " if name else ""
    lines = [
        f"{greeting}спасибо, что предложили свой пост в наше сообщество.",
        "",
        "Мы размещаем рекламу в районных сообществах сети «Сарафан». Условия:",
        price_block(client_id, n=n),
    ]
    link = services_link()
    if link:
        lines.append(f"Услуги и прайс: {link}")
    lines.append("")
    lines.append(
        "Готовы ли вы оплатить размещение именно этого поста? Скажите, в каком "
        "сообществе и когда размещать — оформим."
    )
    return "\n".join(lines).strip()


async def log_message(
    session, request_id: int, direction: str, body: str, *, vk_message_id: Optional[int] = None
) -> AdNetworkDialogMessage:
    """Записать сообщение диалога (видно по заявке)."""
    row = AdNetworkDialogMessage(
        ad_request_id=int(request_id),
        direction=direction,
        body=(body or "")[:4000],
        vk_message_id=vk_message_id,
        created_at=datetime.utcnow(),
    )
    session.add(row)
    return row


async def dialog_messages(session, request_id: int) -> List[Dict[str, Any]]:
    """История диалога по заявке (старые → новые)."""
    rows = (
        (
            await session.execute(
                select(AdNetworkDialogMessage)
                .where(AdNetworkDialogMessage.ad_request_id == int(request_id))
                .order_by(AdNetworkDialogMessage.id.asc())
            )
        )
        .scalars()
        .all()
    )
    return [r.to_dict() for r in rows]


async def start_dialogue(
    session,
    request: AdRequest,
    *,
    client_id: Optional[int] = None,
    send=None,
    n: int = 1,
) -> Dict[str, Any]:
    """Начать переписку: отправить автору оффер с ценами из прайса.

    ``send`` — подставной отправитель для тестов; по умолчанию используется
    общий путь отправки кабинета (``modules.ad_cabinet.send_reply``), который
    умеет и precheck ``can_message``, и откат на deeplink личного диалога.

    Возвращает ``{"ok": bool, "state": str, "reason": str|None, ...}``.
    """
    text = build_offer_text(request, n=n, client_id=client_id)

    # Авто-приветствие кабинета уже поздоровалось с автором (оно отдельное и
    # включается владельцем). Второе сообщение подряд тому же человеку — мусор
    # для него и для нас: переписку продолжаем, но оффер уходит в ответ на его
    # первое сообщение, а не «вторым ухом».
    if getattr(request, "greeting_sent_at", None) is not None:
        request.ad_network_state = STATE_DIALOGUE
        await session.commit()
        return {"ok": True, "state": STATE_DIALOGUE, "skipped": "already_greeted"}

    if send is None:
        from modules.ad_cabinet.send_reply import send_reply_to_author

        result = await send_reply_to_author(session, request, message=text)
    else:
        result = await send(
            int(request.community_vk_id),
            int(request.peer_id or 0),
            text,
        )

    if isinstance(result, dict) and result.get("success"):
        await log_message(
            session,
            request.id,
            "out",
            text,
            vk_message_id=result.get("vk_message_id"),
        )
        request.ad_network_state = STATE_DIALOGUE
        request.status = "contacted"
        request.contacted_at = datetime.utcnow()
        await session.commit()
        return {"ok": True, "state": STATE_DIALOGUE, "text": text, "reply": result}

    # VK не дал написать первым (901) или автор-группа: переписку в одиночку
    # не продолжить — отдаём человеку.
    request.ad_network_state = STATE_PENDING
    await session.commit()
    reason = "author_is_group" if request.author_is_group else "cannot_write_first"
    deeplink = result.get("personal_deeplink") if isinstance(result, dict) else None
    return {"ok": False, "state": STATE_PENDING, "reason": reason, "deeplink": deeplink}


async def fetch_author_messages(
    request: AdRequest, *, fetch_history=None, count: int = HISTORY_COUNT
) -> List[Dict[str, Any]]:
    """Прочитать историю переписки с автором из VK.

    ``fetch_history`` — подставной читатель для тестов; по умолчанию —
    ``VKDialogsChecker.fetch_history`` (community-токен приоритетно). Возвращает
    сообщения в порядке «старые → новые». Пустой список — не ошибка.
    """
    if not request.peer_id:
        return []
    if fetch_history is None:
        from modules.notifications.vk_dialogs_checker import VKDialogsChecker
        from modules.vk_token_router import load_vk_routing

        user_token, community_tokens = await load_vk_routing()
        if not user_token:
            return []
        checker = VKDialogsChecker(user_token, community_tokens=community_tokens)

        def _default(group_id: int, peer_id: int, cnt: int):
            return checker.fetch_history(group_id, peer_id, cnt)

        fetch_history = _default

    try:
        messages = await asyncio.to_thread(
            fetch_history, int(request.community_vk_id), int(request.peer_id), int(count)
        )
    except Exception as e:  # noqa: BLE001 — флап VK не должен ронять разбор
        logger.warning("ad network dialog: не прочитали историю (%s)", e)
        return []
    return list(messages or [])


def _message_key(msg: Dict[str, Any]) -> Tuple[str, str]:
    """Ключ сообщения для дедупа (направление + текст).

    Дедуп идёт по паре «направление + текст»: дата из VK в историю диалога не
    пишется, а два одинаковых сообщения подряд — это всё равно одно и то же
    сообщение для разговора.
    """
    return (
        "out" if msg.get("out") else "in",
        str(msg.get("text") or msg.get("body") or "").strip()[:200],
    )


def _stored_key(row: Dict[str, Any]) -> Tuple[str, str]:
    """Ключ уже сохранённого сообщения (у нас в истории поля свои)."""
    return (
        str(row.get("direction") or "in"),
        str(row.get("body") or "").strip()[:200],
    )


async def sync_incoming(
    session,
    request: AdRequest,
    messages: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Записать новые входящие сообщения автора в историю диалога."""
    known = {
        _stored_key(m)
        for m in await dialog_messages(session, request.id)
        if m.get("direction") == "in"
    }
    fresh: List[Dict[str, Any]] = []
    for msg in messages:
        if msg.get("out"):
            continue
        body = str(msg.get("text") or "").strip()
        if not body:
            continue
        key = _message_key(msg)
        if key in known:
            continue
        known.add(key)
        fresh.append(msg)
        await log_message(session, request.id, "in", body)
    if fresh:
        await session.commit()
    return fresh


async def neural_decide_reply(
    text: str,
    *,
    rules: Optional[str] = None,
    client_id: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Спросить агента-нейросеть: что ответить автору и каков вывод.

    Возвращает ``{"decision": "pays|declines|continue", "reply": str}`` либо
    ``None`` — движок не ответил (тогда агент молчит и ждёт).
    """
    body = (text or "").strip()[:TEXT_LIMIT]
    if not body:
        return None

    from modules.ad_network import rules as rules_mod

    effective = rules if rules is not None else rules_mod.render_effective_rules()
    system = SYSTEM_TEMPLATE.format(
        rules_block=effective
        or "Правила разбора недоступны — отвечай коротко и осторожно, без обещаний.",
        price_block=price_block(client_id),
    )

    try:
        from modules.classifier import headless

        result = await asyncio.to_thread(
            headless.chat,
            system=system,
            user=body,
            task=(
                "Ответь автору рекламной заявки в JSON по схеме из системного промпта: "
                "decision (pays|declines|continue) и reply."
            ),
            posts=1,
            label=LABEL,
        )
    except Exception as e:  # noqa: BLE001 — отказ движка не должен ронять разбор
        logger.warning("ad network dialog: движок не ответил (%s)", e)
        return None

    if not isinstance(result, dict) or not result.get("ok"):
        logger.info("ad network dialog: движок не ответил — ждём")
        return None

    payload = _extract_json(str(result.get("content") or ""))
    if payload is None:
        logger.warning(
            "ad network dialog: ответ не разобран (%s) — ждём",
            str(result.get("content") or "")[:300],
        )
        return None

    decision = str(payload.get("decision") or "").strip().lower()
    if decision not in (DECISION_PAYS, DECISION_DECLINES, DECISION_CONTINUE):
        logger.warning("ad network dialog: неизвестное решение %r — ждём", decision)
        return None
    reply = str(payload.get("reply") or "").strip()[:1500]
    return {"decision": decision, "reply": reply}


def _sent_ok(result: Any) -> bool:
    """Успешна ли отправка. Пути отправки разные, признак успеха тоже разный."""
    if not isinstance(result, dict):
        return bool(result)
    return bool(result.get("success") or result.get("ok"))


async def decide_reply(
    text: str,
    *,
    rules: Optional[str] = None,
    client_id: Optional[int] = None,
    community_name: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Что ответить автору и каков вывод: алгоритм или нейросеть.

    Кто отвечает — решает ``AD_NETWORK_ENGINE`` (:mod:`modules.ad_network.engine`):
    ``algo`` (по умолчанию) — алгоритм по сигналам из файла, ``neural`` —
    нейросеть по файлу правил, ``auto`` — сначала нейросеть, при отказе — алгоритм.

    Контракт один: ``{"decision": "pays|declines|continue", "reply": str}`` либо
    ``None`` («движок не ответил — молчим и ждём»).
    """
    from modules.ad_network import engine as engine_mod

    current = engine_mod.engine()
    if current == engine_mod.ENGINE_ALGO:
        from modules.ad_network import algo_dialog

        return await algo_dialog.decide_reply(
            text, client_id=client_id, community_name=community_name
        )

    if current == engine_mod.ENGINE_NEURAL:
        return await neural_decide_reply(text, rules=rules, client_id=client_id)

    verdict = await neural_decide_reply(text, rules=rules, client_id=client_id)
    if verdict is not None:
        return verdict
    from modules.ad_network import algo_dialog

    logger.warning("ad network dialog: движок не ответил — решает алгоритм")
    return await algo_dialog.decide_reply(text, client_id=client_id, community_name=community_name)


async def step(
    session,
    request: AdRequest,
    *,
    fetch_history=None,
    send=None,
    rules: Optional[str] = None,
    client_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Один шаг переписки: прочитать ответы, ответить, довести до вывода.

    Возвращает ``{"ok", "state", "decision", "answered", "new_messages"}``.
    """
    if request.ad_network_state in (STATE_PAYS, STATE_DECLINES):
        return {"ok": True, "state": request.ad_network_state, "decision": None, "answered": False}

    history = await fetch_author_messages(request, fetch_history=fetch_history)
    fresh = await sync_incoming(session, request, history)
    if not fresh:
        return {
            "ok": True,
            "state": request.ad_network_state or STATE_DIALOGUE,
            "decision": None,
            "answered": False,
            "new_messages": 0,
        }

    last = fresh[-1]
    verdict = await decide_reply(
        str(last.get("text") or ""),
        rules=rules,
        client_id=client_id if client_id is not None else request.client_id,
        community_name=getattr(request, "community_name", None),
    )
    if verdict is None:
        return {
            "ok": True,
            "state": request.ad_network_state or STATE_DIALOGUE,
            "decision": None,
            "answered": False,
            "new_messages": len(fresh),
        }

    decision = verdict["decision"]
    reply = verdict["reply"]

    if decision == DECISION_CONTINUE and reply:
        sent = await _send_reply(session, request, reply, send=send)
        if _sent_ok(sent):
            await log_message(session, request.id, "out", reply)
            request.ad_network_state = STATE_DIALOGUE
            await session.commit()
        return {
            "ok": True,
            "state": request.ad_network_state or STATE_DIALOGUE,
            "decision": decision,
            "answered": _sent_ok(sent),
            "new_messages": len(fresh),
        }

    # Решение принято: «оплачивает» или «не оплачивает».
    request.ad_network_state = STATE_PAYS if decision == DECISION_PAYS else STATE_DECLINES
    request.ad_network_decided_at = datetime.utcnow()
    if decision == DECISION_DECLINES:
        request.status = "skipped"
    await session.commit()
    return {
        "ok": True,
        "state": request.ad_network_state,
        "decision": decision,
        "answered": False,
        "new_messages": len(fresh),
    }


async def run_pending_dialogues(
    session,
    *,
    limit: int = 20,
    fetch_history=None,
    send=None,
) -> Dict[str, Any]:
    """Шаг переписки по всем заявкам, где диалог ещё идёт.

    Берём только те, где состояние — «переписка» и вывода ещё нет: выведенные
    («оплачивает» / «не оплачивает») больше не трогаем, а ждущие ответа просто
    пропускаем, если новых сообщений нет.
    """
    from sqlalchemy import select

    stmt = (
        select(AdRequest)
        .where(AdRequest.ad_network_state == STATE_DIALOGUE)
        .order_by(AdRequest.updated_at.asc())
        .limit(int(limit))
    )
    rows = list((await session.execute(stmt)).scalars().all())
    stats = {"checked": len(rows), "answered": 0, "pays": 0, "declines": 0, "waiting": 0}
    for request in rows:
        try:
            result = await step(session, request, fetch_history=fetch_history, send=send)
        except Exception as e:  # noqa: BLE001 — один диалог не роняет прогон
            logger.warning("ad network dialog: диалог %s упал (%s)", request.id, e)
            continue
        if result.get("answered"):
            stats["answered"] += 1
        decision = result.get("decision")
        if decision == DECISION_PAYS:
            stats["pays"] += 1
        elif decision == DECISION_DECLINES:
            stats["declines"] += 1
        else:
            stats["waiting"] += 1
    logger.info("ad network dialog: %s", stats)
    return stats


async def _send_reply(session, request: AdRequest, text: str, *, send=None) -> Dict[str, Any]:
    """Отправить сообщение автору (общий путь кабинета или подставной)."""
    if send is None:
        from modules.ad_cabinet.send_reply import send_reply_to_author

        return await send_reply_to_author(session, request, message=text)
    return await send(int(request.community_vk_id), int(request.peer_id or 0), text)


__all__ = (
    "DECISION_CONTINUE",
    "DECISION_DECLINES",
    "DECISION_PAYS",
    "LABEL",
    "STATE_DECLINES",
    "STATE_DIALOGUE",
    "STATE_PAYS",
    "STATE_PENDING",
    "build_offer_text",
    "decide_reply",
    "dialog_messages",
    "fetch_author_messages",
    "log_message",
    "price_block",
    "run_pending_dialogues",
    "services_link",
    "start_dialogue",
    "step",
    "sync_incoming",
)
