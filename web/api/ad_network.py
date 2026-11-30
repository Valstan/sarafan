"""API разбора предложек рекламной сети (``/api/ad-network``).

Операторская зона (префикс **не** в ``PUBLIC_PREFIXES`` — закрыт сессионной
cookie владельца, как весь кабинет).

- ``GET  /feed`` — лента разбора: спорные случаи («ждёт человека») и диалоги;
- ``GET  /requests/{id}`` — карточка: заявка, вердикты, диалог с автором;
- ``POST /requests/{id}/verdict`` — правка оператора (сырьё для обучения);
- ``POST /requests/{id}/dialog/step`` — шаг переписки (прочитать и ответить);
- ``POST /requests/{id}/ban`` — бан автора-мусорщика на неделю;
- ``POST /run`` — разобрать накопившиеся предложки сейчас;
- ``GET  /rules`` / ``POST /rules/{id}/approve|reject`` — правила разбора;
- ``POST /rules/add`` — правило руками; ``POST /distill`` — обобщить правки.

Правки оператора не применяют правила сами: они **попадают в правила** через
дистилляцию, и новое правило остаётся на согласовании (ADR-0005).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.connection import get_db_session
from database.models import AdNetworkVerdict, AdRequest
from modules.ad_network import dialog as dialog_mod
from modules.ad_network import distill as distill_mod
from modules.ad_network import judge as judge_mod
from modules.ad_network import rules as rules_mod
from modules.ad_network import triage as triage_mod

logger = logging.getLogger(__name__)
router = APIRouter()


class VerdictIn(BaseModel):
    """Правка оператора по вердикту разбора."""

    outcome: str
    reason: Optional[str] = None


class RunIn(BaseModel):
    """Ручной запуск разбора накопившихся предложек."""

    limit: int = 30


class BanIn(BaseModel):
    """Ручной бан автора-мусорщика."""

    days: int = triage_mod.BAN_DAYS
    reason: Optional[str] = None


class RuleDecisionIn(BaseModel):
    edited_text: Optional[str] = None


class RuleAddIn(BaseModel):
    rule_text: str


def _valid_outcome(value: str) -> str:
    outcome = (value or "").strip().lower()
    if outcome not in judge_mod.OUTCOMES:
        raise HTTPException(status_code=400, detail=f"bad outcome: {value}")
    return outcome


@router.get("/feed")
async def feed(
    state: str = Query("", description="фильтр по состоянию разбора; пусто — по умолчанию"),
    limit: int = Query(100, ge=1, le=500),
    include_decided: bool = Query(False, description="включить решённые и отклонённые"),
    db: AsyncSession = Depends(get_db_session),
):
    """Лента разбора: по умолчанию — только спорные («ждёт человека»)."""
    if state:
        items = await _feed_by_state(db, state.strip(), limit=limit)
    else:
        items = await triage_mod.hold_feed(db, limit=limit, include_decided=include_decided)
    return {"count": len(items), "items": items}


async def _feed_by_state(db: AsyncSession, state: str, *, limit: int) -> List[Dict[str, Any]]:
    stmt = (
        select(AdRequest)
        .where(AdRequest.ad_network_state == state)
        .order_by(AdRequest.updated_at.desc(), AdRequest.id.desc())
        .limit(int(limit))
    )
    requests = list((await db.execute(stmt)).scalars().all())
    if not requests:
        return []
    verdicts = await triage_mod.latest_verdicts(db, [int(r.id) for r in requests])
    out = []
    for request in requests:
        item = request.to_dict()
        item["state"] = request.ad_network_state
        verdict = verdicts.get(int(request.id))
        item["verdict"] = verdict.to_dict() if verdict is not None else None
        out.append(item)
    return out


@router.get("/requests/{request_id}")
async def request_card(
    request_id: int,
    db: AsyncSession = Depends(get_db_session),
):
    """Карточка заявки: вердикты, диалог с автором, вывод по переписке."""
    request = await db.get(AdRequest, request_id)
    if request is None:
        raise HTTPException(status_code=404, detail="ad request not found")
    verdicts = (
        (
            await db.execute(
                select(AdNetworkVerdict)
                .where(AdNetworkVerdict.ad_request_id == request_id)
                .order_by(AdNetworkVerdict.id.asc())
            )
        )
        .scalars()
        .all()
    )
    messages = await dialog_mod.dialog_messages(db, request_id)
    card = request.to_dict()
    card["state"] = request.ad_network_state
    card["verdicts"] = [v.to_dict() for v in verdicts]
    card["dialog"] = messages
    card["banned"] = bool(await triage_mod.active_ban(db, triage_mod.ban_key(request)))
    return card


@router.post("/requests/{request_id}/verdict")
async def set_verdict(
    request_id: int,
    payload: VerdictIn = Body(...),
    db: AsyncSession = Depends(get_db_session),
):
    """Правка оператора по вердикту. Пишется как ``source='operator'``.

    Это сырьё для обучения: дистиллятор обобщает такие правки в правило,
    которое **предлагается**, а не применяется само.
    """
    outcome = _valid_outcome(payload.outcome)
    request = await db.get(AdRequest, request_id)
    if request is None:
        raise HTTPException(status_code=404, detail="ad request not found")
    reason = (payload.reason or "").strip()[:400]
    db.add(
        AdNetworkVerdict(
            ad_request_id=request_id,
            outcome=outcome,
            reason=reason,
            confidence=None,
            source="operator",
            created_at=datetime.utcnow(),
        )
    )
    # Состояние заявки — по последнему решению оператора.
    if outcome == judge_mod.OUTCOME_TRASH:
        request.status = "skipped"
        request.ad_network_state = triage_mod.STATE_TRASH
    elif outcome == judge_mod.OUTCOME_REGULAR:
        request.ad_network_state = triage_mod.STATE_REGULAR
    elif outcome == judge_mod.OUTCOME_HOLD:
        request.ad_network_state = triage_mod.STATE_HOLD
    elif outcome == judge_mod.OUTCOME_AD_REQUEST:
        request.ad_network_state = triage_mod.STATE_PENDING
    await db.commit()

    from modules.ad_cabinet.interaction_log import log_interaction

    log_interaction(
        db,
        kind="ad_network_verdict",
        summary=f"Оператор: {outcome} — {reason}".strip(" —"),
        ad_request_id=request_id,
        client_id=request.client_id,
        meta={"outcome": outcome},
        actor="operator",
    )
    await db.commit()
    return {"ok": True, "request_id": request_id, "outcome": outcome}


@router.post("/requests/{request_id}/dialog/step")
async def dialog_step(
    request_id: int,
    db: AsyncSession = Depends(get_db_session),
):
    """Шаг переписки: прочитать ответы автора, ответить, довести до вывода."""
    request = await db.get(AdRequest, request_id)
    if request is None:
        raise HTTPException(status_code=404, detail="ad request not found")
    result = await dialog_mod.step(db, request)
    await db.commit()
    messages = await dialog_mod.dialog_messages(db, request_id)
    return {**result, "dialog": messages}


@router.post("/requests/{request_id}/ban")
async def ban_author(
    request_id: int,
    payload: BanIn = Body(default=BanIn()),
    db: AsyncSession = Depends(get_db_session),
):
    """Бан автора-мусорщика на неделю (срок, не навсегда)."""
    request = await db.get(AdRequest, request_id)
    if request is None:
        raise HTTPException(status_code=404, detail="ad request not found")
    key = triage_mod.ban_key(request)
    if key is None:
        raise HTTPException(status_code=400, detail="у заявки нет автора")
    days = max(1, min(30, int(payload.days or triage_mod.BAN_DAYS)))
    reason = (payload.reason or "бан за мусор по решению оператора")[:500]
    ok = await triage_mod.ban_author(db, key, reason, days=days)
    return {"ok": ok, "author_key": key, "days": days}


@router.post("/run")
async def run_triage(
    payload: RunIn = Body(default=RunIn()),
    db: AsyncSession = Depends(get_db_session),
):
    """Разобрать накопившиеся предложки сейчас (ручной запуск)."""
    limit = max(1, min(200, int(payload.limit or triage_mod.DEFAULT_BATCH)))
    stats = await triage_mod.triage_pending(db, limit=limit)
    return stats


@router.get("/rules")
async def list_rules(
    status: str = Query("", description="proposed|approved|rejected; пусто — все"),
    db: AsyncSession = Depends(get_db_session),
):
    """Выученные правила разбора + состояние файла правил."""
    items = await distill_mod.list_rules(db, status=status.strip() or None)
    base = rules_mod.load_base_rules()
    return {
        "count": len(items),
        "rules": items,
        "base_chars": len(base),
        "base_version": rules_mod.rules_version(base),
        "learned_file": str(rules_mod.get_learned_rules_path()),
        "learned_state": rules_mod.learned_rules_state(),
    }


@router.post("/rules/{rule_id}/approve")
async def approve_rule(
    rule_id: int,
    payload: RuleDecisionIn = Body(default=RuleDecisionIn()),
    db: AsyncSession = Depends(get_db_session),
):
    """Принять правило: с этого момента оно действует в разборе (без релиза)."""
    return await distill_mod.decide_rule(
        db, rule_id, status=rules_mod.STATUS_APPROVED, edited_text=payload.edited_text
    )


@router.post("/rules/{rule_id}/reject")
async def reject_rule(rule_id: int, db: AsyncSession = Depends(get_db_session)):
    """Отклонить предложенное правило."""
    return await distill_mod.decide_rule(db, rule_id, status=rules_mod.STATUS_REJECTED)


@router.post("/rules/add")
async def add_rule(
    payload: RuleAddIn = Body(...),
    db: AsyncSession = Depends(get_db_session),
):
    """Правило руками оператора: сразу в деле и в БД, и в файле правил."""
    return await distill_mod.add_operator_rule(db, payload.rule_text)


@router.post("/distill")
async def distill_rules(db: AsyncSession = Depends(get_db_session)):
    """Обобщить правки оператора в правила (предложения — на согласование)."""
    return await distill_mod.distill(db)


@router.get("/stats")
async def stats(db: AsyncSession = Depends(get_db_session)):
    """Сводка по разбору: сколько разобрано, сколько ждёт человека, бан."""
    out = await triage_mod.triage_stats(db)
    out["rules"] = rules_mod.learned_rules_state()
    return out
