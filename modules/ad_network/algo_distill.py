"""Алгоритмическая дистилляция правил: правки оператора → веса сигналов.

**Зачем.** Дистиллятор нейросети обобщал правки оператора в **текст** правила
для промпта. Пока движок недоступен, правила перестают пополняться: сеть
учится только вручную. Здесь та же петля обучения, но без движка: правки
оператора разбираются **детерминированно** — алгоритм сам пересчитывает
вердикт по тексту поста и видит, какие сигналы к нему привели.

**Что предлагается.** Не новое правило, а **правка веса** конкретного сигнала:
«сигнал ``trash.greeting`` сработал на трёх правках „мусор → обычный пост“ —
понизить вес с 3 до 2». Правка мягкая и обратимая: вес 0 выключает сигнал
целиком, а откат — одна правка файла.

**Машина предлагает, человек решает** (ADR-0005): предложение попадает в базу
и в выученный слой со статусом ``[proposed]`` и в силу вступает только после
``[approved]`` — то есть после того, как владелец нажмёт «Принять» в панели
«Разбор предложек сети».

**Почему не текст правила.** Текстовое правило без движка некому предъявить:
алгоритм читает веса и шаблоны, а не прозу. Предложение поэтому выглядит
машиночитаемо (``[algo] signal=… weight=…``), а человек видит его расшифровку
в панели.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from modules.ad_network import algo_signals as signals_mod

logger = logging.getLogger(__name__)

#: Минимум однотипных правок, после которого правка веса имеет смысл.
MIN_CORRECTIONS = 3

#: На сколько уменьшается вес сигнала в предложении (мягкая правка).
WEIGHT_STEP = 1


def _suspects(group: List[Dict[str, Any]], signal_set: signals_mod.SignalSet) -> Dict[str, int]:
    """Сколько раз каждый сигнал «толкнул» разбор к решению машины.

    Сигнал-виновник — тот, чей исход совпал с машинным вердиктом: именно он
    привёл к решению, которое оператор исправил.
    """
    counts: Dict[str, int] = {}
    for correction in group:
        agent_outcome = str(correction.get("agent_outcome") or "")
        if not agent_outcome:
            continue
        matches = signals_mod.match_signals(str(correction.get("post_text") or ""), signal_set)
        for match in matches:
            if match.signal.outcome != agent_outcome:
                continue
            counts[match.signal.id] = counts.get(match.signal.id, 0) + 1
    return counts


def propose_from_group(
    group: List[Dict[str, Any]],
    signal_set: signals_mod.SignalSet,
    *,
    min_corrections: int = MIN_CORRECTIONS,
) -> List[Dict[str, Any]]:
    """Предложения по весам сигналов для одной группы однотипных правок."""
    counts = _suspects(group, signal_set)
    if not counts:
        return []

    agent_outcome = str(group[0].get("agent_outcome") or "")
    operator_outcome = str(group[0].get("operator_outcome") or "")

    proposals: List[Dict[str, Any]] = []
    for signal_id, count in sorted(counts.items()):
        if count < int(min_corrections):
            continue
        signal = signal_set.by_id(signal_id)
        if signal is None:
            continue
        new_weight = max(0, signal.weight - WEIGHT_STEP)
        if new_weight == signal.weight:
            continue
        rationale = (
            f"сигнал «{signal.reason or signal_id}» сработал на {count} правках "
            f"«{agent_outcome} → {operator_outcome}» — понизить вес "
            f"с {signal.weight} до {new_weight}"
        )
        proposals.append(
            {
                "rule_text": f"[algo] signal={signal_id} weight={new_weight} reason={rationale}",
                "rationale": rationale,
                "evidence": {
                    "signal": signal_id,
                    "corrections": count,
                    "agent_outcome": agent_outcome,
                    "operator_outcome": operator_outcome,
                },
            }
        )
    return proposals


async def propose(
    session,
    *,
    rules_text: str = "",
    days: int = 30,
    min_corrections: int = MIN_CORRECTIONS,
) -> Dict[str, Any]:
    """Предложить правки весов сигналов по правкам оператора.

    Возвращает тот же формат, что и нейросетевая дистилляция: ``{"ok",
    "reason", "proposals", ...}``. Предложения **не применяются сами** — они
    попадают в базу и в выученный слой со статусом ``[proposed]``.
    """
    from modules.ad_network import distill as distill_mod

    corrections = await distill_mod.fetch_corrections(session, days=days)
    group = distill_mod.dominant_group(corrections)
    if len(group) < int(min_corrections):
        return {
            "ok": True,
            "reason": "not-enough-material",
            "proposals": [],
            "corrections": len(corrections),
            "group": len(group),
            "rejected": [],
        }

    signal_set = signals_mod.load_signal_set()
    if signal_set is None:
        logger.warning("ad network distill: сигналы недоступны — правила не предложены")
        return {
            "ok": False,
            "reason": "signals_unavailable",
            "proposals": [],
            "corrections": len(corrections),
            "group": len(group),
            "rejected": [],
        }

    proposals = propose_from_group(group, signal_set, min_corrections=min_corrections)
    return {
        "ok": True,
        "reason": "distilled" if proposals else "no-pattern",
        "proposals": proposals,
        "corrections": len(corrections),
        "group": len(group),
        "rejected": [],
    }


__all__ = ("MIN_CORRECTIONS", "WEIGHT_STEP", "propose", "propose_from_group")
