"""ЗЕРНО-Конвейер (ZernoCV) — локальная микросеть LLM-стадии конвейера сайтов.

**Зачем.** LLM-стадия конвейера (``modules/conveyor/classify.py``) с 31.12.2026
молчит: пул MiniMax исчерпан, DeepSeek отдаёт 402. В журнале
``conveyor_deliveries`` накопилось 200 ``failed`` без вердикта (166 ждут
движка), сайты голодные. Микросеть закрывает классификационную часть:
**брать ли пост сайту** (accept/reject) и **в какую рубрику** его положить.

**Чего она НЕ делает.** Не переписывает текст и не придумывает заголовок —
это генерация, линейной микросети она не по силам (решение владельца 31.12).
Для принятого поста заголовок — первая строка/предложение поста, текст —
исходный текст. Редактура LLM (эмодзи, абзацы, опечатки) теряется; это
осознанная цена локального движка, зафиксированная в разборе задания.

**Устройство.** Линейные головы над хешированными признаками (как ZernoSP):
слова/биграммы/маркеры/форма поста + контекст ``site``, ``theme``, ``media``.
Голова ``action`` — accept/reject; голова ``section`` — рубрика сайта, классы
хранятся как ``<site>:<slug>`` (``__none__`` — «без рубрики»).

**Формат ``zernocnv/1``.** Шапка JSON + int16-веса (zlib+base64), как у
ZernoSP; для инференса достаточно stdlib и файла модели.

**Границы.** Модель не знает правил сайта из ``rules/<site>.md`` (они для
LLM); она учится на вердиктах, которые LLM уже вынес. Для сайтов без
достаточного числа вердиктов модель не обучается — остаётся старый путь.
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import zlib
from array import array
from pathlib import Path
from typing import Any, Dict, List, Optional

from modules.classifier.zerne.sortpost import (
    COMPRESSION_LEVEL,
    DEFAULT_ALPHA,
    FeatureSpace,
    LinearHead,
)

FORMAT = "zernocnv/1"

#: Корзин в хеш-пространстве. 2^18 = 262 144: классов (action + section) ~40,
#: веса int16 → ~20 МБ; меньше, чем 2^21 у ZernoSP (там 12 классов).
DEFAULT_BUCKETS = 1 << 18

#: Имена голов.
HEAD_ACTION = "action"
HEAD_SECTION = "section"

#: Пустая рубрика как класс.
NO_SECTION = "__none__"

WEIGHT_SCALE = 1000
WEIGHT_LIMIT = 32767


class ConveyorFeatureSpace:
    """Признаки поста конвейера: текст + сайт + тема сводки + медиа."""

    def __init__(self, buckets: int) -> None:
        self.buckets = int(buckets)
        self.mask = self.buckets - 1
        self.base = FeatureSpace(self.buckets)

    def features(self, text: str, context: Optional[Dict[str, Any]] = None) -> Dict[int, float]:
        """Корзина → вес признака."""
        context = context or {}
        # Текстовые признаки ZernoSP (слова, биграммы, маркеры, форма, длина).
        # Контекст owner/region пустой: у конвейера своя география (site/theme).
        feats: Dict[int, float] = dict(self.base.features(text or "", {}))
        raw: Dict[str, float] = {}
        site = str(context.get("site") or "").strip().lower()
        theme = str(context.get("theme") or "").strip().lower()
        owner = str(context.get("owner") or "").strip()
        region = str(context.get("region") or "").strip().lower()
        if site:
            raw["site:" + site] = 1.0
        if theme:
            raw["theme:" + theme] = 1.0
        if site and theme:
            raw["st:" + site + ":" + theme] = 1.0
        if owner:
            raw["owner:" + owner] = 1.0
            if site:
                raw["owner_site:" + owner + ":" + site] = 1.0
            if theme:
                raw["owner_theme:" + owner + ":" + theme] = 1.0
        if region:
            raw["region:" + region] = 1.0
        sp_action = str(context.get("sp_action") or "").strip().lower()
        sp_theme = str(context.get("sp_theme") or "").strip().lower()
        if sp_action:
            raw["sp_action:" + sp_action] = 1.0
            if site:
                raw["sp_site:" + sp_action + ":" + site] = 1.0
        if sp_theme:
            raw["sp_theme:" + sp_theme] = 1.0
        for hint in context.get("section_hints") or []:
            raw["hint:" + site + ":" + str(hint).lower()] = 1.0
        media = context.get("media") or []
        kinds = sorted({str(m.get("type")) for m in media if isinstance(m, dict) and m.get("type")})
        if kinds:
            raw["media:" + ",".join(kinds)] = 1.0
        for key, value in raw.items():
            bucket = self.base.add(key)
            feats[bucket] = feats.get(bucket, 0.0) + value
        return feats


class ConveyorNet:
    """Линейная микросеть конвейера: accept/reject + рубрика сайта."""

    def __init__(self, *, buckets: int = DEFAULT_BUCKETS, loss: str = "ovr") -> None:
        self.buckets = int(buckets)
        self.loss = loss
        self.space = ConveyorFeatureSpace(self.buckets)
        self.heads: Dict[str, LinearHead] = {
            HEAD_ACTION: LinearHead(HEAD_ACTION, self.buckets, loss=loss),
            HEAD_SECTION: LinearHead(HEAD_SECTION, self.buckets, loss=loss),
        }
        self.stats: Dict[str, Any] = {}

    def add_class(self, head_name: str, name: str, threshold: float = 0.0) -> int:
        head = self.heads[head_name]
        return head.add_class(name, threshold)

    def train_example(
        self,
        text: str,
        action: str,
        section: str = "",
        *,
        context: Optional[Dict[str, Any]] = None,
        learning_rate: Optional[float] = None,
        alpha: float = DEFAULT_ALPHA,
        weight: float = 1.0,
    ) -> int:
        """Один пример: действие и (для accept) рубрика."""
        features = self.space.features(text, context)
        action_head = self.heads[HEAD_ACTION]
        if action not in action_head.classes:
            action_head.add_class(action)
        action_head.train_step(
            action_head.classes.index(action),
            features,
            learning_rate=learning_rate,
            alpha=alpha,
            weight=weight,
        )
        if action == "accept":
            site = str((context or {}).get("site") or "").strip().lower()
            slug = section or NO_SECTION
            name = f"{site}:{slug}" if site else slug
            head = self.heads[HEAD_SECTION]
            if name not in head.classes:
                head.add_class(name)
            head.train_step(
                head.classes.index(name),
                features,
                learning_rate=learning_rate,
                alpha=alpha,
                weight=weight,
            )
            self.stats["section_learns"] = self.stats.get("section_learns", 0) + 1
        self.stats["learns"] = self.stats.get("learns", 0) + 1
        return len(features)

    def decide(self, text: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Решение по посту: действие, рубрика, уверенность."""
        context = context or {}
        features = self.space.features(text, context)
        action_head = self.heads[HEAD_ACTION]
        if not action_head.classes:
            return {"action": "", "section": "", "confidence": 0.0, "section_confidence": 0.0}
        scores = action_head.scores(features)
        order = action_head.top(scores)
        action = action_head.classes[order[0]]
        probs = action_head.probabilities_from_scores(scores)
        confidence = probs[order[0]] if probs else 0.0
        section = ""
        section_confidence = 0.0
        if action == "accept":
            site = str(context.get("site") or "").strip().lower()
            head = self.heads[HEAD_SECTION]
            allowed = [
                index
                for index, name in enumerate(head.classes)
                if (not site) or name.startswith(site + ":")
            ]
            if allowed:
                sscores = head.scores(features)
                best = max(allowed, key=lambda index: (sscores[index], -index))
                name = head.classes[best]
                section = name.split(":", 1)[1] if ":" in name else name
                if section == NO_SECTION:
                    section = ""
                sprobs = head.probabilities_from_scores(sscores)
                section_confidence = sprobs[best] if sprobs else 0.0
        return {
            "action": action,
            "section": section,
            "confidence": round(float(confidence), 4),
            "section_confidence": round(float(section_confidence), 4),
        }

    def save(self, path: Optional[Path] = None) -> Path:
        target = Path(path) if path else default_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        for head in self.heads.values():
            head.quantize()
        heads: Dict[str, Any] = {}
        for name, head in self.heads.items():
            blobs = []
            for weights in head.weights:
                raw = weights.tobytes()
                blobs.append(
                    base64.b64encode(zlib.compress(raw, COMPRESSION_LEVEL)).decode("ascii")
                )
            heads[name] = {
                "classes": list(head.classes),
                "thresholds": list(head.thresholds),
                "biases": list(head.biases),
                "weights": blobs,
            }
        payload = json.dumps(
            {
                "format": FORMAT,
                "buckets": self.buckets,
                "loss": self.loss,
                "stats": dict(self.stats),
                "heads": heads,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        handle, tmp_name = tempfile.mkstemp(
            dir=str(target.parent), prefix=target.name, suffix=".tmp"
        )
        try:
            with os.fdopen(handle, "wb") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, str(target))
        except BaseException:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        return target

    @classmethod
    def load(cls, path: Optional[Path] = None) -> Optional["ConveyorNet"]:
        target = Path(path) if path else default_path()
        if not target.is_file():
            return None
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        if payload.get("format") != FORMAT:
            return None
        net = cls(
            buckets=int(payload.get("buckets", DEFAULT_BUCKETS)),
            loss=str(payload.get("loss") or "ovr"),
        )
        for name, raw in (payload.get("heads") or {}).items():
            head = LinearHead(
                name,
                net.buckets,
                classes=raw.get("classes") or [],
                thresholds=raw.get("thresholds") or [],
                biases=raw.get("biases") or [],
                quantized=True,
                loss=net.loss,
            )
            weights: List[array] = []
            for blob in raw.get("weights") or []:
                data = zlib.decompress(base64.b64decode(blob))
                values = array("h")
                values.frombytes(data)
                weights.append(values)
            head.weights = weights
            net.heads[name] = head
        net.stats = dict(payload.get("stats") or {})
        return net


def default_path() -> Path:
    env = os.getenv("ZERNE_CONVEYOR_MODEL_PATH")
    if env:
        return Path(env)
    root = Path(__file__).resolve().parents[3]
    return root / "classifier_run" / "zerne" / "conveyor.zrn"


__all__ = [
    "ConveyorFeatureSpace",
    "ConveyorNet",
    "DEFAULT_BUCKETS",
    "FORMAT",
    "HEAD_ACTION",
    "HEAD_SECTION",
    "NO_SECTION",
    "default_path",
]
