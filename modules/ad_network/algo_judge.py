"""Алгоритмический судья разбора предложек сети (без нейросети).

**Зачем.** Разбор предложек вёл нейросеть-судья по файлу правил. Пока движок
недоступен, весь бэклог предложок стоял: судья не ответил — вердикта нет,
предложка ждёт. Продажа рекламы — живая работа, и она не должна вставать из-за
чужого сбоя. Здесь — тот же вопрос («что делать с этой предложкой») на
детерминированных сигналах.

**Как решает.** Сигналы описаны в файле ``rules/ad_network_signals.json``
(см. :mod:`modules.ad_network.algo_signals`). У каждого сработавшего сигнала
есть вес; веса складываются по исходам, и исход выигрывает, если набрал свой
порог. Пороги — из файла же, значит владелец меняет границу без релиза.

**Правило сомнения — то же, что у нейросети.** Спорное уходит человеку:
- ни один исход не дотянул до своего порога → ``hold``;
- два исхода набрали одинаковый вес → ``hold`` (мусор или заявка — человек).

**Отказ — не приговор.** Нет файла сигналов или он нечитаем → вердикта нет
(``None``): предложка остаётся неразобранной и попадёт в разбор снова. Молчаливый
отказ не должен ни отклонить чужой пост, ни начать переписку.

**Уверенность.** Считается от разрыва между лучшим и вторым исходом: чем
увереннее победа, тем выше уверенность. У ``hold`` уверенность ниже 60 —
ровно как у нейросетевого судьи (там это делал порог ``MIN_CONFIDENCE``).
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence

from modules.ad_network import algo_signals as signals_mod

logger = logging.getLogger(__name__)

#: Исходы разбора (те же четыре, что у нейросетевого судьи).
OUTCOME_AD_REQUEST = signals_mod.OUTCOME_AD_REQUEST
OUTCOME_TRASH = signals_mod.OUTCOME_TRASH
OUTCOME_REGULAR = signals_mod.OUTCOME_REGULAR
OUTCOME_HOLD = signals_mod.OUTCOME_HOLD
#: Все исходы разбора — кортежом (порядок и состав совпадают с нейросетевым).
OUTCOMES = signals_mod.OUTCOMES

#: Ниже этой уверенности вердикт не принимается — исход ``hold``.
MIN_CONFIDENCE = 60

#: Сколько причин показываем в вердикте.
MAX_REASONS = 3

#: Метка источника вердикта — в журнале и в панели видно, что решил алгоритм.
SOURCE = "algorithm"


def _scores(matches: Sequence[signals_mod.Match]) -> Dict[str, int]:
    """Сумма весов сработавших сигналов по исходам."""
    out: Dict[str, int] = {outcome: 0 for outcome in signals_mod.OUTCOMES}
    for match in matches:
        out[match.signal.outcome] = out.get(match.signal.outcome, 0) + match.weight
    return out


def _reason_for(matches: Sequence[signals_mod.Match], outcome: str) -> str:
    """Причина исхода — из сработавших сигналов (её видит человек)."""
    reasons: List[str] = []
    for match in sorted(
        (m for m in matches if m.signal.outcome == outcome),
        key=lambda m: m.weight,
        reverse=True,
    ):
        reason = match.signal.reason or ""
        if reason and reason not in reasons:
            reasons.append(reason)
        if len(reasons) >= MAX_REASONS:
            break
    return "; ".join(reasons)[:400]


def decide(text: str, signal_set: signals_mod.SignalSet) -> Dict[str, Any]:
    """Решить по сигналам. Вернёт вердикт или ``hold`` — всегда с причиной.

    **Порядок исходов** — как в файле правил:

    - мусор **и** рекламная заявка набрали порог → ``hold`` (спорно: человек);
    - иначе мусор → ``trash`` (порог сети строже порога сайта: «куплю диван»
      в ленте района — обычное объявление, в рекламной сети — мусор);
    - иначе рекламная заявка → ``ad_request``;
    - иначе обычный пост → ``regular``;
    - ни один исход не дотянул → ``hold``.
    """
    matches = signals_mod.match_signals(text, signal_set)
    scores = _scores(matches)
    thresholds = signal_set.thresholds

    ad_ok = scores.get(OUTCOME_AD_REQUEST, 0) >= int(thresholds.get(OUTCOME_AD_REQUEST, 99))
    trash_ok = scores.get(OUTCOME_TRASH, 0) >= int(thresholds.get(OUTCOME_TRASH, 99))
    reg_ok = scores.get(OUTCOME_REGULAR, 0) >= int(thresholds.get(OUTCOME_REGULAR, 99))

    top = max(scores.values()) if scores else 0

    def _hold(reason: str) -> Dict[str, Any]:
        return {
            "outcome": OUTCOME_HOLD,
            "reason": reason[:400],
            "confidence": min(MIN_CONFIDENCE - 1, 30 + 6 * int(top)),
            "rules_version": signal_set.version,
            "source": SOURCE,
            "scores": scores,
        }

    if ad_ok and trash_ok:
        return _hold("спорно: мусор и рекламная заявка набрали одинаково")

    if trash_ok:
        outcome = OUTCOME_TRASH
    elif ad_ok:
        outcome = OUTCOME_AD_REQUEST
    elif reg_ok:
        outcome = OUTCOME_REGULAR
    else:
        hint = _reason_for(matches, max(scores, key=lambda k: scores[k])) if matches else ""
        return _hold(
            f"признаки не дотягивают до порога: {hint}" if hint else "признаков не найдено"
        )

    others = [score for name, score in scores.items() if name != outcome]
    runner_up = max(others) if others else 0
    confidence = min(100, MIN_CONFIDENCE + 8 * (scores.get(outcome, 0) - runner_up))
    return {
        "outcome": outcome,
        "reason": _reason_for(matches, outcome) or outcome,
        "confidence": int(confidence),
        "rules_version": signal_set.version,
        "source": SOURCE,
        "scores": scores,
    }


def load_signals() -> Optional[signals_mod.SignalSet]:
    """Набор сигналов: файл + выученные правки весов.

    ``None`` — сигналов нет: судья без них не выносит вердикта вовсе.
    """
    signal_set = signals_mod.load_signal_set()
    if signal_set is None:
        return None
    try:
        from modules.ad_network import rules as rules_mod

        learned = rules_mod.load_learned_rules()
        overrides = rules_mod.parse_algo_overrides(learned)
    except Exception as e:  # noqa: BLE001 — выученный слой не должен ронять разбор
        logger.warning("ad network: выученные правила не прочитаны (%s) — беру базу", e)
        return signal_set
    if not overrides:
        return signal_set
    applied = signals_mod.apply_overrides(signal_set, overrides)
    logger.info(
        "ad network: применено выученных правил весов — %s (версия %s)",
        len(overrides),
        applied.version,
    )
    return applied


async def judge(text: str, *, rules: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Разобрать предложку без нейросети.

    Возвращает ``{"outcome", "reason", "confidence", "rules_version", "source"}``
    либо ``None`` — сигналов нет (предложка ждёт, разбор повторим).

    ``rules`` — текст правил файла: алгоритму он не нужен (правила живут в
    файле сигналов), параметр оставлен ради единого контракта с нейросетевым
    судьёй — вызывающий код не должен знать, кто именно отвечает.
    """
    body = (text or "").strip()
    if not body:
        return None

    signal_set = load_signals()
    if signal_set is None:
        logger.error("ad network: сигналы недоступны — предложка ждёт")
        return None

    verdict = decide(body, signal_set)
    logger.info(
        "ad network: алгоритм решил %s (%s%%): %s",
        verdict["outcome"],
        verdict["confidence"],
        verdict["reason"],
    )
    return verdict


__all__ = (
    "MAX_REASONS",
    "MIN_CONFIDENCE",
    "OUTCOMES",
    "OUTCOME_AD_REQUEST",
    "OUTCOME_HOLD",
    "OUTCOME_REGULAR",
    "OUTCOME_TRASH",
    "SOURCE",
    "decide",
    "judge",
    "load_signals",
)
