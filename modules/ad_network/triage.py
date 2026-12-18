"""Оркестратор разбора накопившихся предложек (промт КАРМАНА #282).

**Задача.** Владелец не успевает отсматривать предложку. Здесь её разбирает
судья по файлу правил — алгоритмический (по умолчанию) либо нейросетевой
(``AD_NETWORK_ENGINE``), — и у каждой предложки появляется вердикт с
причиной; спорные уходят человеку («ждёт человека»), а владелец видит в ленте
разбора только их.

**Разбор идёт по расписанию и без участия человека** — иначе толку нет: очередь
продолжает расти. Прогон берёт **старые** предложки первыми (backlog важнее
свежего), каждое судит один раз (идемпотентность по ``ad_network_state``), и
каждый вызов модели — платный, поэтому спорные не пересуживаются по кругу.

**Бан — про автора, а не про сообщество.** Автор-мусорщик попадает в
``ad_outreach_blacklist`` (существующий чёрный список со сроком) на **неделю**:
срок, не навсегда, — через неделю автор может вернуться. Ключ бана — автор
предложки; сообщество, в котором пост предложен, **никогда** не банится (иначе
бан автора превратился бы в отключение чужого паблика). Пока автор в бане, его
новые предложки **не доходят до разбора** — до вызова модели.

**Отказ движка — не приговор.** Если модель не ответила, вердикта нет: заявка
остаётся неразобранной и попадёт в разбор снова. Молчаливый отказ не должен
ни отклонить чужой пост, ни начать переписку.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Sequence

from sqlalchemy import select

from database.models import AdNetworkVerdict, AdOutreachBlacklist, AdRequest
from modules.ad_network import dialog as dialog_mod
from modules.ad_network import judge as judge_mod

logger = logging.getLogger(__name__)

#: Срок бана — неделя. Не навсегда: автор должен вернуться (решение исполнителя,
#: зафиксировано в ``rules/ad_network.md`` и ADR-0027).
BAN_DAYS = 7

#: Порог бана: сколько мусорных отклонений от одного автора за окно.
BAN_THRESHOLD = 3

#: Окно, за которое считаются мусорные отклонения автора.
BAN_WINDOW_DAYS = 30

#: Сколько предложок берём за один прогон (каждая — платный вызов модели).
DEFAULT_BATCH = 30


def batch_size() -> int:
    """Размер порции разбора за прогон (env ``AD_NETWORK_TRIAGE_BATCH``).

    Каждая предложка — платный вызов модели, поэтому размер порции настраивается
    без правки кода: и backlog, и стоимость видно в одном месте.
    """
    raw = (os.getenv("AD_NETWORK_TRIAGE_BATCH") or "").strip()
    try:
        return max(1, min(200, int(raw or DEFAULT_BATCH)))
    except ValueError:
        return DEFAULT_BATCH


#: Состояния разбора заявки (колонка ``ad_requests.ad_network_state``).
STATE_PENDING = "pending"
STATE_TRASH = "trash"
STATE_REGULAR = "regular"
STATE_HOLD = "hold"
STATE_BANNED = "banned"

#: Статусы заявки, которые разбор не трогает: решение человека или пост исчез.
_TERMINAL_STATUSES = ("published", "skipped", "vanished")


def ban_key(request: AdRequest) -> Optional[int]:
    """Ключ бана для заявки — автор предложки.

    Приоритет: ``author_vk_id`` (у группы — отрицательный, у человека —
    положительный), затем ``signer_id`` (человек, подписавший за группу), затем
    ``peer_id``. Ключ сообщества-получателя (``community_vk_id``) **не**
    используется никогда: бан автора не должен гасить чужой паблик.
    """
    for value in (request.author_vk_id, request.signer_id, request.peer_id):
        if value is None:
            continue
        try:
            key = int(value)
        except (TypeError, ValueError):
            continue
        if key != 0:
            return key
    return None


async def active_ban(
    session, author_key: Optional[int], *, now: Optional[datetime] = None
) -> Optional[AdOutreachBlacklist]:
    """Живая запись бана автора (срок не истёк) или ``None``."""
    if author_key is None:
        return None
    row = await session.get(AdOutreachBlacklist, int(author_key))
    if row is None:
        return None
    from modules.ad_cabinet.outreach import is_blacklisted

    return row if is_blacklisted(row, now or datetime.utcnow()) else None


async def ban_author(
    session,
    author_key: int,
    reason: str,
    *,
    now: Optional[datetime] = None,
    days: int = BAN_DAYS,
) -> bool:
    """Поставить автора в бан на неделю. True — бан стоит (поставлен или уже был).

    Бессрочный бан (``until IS NULL``) не трогаем: его ставит человек за жалобу
    или VK 900, и «неделя мусора» не должна его отменять.
    """
    now = now or datetime.utcnow()
    row = await session.get(AdOutreachBlacklist, int(author_key))
    until = now + timedelta(days=int(days))
    if row is None:
        session.add(
            AdOutreachBlacklist(
                vk_user_id=int(author_key),
                reason=(reason or "")[:500],
                until=until,
                created_at=now,
            )
        )
        await session.commit()
        logger.info("ad network: автор %s в бане на %s дней", author_key, days)
        return True
    if row.until is None:
        return False
    if row.until >= until:
        return False
    row.until = until
    row.reason = (reason or row.reason or "")[:500]
    await session.commit()
    logger.info("ad network: срок бана автора %s продлён до %s", author_key, until)
    return True


async def trash_count(
    session,
    author_key: Optional[int],
    *,
    now: Optional[datetime] = None,
    days: int = BAN_WINDOW_DAYS,
) -> int:
    """Сколько мусорных отклонений у автора за окно (для порога бана)."""
    if author_key is None:
        return 0
    now = now or datetime.utcnow()
    cutoff = now - timedelta(days=int(days))
    stmt = (
        select(AdNetworkVerdict)
        .join(AdRequest, AdRequest.id == AdNetworkVerdict.ad_request_id)
        .where(AdNetworkVerdict.outcome == judge_mod.OUTCOME_TRASH)
        .where(AdNetworkVerdict.created_at >= cutoff)
        .where(
            (AdRequest.author_vk_id == int(author_key))
            | (AdRequest.signer_id == int(author_key))
            | (AdRequest.peer_id == int(author_key))
        )
    )
    rows = (await session.execute(stmt)).scalars().all()
    return len(rows)


async def _apply_trash(
    session, request: AdRequest, reason: str, *, now: datetime
) -> Dict[str, Any]:
    """Отклонить мусор сразу, с видимой причиной, и проверить порог бана."""
    request.status = "skipped"
    request.ad_network_state = STATE_TRASH
    reasons = list(request.reasons_json or [])
    marker = f"разбор сети: мусор — {reason}" if reason else "разбор сети: мусор"
    if marker not in reasons:
        reasons.append(marker)
    request.reasons_json = reasons

    from modules.ad_cabinet.interaction_log import log_interaction

    log_interaction(
        session,
        kind="ad_network_trash",
        summary=f"Отклонено как мусор: {reason}",
        ad_request_id=request.id,
        client_id=request.client_id,
        meta={"reason": reason},
        actor="system",
    )

    banned = False
    key = ban_key(request)
    count = await trash_count(session, key, now=now)
    if key is not None and count >= BAN_THRESHOLD:
        banned = await ban_author(
            session,
            key,
            f"разбор сети: {count} мусорных предложения за {BAN_WINDOW_DAYS} дней",
            now=now,
        )
    return {"banned": banned, "trash_count": count}


async def _apply_regular(session, request: AdRequest) -> None:
    """Обычный пост: по общим правилам — агент не вмешивается."""
    request.ad_network_state = STATE_REGULAR


async def _apply_hold(session, request: AdRequest, reason: str) -> None:
    """Сомнение: ждёт человека. Ничего не отклоняем, ничего не публикуем."""
    request.ad_network_state = STATE_HOLD

    from modules.ad_cabinet.interaction_log import log_interaction

    log_interaction(
        session,
        kind="ad_network_hold",
        summary=f"Ждёт человека: {reason}",
        ad_request_id=request.id,
        client_id=request.client_id,
        meta={"reason": reason},
        actor="system",
    )


async def _apply_ad_request(
    session,
    request: AdRequest,
    reason: str,
    *,
    now: datetime,
    start: bool = True,
) -> Dict[str, Any]:
    """Рекламная заявка: не публикуем — берём автора в переписку."""
    from modules.ad_cabinet.suggested_planner import ensure_client

    try:
        client = await ensure_client(session, request)
    except Exception as e:  # noqa: BLE001 — без клиента диалог всё равно не начать
        logger.warning("ad network: клиент не заведён для заявки %s (%s)", request.id, e)
        client = None

    request.ad_network_state = STATE_PENDING
    if not start:
        await _apply_hold(session, request, reason or "рекламная заявка")
        return {"dialogue": False, "reason": reason}

    result = await dialog_mod.start_dialogue(
        session,
        request,
        client_id=client.id if client is not None else None,
    )
    if not result.get("ok"):
        await _apply_hold(
            session,
            request,
            f"рекламная заявка, но переписку не начать: {result.get('reason')}",
        )
        return {
            "dialogue": False,
            "reason": result.get("reason"),
            "deeplink": result.get("deeplink"),
        }
    return {"dialogue": True, "reason": reason, "client_id": client.id if client else None}


async def triage_request(
    session,
    request: AdRequest,
    *,
    judge_fn: Optional[Callable] = None,
    now: Optional[datetime] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Разобрать одну предложку. Возвращает ``{"outcome": str|None, ...}``.

    ``judge_fn`` — подставной судья для тестов; по умолчанию — судья по
    переключателю ``AD_NETWORK_ENGINE``: алгоритм (по умолчанию) либо
    нейросеть по файлу правил.

    ``dry_run`` — **холстой разбор**: только вердикт, ничего не пишем (ни в
    базу, ни автору). Нужен, чтобы посмотреть, что скажет нейросеть, не меняя
    ничего: на боевой базе это единственный безопасный способ примерить разбор.
    """
    now = now or datetime.utcnow()
    if request.ad_network_state is not None:
        return {"outcome": None, "skipped": "already_triaged"}
    if request.status in _TERMINAL_STATUSES:
        return {"outcome": None, "skipped": "terminal_status"}

    key = ban_key(request)
    ban = await active_ban(session, key, now=now)
    if ban is not None:
        # Автор в бане: до разбора не доходим — и движок не зовём.
        return {"outcome": None, "skipped": "banned", "until": ban.until}

    if judge_fn is None:
        judge_fn = judge_mod.judge

    verdict = await judge_fn(request.text_snapshot or "")
    if not verdict:
        return {"outcome": None, "skipped": "no_verdict"}

    outcome = str(verdict.get("outcome") or "")
    reason = str(verdict.get("reason") or "")
    confidence = verdict.get("confidence")

    if dry_run:
        return {
            "outcome": outcome,
            "reason": reason,
            "confidence": confidence,
            "dry_run": True,
            "request_id": request.id,
        }

    session.add(
        AdNetworkVerdict(
            ad_request_id=request.id,
            outcome=outcome,
            reason=reason,
            confidence=confidence,
            # Кто решил: «agent» — нейросеть, «algorithm» — алгоритм. По этому
            # полю видно, чьё решение перед глазами, и по нему же ищутся правки
            # оператора (см. modules/ad_network/distill.py).
            source=str(verdict.get("source") or "agent"),
            rules_version=verdict.get("rules_version"),
            created_at=now,
        )
    )
    await session.flush()

    if outcome == judge_mod.OUTCOME_TRASH:
        extra = await _apply_trash(session, request, reason, now=now)
        await session.commit()
        return {"outcome": outcome, "reason": reason, **extra}
    if outcome == judge_mod.OUTCOME_REGULAR:
        await _apply_regular(session, request)
        await session.commit()
        return {"outcome": outcome, "reason": reason}
    if outcome == judge_mod.OUTCOME_HOLD:
        await _apply_hold(session, request, reason or "сомнение")
        await session.commit()
        return {"outcome": outcome, "reason": reason}
    if outcome == judge_mod.OUTCOME_AD_REQUEST:
        extra = await _apply_ad_request(session, request, reason, now=now)
        await session.commit()
        return {"outcome": outcome, "reason": reason, **extra}

    # Неизвестный исход — не отклоняем: ждём человека.
    await _apply_hold(session, request, reason or "непонятный исход разбора")
    await session.commit()
    return {"outcome": judge_mod.OUTCOME_HOLD, "reason": reason}


async def pending_requests(session, *, limit: int = DEFAULT_BATCH) -> List[AdRequest]:
    """Предложки, которые ещё не разобраны (старые первыми).

    Берём все источники предложки (``route`` может быть ``ad_cabinet`` — по
    детектору рекламы, и ``planner`` — предложка, которую детектор пропустил):
    мусор чаще всего приходит именно оттуда.
    """
    stmt = (
        select(AdRequest)
        .where(AdRequest.origin == "suggested")
        .where(AdRequest.ad_network_state.is_(None))
        .where(AdRequest.status.notin_(list(_TERMINAL_STATUSES)))
        .order_by(AdRequest.detected_at.asc(), AdRequest.id.asc())
        .limit(int(limit))
    )
    return list((await session.execute(stmt)).scalars().all())


async def triage_pending(
    session,
    *,
    judge_fn: Optional[Callable] = None,
    limit: int = DEFAULT_BATCH,
    now: Optional[datetime] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Разобрать накопившиеся предложки. Возвращает сводку по исходам.

    Каждая предложка — платный вызов модели, поэтому по умолчанию берётся
    порция (``limit``), а старые идут первыми: backlog важнее свежего.

    ``dry_run`` — только вердикты, без записи в базу и без сообщений автору.
    """
    now = now or datetime.utcnow()
    rows = await pending_requests(session, limit=limit)
    stats: Dict[str, Any] = {
        "checked": len(rows),
        "ad_request": 0,
        "trash": 0,
        "regular": 0,
        "hold": 0,
        "banned": 0,
        "no_verdict": 0,
        "skipped": 0,
        "dialogue_started": 0,
        "dry_run": bool(dry_run),
    }
    for request in rows:
        try:
            result = await triage_request(
                session, request, judge_fn=judge_fn, now=now, dry_run=dry_run
            )
        except Exception as e:  # noqa: BLE001 — одна битая строка не роняет прогон
            logger.warning("ad network: разбор заявки %s упал (%s)", request.id, e)
            stats["skipped"] += 1
            continue
        outcome = result.get("outcome")
        if outcome:
            stats[outcome] = stats.get(outcome, 0) + 1
        if result.get("skipped") == "banned":
            stats["banned"] += 1
        elif result.get("skipped") == "no_verdict":
            stats["no_verdict"] += 1
        elif result.get("skipped"):
            stats["skipped"] += 1
        if result.get("dialogue"):
            stats["dialogue_started"] += 1
    logger.info("ad network: разбор %s предложек — %s", stats["checked"], stats)
    return stats


async def hold_feed(
    session,
    *,
    limit: int = 100,
    include_decided: bool = False,
) -> List[Dict[str, Any]]:
    """Лента разбора: спорные случаи (ждёт человека) и свежие вердикты.

    Владелец видит в списке только спорные — решённое и отклонённое уходит в
    историю, а не в рабочую ленту.

    Вердикт в карточке — **последний** по заявке: история вердиктов хранится
    отдельно (их может быть много — агентский плюс правки оператора), а в ленте
    одна заявка — одна строка.
    """
    states: Sequence[str] = (
        (STATE_HOLD, dialog_mod.STATE_DIALOGUE, dialog_mod.STATE_PAYS, dialog_mod.STATE_DECLINES)
        if include_decided
        else (STATE_HOLD,)
    )
    stmt = (
        select(AdRequest)
        .where(AdRequest.ad_network_state.in_(list(states)))
        .order_by(AdRequest.updated_at.desc(), AdRequest.id.desc())
        .limit(int(limit))
    )
    requests = list((await session.execute(stmt)).scalars().all())
    if not requests:
        return []

    verdicts = await latest_verdicts(session, [int(r.id) for r in requests])
    out: List[Dict[str, Any]] = []
    for request in requests:
        item = request.to_dict()
        item["state"] = request.ad_network_state
        verdict = verdicts.get(int(request.id))
        item["verdict"] = verdict.to_dict() if verdict is not None else None
        item["author_url"] = request._author_url()
        out.append(item)
    return out


async def latest_verdicts(session, request_ids: Sequence[int]) -> Dict[int, AdNetworkVerdict]:
    """Последний вердикт по каждой заявке (по id) — для ленты и карточек."""
    if not request_ids:
        return {}
    stmt = (
        select(AdNetworkVerdict)
        .where(AdNetworkVerdict.ad_request_id.in_([int(i) for i in request_ids]))
        .order_by(AdNetworkVerdict.id.asc())
    )
    rows = (await session.execute(stmt)).scalars().all()
    out: Dict[int, AdNetworkVerdict] = {}
    for row in rows:
        out[int(row.ad_request_id)] = row
    return out


async def triage_stats(session) -> Dict[str, Any]:
    """Сводка по разбору: сколько разобрано, сколько ждёт человека, сколько в бане."""
    stmt = select(AdRequest.ad_network_state, AdRequest.id).where(AdRequest.origin == "suggested")
    rows = (await session.execute(stmt)).all()
    by_state: Dict[str, int] = {}
    for state, _ in rows:
        key = str(state or "pending")
        by_state[key] = by_state.get(key, 0) + 1
    bans = (await session.execute(select(AdOutreachBlacklist))).scalars().all()
    from modules.ad_cabinet.outreach import is_blacklisted

    now = datetime.utcnow()
    active = [b for b in bans if is_blacklisted(b, now)]
    return {
        "by_state": by_state,
        "total": len(rows),
        "banned_authors": len(active),
        "blacklist_total": len(bans),
    }


__all__ = (
    "BAN_DAYS",
    "BAN_THRESHOLD",
    "BAN_WINDOW_DAYS",
    "DEFAULT_BATCH",
    "STATE_BANNED",
    "STATE_HOLD",
    "STATE_PENDING",
    "STATE_REGULAR",
    "STATE_TRASH",
    "active_ban",
    "ban_author",
    "ban_key",
    "batch_size",
    "hold_feed",
    "latest_verdicts",
    "pending_requests",
    "triage_pending",
    "triage_request",
    "triage_stats",
    "trash_count",
)
