"""Обучение сети на решениях оператора (промт КАРМАНА #282, ADR-0005).

**Петля та же, что у классификатора ленты.** Нейросеть выносит вердикт по
правилам → оператор правит его в ленте разбора → дистиллятор обобщает правки в
правило → правило **предлагается** и ждёт человека. Машина не применяет
выученное сама: правило пишется по нескольким правкам, действует на весь поток
предложек и меняет то, что читают люди в десятках районов (ADR-0005).

**Порог осмысленности.** Правило из двух правок — не обобщение, а запись
частного случая. Для сети порог ниже, чем у классификатора ленты (там 10): поток
правок меньше, а ждать десяти одинаковых случаев — значит не дождаться никогда.
Порог задаётся здесь и может быть изменён без правки кода ядра.

**Однотипность.** Обобщаются только правки **одного вида**: если оператор
пять раз переставил вердикт «мусор → обычный пост», это один паттерн. Правки
разных видов вместе не обобщаются — из них не рождается правило.

**Куда попадает правило.** Предложение записывается в ``ad_network_rules``
(статус ``proposed``) и **дописывается в файл выученных правил** с маркером
``[proposed]``. В промпт идут только ``[approved]`` — то есть новое правило
**остаётся на согласовании** и само не применяется, пока оператор не поменяет
маркер (правкой файла или кнопкой в панели). Релиз кода для этого не нужен.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import select

from database.models import AdNetworkRule, AdNetworkVerdict, AdRequest
from modules.ad_network import rules as rules_mod

logger = logging.getLogger(__name__)

#: Порог осмысленности: меньше правок одного вида — обобщать нечего.
MIN_CORRECTIONS = 3

#: Сколько правок уходит в один вызов дистиллятора.
MAX_CORRECTIONS = 100

#: Сколько правил максимум за прогон.
MAX_PROPOSALS = 5

_MAX_TOKENS = 1500

LABEL = "ad_network_distill"

TASK_PROMPT = (
    """Ты — методист разбора рекламной сети «Сарафан».

Тебе дают: (1) действующие правила разбора предложек, (2) список правок
оператора — случаи, где оператор НЕ СОГЛАСИЛСЯ с решением нейросети.

Твоя работа — найти ПОВТОРЯЮЩИЙСЯ паттерн в правках и предложить обобщённое
правило, которое в будущем избавит оператора от этой работы.

ЧТО ТАКОЕ ХОРОШЕЕ ПРАВИЛО:
- описывает ПРИЗНАК, по которому решение переносится на будущие предложки
  («предложения с пристройством животных → мусор»), а не пересказывает один
  случай («пост про собачку → мусор»);
- опирается минимум на 2-3 правки из списка, а не на одну;
- не противоречит действующим правилам; если противоречит — напиши это в rationale.

ЧЕГО НЕ ДЕЛАТЬ:
- не предлагай правило, уже покрытое действующими;
- не переписывай текст поста в правило;
- лучше одно хорошее правило, чем пять натянутых. Устойчивого паттерна нет —
  верни пустой список, это нормальный и полезный ответ.

Ответ — СТРОГО JSON, без markdown:
{"proposals": [{"rule_text": "...", "rationale": "почему, одна фраза"}]}

Правил не больше %d.

=== ДЕЙСТВУЮЩИЕ ПРАВИЛА ===
"""
    % MAX_PROPOSALS
)

_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


def _extract_json(content: str) -> Optional[Dict[str, Any]]:
    raw = (content or "").strip()
    match = _JSON_RE.search(raw)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
    except (json.JSONDecodeError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _norm(text: str) -> str:
    """Нормализовать текст правила для дедупа."""
    return re.sub(r"\s+", " ", (text or "").strip().lower())[:200]


def _looks_like_a_retelling(rule_text: str, corrections: Sequence[Dict[str, Any]]) -> bool:
    """Правило пересказывает конкретный пост, а не обобщает?

    Признак — длинный дословный кусок текста поста внутри правила (порог 40
    символов): короткие совпадения («объявления о животных») — обычная лексика
    предметной области, а сорокасимвольная цитата — уже переписанный пост.
    """
    text = re.sub(r"\s+", " ", (rule_text or "")).strip().lower()
    if not text:
        return True
    for c in corrections:
        post = re.sub(r"\s+", " ", str(c.get("post_text") or "")).strip().lower()
        for start in range(0, max(0, len(post) - 40), 20):
            fragment = post[start : start + 40]
            if len(fragment) == 40 and fragment in text:
                return True
    return False


async def fetch_corrections(session, *, limit: int = 200, days: int = 30) -> List[Dict[str, Any]]:
    """Правки оператора по вердиктам разбора — сырьё для дистилляции.

    Только несогласия: правку, совпавшую с решением машины, правилом не
    рождает. Для каждой правки берём агентский вердикт по той же заявке —
    без него непонятно, что именно оператор изменил.
    """
    cutoff = datetime.utcnow() - timedelta(days=int(days))
    stmt = (
        select(AdNetworkVerdict, AdRequest)
        .join(AdRequest, AdRequest.id == AdNetworkVerdict.ad_request_id)
        .where(AdNetworkVerdict.source == "operator")
        .where(AdNetworkVerdict.created_at >= cutoff)
        .order_by(AdNetworkVerdict.created_at.desc())
        .limit(int(limit))
    )
    rows = (await session.execute(stmt)).all()
    out: List[Dict[str, Any]] = []
    for verdict, request in rows:
        agent_stmt = (
            select(AdNetworkVerdict)
            .where(
                AdNetworkVerdict.ad_request_id == request.id,
                # Агентский вердикт: и нейросети («agent»), и алгоритма
                # («algorithm»). Правка оператора — то, что он с этим вердиктом
                # не согласился; найти надо оба.
                AdNetworkVerdict.source.in_(["agent", "algorithm"]),
            )
            .order_by(AdNetworkVerdict.id.desc())
            .limit(1)
        )
        agent = (await session.execute(agent_stmt)).scalars().first()
        if agent is None:
            continue
        if str(agent.outcome) == str(verdict.outcome):
            continue  # согласие, а не правка
        out.append(
            {
                "request_id": int(request.id),
                "agent_outcome": agent.outcome,
                "operator_outcome": verdict.outcome,
                "reason": verdict.reason or "",
                "post_text": (request.text_snapshot or "").strip()[:800],
                "created_at": verdict.created_at.isoformat() if verdict.created_at else None,
            }
        )
    return out


def dominant_group(corrections: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Группа однотипных правок — самая частая пара «было → стало».

    Смешивать разные виды правок нельзя: из «мусор → обычный» и «заявка →
    мусор» общего правила не рождается.
    """
    groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for c in corrections:
        key = (str(c.get("agent_outcome") or ""), str(c.get("operator_outcome") or ""))
        groups.setdefault(key, []).append(c)
    if not groups:
        return []
    best = max(groups.items(), key=lambda kv: (len(kv[1]), kv[0]))
    return best[1]


def build_user_prompt(corrections: Sequence[Dict[str, Any]]) -> str:
    """Правки оператора: что решила машина, что поставил человек, текст поста."""
    parts: List[str] = []
    for i, c in enumerate(corrections, 1):
        parts.append(
            "\n".join(
                [
                    f"### Правка {i}",
                    f"заявка: {c.get('request_id')}",
                    f"машина поставила: {c.get('agent_outcome')!r}",
                    f"оператор исправил на: {c.get('operator_outcome')!r}",
                    f"текст поста: {str(c.get('post_text') or '')[:600]}",
                ]
            )
        )
    return "\n\n".join(parts)


def parse_proposals(
    payload: Dict[str, Any], corrections: Sequence[Dict[str, Any]]
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Разобрать ответ дистиллятора. Возвращает ``(правила, отбраковка)``."""
    raw_list = payload.get("proposals")
    if not isinstance(raw_list, list):
        return [], ["ответ без списка proposals"]
    out: List[Dict[str, Any]] = []
    rejected: List[str] = []
    seen = set()
    for raw in raw_list[:MAX_PROPOSALS]:
        if not isinstance(raw, dict):
            rejected.append("не-объект в списке")
            continue
        rule_text = str(raw.get("rule_text") or "").strip()
        if len(rule_text) < 10:
            rejected.append("пустое или слишком короткое правило")
            continue
        if _looks_like_a_retelling(rule_text, corrections):
            rejected.append(f"пересказ конкретного поста: {rule_text[:60]}…")
            continue
        key = _norm(rule_text)
        if key in seen:
            rejected.append("дубль правила в ответе")
            continue
        seen.add(key)
        out.append(
            {
                "rule_text": rule_text[:600],
                "rationale": str(raw.get("rationale") or "").strip()[:500],
            }
        )
    return out, rejected


async def distill(
    session,
    *,
    rules_text: Optional[str] = None,
    min_corrections: int = MIN_CORRECTIONS,
    days: int = 30,
) -> Dict[str, Any]:
    """Обобщить правки оператора в предложения правил.

    Ничего не бросает: ``reason='not-enough-material'`` — не ошибка, а
    нормальный исход (правок мало, обобщать нечего).
    """
    corrections = await fetch_corrections(session, days=days)
    group = dominant_group(corrections)
    if len(group) < int(min_corrections):
        return {
            "ok": True,
            "reason": "not-enough-material",
            "proposals": [],
            "corrections": len(corrections),
            "group": len(group),
            "rejected": [],
        }

    effective = rules_text if rules_text is not None else rules_mod.render_effective_rules()
    system = TASK_PROMPT + (effective or "").strip()

    from modules.ad_network import engine as engine_mod

    async def _algo_distill() -> Dict[str, Any]:
        """Дистилляция без движка: пересчёт вердиктов и предложения по весам.

        Вызывается в режиме ``algo`` (движок не зовётся вообще) и в режиме
        ``auto``, когда нейросеть не ответила.
        """
        from modules.ad_network import algo_distill

        result = await algo_distill.propose(session, days=days, min_corrections=min_corrections)
        proposals = result.get("proposals") or []
        if not proposals:
            # Формат ответа — тот же, что у нейросетевой ветки: ``recorded``
            # это словарь ``{recorded, skipped_existing}``, а не число.
            return {**result, "recorded": {"recorded": 0, "skipped_existing": 0}}
        recorded = await record_proposals(session, proposals)
        return {**result, "recorded": recorded}

    if engine_mod.engine() == engine_mod.ENGINE_ALGO:
        # Движок недоступен или выключен: предлагаем правила **без** него —
        # алгоритмическая дистилляция пересчитывает вердикты по тексту постов
        # и предлагает правки весов сигналов. Нейросеть при этом не зовётся
        # вообще: продажа не должна стучаться в мёртвый движок.
        return await _algo_distill()

    try:
        from modules.classifier import headless

        result = await asyncio.to_thread(
            headless.chat,
            system=system,
            user=build_user_prompt(group[:MAX_CORRECTIONS]),
            task=(
                "Обобщи правки оператора в правила разбора предложек. Ответ — только "
                "JSON по схеме из системного промпта."
            ),
            posts=1,
            label=LABEL,
        )
    except Exception as e:  # noqa: BLE001 — отказ движка не должен ронять прогон
        logger.warning("ad network distill: движок не ответил (%s)", e)
        if engine_mod.engine() == engine_mod.ENGINE_AUTO:
            return await _algo_distill()
        return {
            "ok": False,
            "reason": "engine_failed",
            "proposals": [],
            "corrections": len(corrections),
            "group": len(group),
            "rejected": [],
        }

    if not isinstance(result, dict) or not result.get("ok"):
        if engine_mod.engine() == engine_mod.ENGINE_AUTO:
            return await _algo_distill()
        return {
            "ok": False,
            "reason": (result or {}).get("reason") if isinstance(result, dict) else "unknown",
            "proposals": [],
            "corrections": len(corrections),
            "group": len(group),
            "rejected": [],
        }

    payload = _extract_json(str(result.get("content") or ""))
    if payload is None:
        return {
            "ok": False,
            "reason": "llm_unparseable",
            "proposals": [],
            "corrections": len(corrections),
            "group": len(group),
            "rejected": [],
        }

    proposals, rejected = parse_proposals(payload, group)
    recorded = await record_proposals(session, proposals)
    return {
        "ok": True,
        "reason": "distilled",
        "proposals": proposals,
        "corrections": len(corrections),
        "group": len(group),
        "rejected": rejected,
        "recorded": recorded,
    }


async def record_proposals(
    session, proposals: Sequence[Dict[str, Any]], *, source: str = "routine"
) -> Dict[str, Any]:
    """Записать предложения правил (статус ``proposed``) и дописать их в файл.

    В промпт они **не идут**: маркер ``[proposed]`` означает «ждёт согласования».
    Дедуп — по нормализованному тексту против активных (proposed|approved).
    """
    if not proposals:
        return {"recorded": 0, "skipped_existing": 0}

    active = {
        k
        for (k,) in (
            await session.execute(
                select(AdNetworkRule.norm_key).where(
                    AdNetworkRule.status.in_([rules_mod.STATUS_PROPOSED, rules_mod.STATUS_APPROVED])
                )
            )
        ).all()
        if k
    }
    seen = set(active)
    recorded = skipped = 0
    for p in proposals:
        text = str(p.get("rule_text") or "").strip()
        if not text:
            continue
        key = _norm(text)
        if key in seen:
            skipped += 1
            continue
        seen.add(key)
        row = AdNetworkRule(
            rule_text=text[:600],
            status=rules_mod.STATUS_PROPOSED,
            source=source,
            rationale=(p.get("rationale") or None),
            evidence=p.get("evidence"),
            norm_key=key,
            created_at=datetime.utcnow(),
        )
        session.add(row)
        await session.flush()
        # Файл правил: предложение с маркером [proposed] — на согласовании.
        rules_mod.append_learned_rule(
            text[:600],
            status=rules_mod.STATUS_PROPOSED,
            rule_id=int(row.id),
        )
        recorded += 1
    await session.commit()
    logger.info("ad network distill: предложено правил=%s (пропущено дублей=%s)", recorded, skipped)
    return {"recorded": recorded, "skipped_existing": skipped}


async def list_rules(
    session, *, status: Optional[str] = None, limit: int = 200
) -> List[Dict[str, Any]]:
    """Правила для панели оператора (свежие первыми)."""
    stmt = select(AdNetworkRule).order_by(AdNetworkRule.created_at.desc(), AdNetworkRule.id.desc())
    if status:
        stmt = stmt.where(AdNetworkRule.status == status)
    rows = (await session.execute(stmt.limit(int(limit)))).scalars().all()
    return [r.to_dict() for r in rows]


async def decide_rule(
    session, rule_id: int, *, status: str, edited_text: Optional[str] = None
) -> Dict[str, Any]:
    """Решение оператора: ``approved`` | ``rejected`` | ``proposed``.

    Утверждение правила переносит его в **файл правил** с маркером
    ``[approved]`` — с этого момента оно действует в разборе, без релиза кода.
    """
    if status not in (
        rules_mod.STATUS_PROPOSED,
        rules_mod.STATUS_APPROVED,
        rules_mod.STATUS_REJECTED,
    ):
        return {"ok": False, "error": f"bad status: {status}"}
    row = await session.get(AdNetworkRule, int(rule_id))
    if row is None:
        return {"ok": False, "error": "rule not found"}
    if edited_text is not None and edited_text.strip():
        row.rule_text = edited_text.strip()[:600]
        row.norm_key = _norm(row.rule_text)
    row.status = status
    row.decided_at = datetime.utcnow()
    await session.commit()
    moved = rules_mod.set_learned_status(int(rule_id), status)
    return {"ok": True, "id": int(rule_id), "status": status, "file_updated": moved}


async def add_operator_rule(session, rule_text: str) -> Dict[str, Any]:
    """Оператор пишет правило руками: сразу ``[approved]`` — и в БД, и в файл."""
    text = (rule_text or "").strip()
    if not text:
        return {"ok": False, "error": "empty rule_text"}
    row = AdNetworkRule(
        rule_text=text[:600],
        status=rules_mod.STATUS_APPROVED,
        source="operator",
        norm_key=_norm(text),
        created_at=datetime.utcnow(),
        decided_at=datetime.utcnow(),
    )
    session.add(row)
    await session.flush()
    await session.commit()
    rules_mod.append_learned_rule(text[:600], status=rules_mod.STATUS_APPROVED, rule_id=int(row.id))
    return {"ok": True, "id": int(row.id), "status": rules_mod.STATUS_APPROVED}


__all__ = (
    "LABEL",
    "MAX_PROPOSALS",
    "MIN_CORRECTIONS",
    "add_operator_rule",
    "build_user_prompt",
    "decide_rule",
    "dominant_group",
    "fetch_corrections",
    "list_rules",
    "parse_proposals",
    "record_proposals",
)
