"""ZernoSP как движок классификатора: сеть сама сортирует поток постов.

**Решение владельца 31.12.2026** (после чистки меток): «надо всю сортировку уже
можно переключить на ЗерноСП, она фильтрует правильно». До этого ZernoSP был
подсказкой в ленте и фильтром уверенного ``delete``, а вердикт выносила большая
модель. При ``ZERNE_ENGINE_ENABLED=1`` вердикт по постам волны и по
неразмеченному потоку выносит ZernoSP.

**Правила.**

* **Действие и тема — обе головы ZernoSP.** Для ``delete``/``hold`` тема —
  ``мусор`` (как и в подсказке ленты).
* **Пост без текста не судим** — как и большая модель, остаётся без вердикта и
  публикуется по обычным фильтрам.
* **Fail-open:** модели нет или ошибка — пустой список вердиктов, волна идёт по
  обычным фильтрам; причина отказа видна в ``failures``.
* **Свои вердикты не дообучают сеть:** ``service.record_verdicts`` зовёт
  онлайн-хук только для ``source='headless'``; для ``source='zerne'`` хук не
  зовётся — иначе сеть училась бы на собственных ошибках.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional, Sequence

from modules.donor_local_only import is_local_post, rule_for_owner

logger = logging.getLogger(__name__)

#: Значение ``source`` у вердиктов ZernoSP в ``content_classifications``.
ENGINE_SOURCE = "zerne"

#: Имя модели в поле ``model`` вердикта.
MODEL_NAME = "ZernoSP"

#: Допустимые действия (как в схеме классификатора).
_ACTIONS = ("publish", "delete", "hold")


def engine_enabled() -> bool:
    """Включён ли ZernoSP как движок классификатора (env ``ZERNE_ENGINE_ENABLED``)."""
    return os.getenv("ZERNE_ENGINE_ENABLED", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _context(lip: str, region_code: str) -> Dict[str, Any]:
    """Контекст поста для признаков ZernoSP: район, сообщество, lip."""
    owner = str(lip or "").split("_")[0]
    return {"region": region_code, "owner": owner, "lip": lip}


def verdicts_from_net(
    posts: Sequence[Dict[str, Any]],
    region_code: str,
    net: Any,
) -> Dict[str, Any]:
    """Вердикты ZernoSP по постам — чистая часть без загрузки модели (для тестов).

    Регион берётся у поста (``region_code``), иначе — общий ``region_code``:
    фоновая таска классифицирует батч из нескольких регионов сразу.
    """
    from modules.classifier.schema import ClassifierVerdict
    from modules.classifier.zerne.net import TRASH_THEME

    verdicts: List[ClassifierVerdict] = []
    skipped_no_text = 0
    for post in posts:
        lip = str(post.get("lip") or "").strip()
        text = str(post.get("text") or "").strip()
        region = str(post.get("region_code") or region_code or "").strip()
        if not text:
            skipped_no_text += 1
            continue
        if not lip or not region:
            continue
        owner = str(lip).split("_")[0]
        rule = rule_for_owner(owner)
        if rule is not None and not is_local_post(text, owner)[0]:
            # Правило донора «только свой район» (решение владельца 01.01.2027):
            # пост «Первого Малмыжского» не про Малмыжский район — delete,
            # не спрашивая сеть. Правка оператора на применение не влияет:
            # её читает enforce/selector (человек главнее).
            verdicts.append(
                ClassifierVerdict(
                    lip=lip,
                    theme=TRASH_THEME,
                    action="delete",
                    confidence=100,
                    model=MODEL_NAME,
                    text=text,
                    url=str(post.get("url") or ""),
                    region_code=region,
                    reasoning=(
                        f"ZernoSP: delete (100%), тема: мусор — правило донора "
                        f"«{rule.get('title') or owner}»: не про "
                        f"{rule.get('district') or 'свой район'}"
                    ),
                )
            )
            continue
        suggestion = net.assess(text, _context(lip, region))
        action = str(suggestion.get("action") or "").strip().lower()
        if action not in _ACTIONS:
            continue
        theme = str(suggestion.get("theme") or "").strip() or TRASH_THEME
        confidence = int(round(float(suggestion.get("confidence") or 0.0) * 100))
        confidence = max(0, min(100, confidence))
        verdicts.append(
            ClassifierVerdict(
                lip=lip,
                theme=theme,
                action=action,
                confidence=confidence,
                model=MODEL_NAME,
                text=text,
                url=str(post.get("url") or ""),
                region_code=region,
                reasoning=f"ZernoSP: {action} ({confidence}%), тема: {theme}",
            )
        )
    return {
        "verdicts": verdicts,
        "failures": [],
        "problems": [],
        "chunks": 1 if posts else 0,
        "tokens": 0,
        "skipped_no_text": skipped_no_text,
    }


def classify_posts(
    posts: Sequence[Dict[str, Any]],
    *,
    region_code: str = "",
) -> Dict[str, Any]:
    """Вердикты ZernoSP в форме результата ``headless.classify_posts``.

    Никогда не бросает: ошибка/отсутствие модели — пустой список и причина в
    ``failures`` (fail-open на стороне вызывающего).
    """
    run: Dict[str, Any] = {
        "verdicts": [],
        "failures": [],
        "problems": [],
        "chunks": 0,
        "tokens": 0,
        "skipped_no_text": 0,
    }
    if not posts:
        return run
    try:
        from modules.classifier.zerne.hook import load_cached
        from modules.classifier.zerne.sortpost import ZernoSP

        net: Optional[Any] = load_cached()
        if net is None or not isinstance(net, ZernoSP):
            run["failures"].append("zerne: модель ZernoSP не загружена")
            return run
    except Exception as exc:  # noqa: BLE001 — движок не точка отказа
        logger.warning("ZernoSP-движок: модель не загрузилась: %s: %s", type(exc).__name__, exc)
        run["failures"].append(f"zerne: {type(exc).__name__}: {exc}")
        return run
    try:
        return verdicts_from_net(posts, region_code, net)
    except Exception as exc:  # noqa: BLE001 — движок не точка отказа
        logger.warning("ZernoSP-движок: сбой классификации: %s: %s", type(exc).__name__, exc)
        run["failures"].append(f"zerne: {type(exc).__name__}: {exc}")
        return run


__all__ = [
    "ENGINE_SOURCE",
    "MODEL_NAME",
    "classify_posts",
    "engine_enabled",
    "verdicts_from_net",
]
