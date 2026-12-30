"""Очередь чистки меток ZernoSP: спорные вердикты для оператора.

**Что это.** Офлайн-проход по корпусу находит посты, где ZernoSP уверенно
спорит с текущей меткой (действие или тема), и складывает их в очередь.
Оператор разбирает очередь в ленте ``/classifier`` в режиме «чистка меток»;
его правка идёт в обычный ``classification_corrections`` и дальше в обучение.

**Почему не автоматом.** Метка — это решение человека или большой модели, а
ZernoSP сама может ошибаться; переписывать метки без подтверждения оператора
значило бы учить сеть на собственных ошибках. Очередь только расставляет
подозрительные места по приоритету.

**Приоритет.** Сначала самые уверенные расхождения (``score`` = уверенность
ZernoSP); при равенстве — по lip, чтобы порядок был стабильным.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

DEFAULT_QUEUE_NAME = "cleaning_queue.json"
DEFAULT_MIN_CONFIDENCE = 0.8


def queue_path() -> Path:
    """Путь к очереди: env ``ZERNE_CLEANING_QUEUE`` или рядом с моделью."""
    env = os.getenv("ZERNE_CLEANING_QUEUE")
    if env:
        return Path(env)
    root = Path(__file__).resolve().parents[3]
    return root / "classifier_run" / "zerne" / DEFAULT_QUEUE_NAME


def _norm_action(value: Any) -> str:
    return str(value or "").strip().lower()


def build_candidates(
    posts: Sequence[Any],
    net: Any,
    *,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    max_items: int = 2000,
) -> List[Dict[str, Any]]:
    """Посты, где ZernoSP уверенно спорит с меткой.

    ``posts`` — объекты с полями ``lip``, ``text``, ``action``, ``theme``,
    ``region_code``, ``context`` (``LabeledPost`` или совместимые).
    """
    out: List[Dict[str, Any]] = []
    for post in posts:
        lip = str(getattr(post, "lip", "") or "")
        text = str(getattr(post, "text", "") or "")
        if not lip or not text.strip():
            continue
        context = {"region": getattr(post, "region_code", "") or "", "lip": lip}
        context.update(getattr(post, "context", {}) or {})
        suggestion = net.assess(text, context)
        if not suggestion.get("action"):
            continue
        confidence = float(suggestion.get("confidence") or 0.0)
        if confidence < min_confidence:
            continue
        label_action = _norm_action(getattr(post, "action", ""))
        label_theme = str(getattr(post, "theme", "") or "")
        reason = ""
        if label_action and suggestion["action"] != label_action:
            reason = "action"
        elif label_action == "publish" and label_theme:
            if suggestion.get("theme") and suggestion["theme"] != label_theme:
                reason = "theme"
        if not reason:
            continue
        out.append(
            {
                "lip": lip,
                "region": getattr(post, "region_code", "") or "",
                "label_action": label_action,
                "label_theme": label_theme,
                "zerne_action": suggestion.get("action") or "",
                "zerne_theme": suggestion.get("theme") or "",
                "zerne_confidence": round(confidence, 4),
                "reason": reason,
                "score": round(confidence, 4),
            }
        )
    # Сначала расхождения по действию (ошибка publish/delete важнее темы),
    # внутри — по уверенности сети; при равенстве порядок стабилен по lip.
    out.sort(key=lambda item: (0 if item["reason"] == "action" else 1, -item["score"], item["lip"]))
    if max_items:
        out = out[:max_items]
    return out


def save_queue(
    items: Sequence[Dict[str, Any]],
    path: Optional[Path] = None,
    *,
    meta: Optional[Dict[str, Any]] = None,
) -> Path:
    target = Path(path) if path else queue_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "meta": meta or {},
        "items": list(items),
    }
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)
    return target


def load_queue(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    target = Path(path) if path else queue_path()
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = payload.get("items") if isinstance(payload, dict) else payload
    return [item for item in (items or []) if isinstance(item, dict) and item.get("lip")]


__all__ = [
    "DEFAULT_MIN_CONFIDENCE",
    "DEFAULT_QUEUE_NAME",
    "build_candidates",
    "load_queue",
    "queue_path",
    "save_queue",
]
