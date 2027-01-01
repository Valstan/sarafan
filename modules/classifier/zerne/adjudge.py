"""ЗЕРНО-Судья (ZernoAJ) — локальная микросеть детектора рекламных заявок.

**Зачем.** Нейросетевой судья ``modules/ad_cabinet/neural_classifier.py`` с
31.12.2026 не работает (MiniMax-пул исчерпан, DeepSeek 402), а ``AD_NEURAL_MODE``
выключен — серую зону решает алгоритм. ZernoAJ заменяет LLM: отвечает
``is_ad`` (предлагает ли автор коммерческое размещение) по тексту и оценке
алгоритма (score + причины).

**Чего не делает.** Не ведёт переписку и не судит предложки рекламной сети
(там другой контур — ``ad_network``). Модель бинарная: ``ad`` / ``not_ad``.

**Признаки.** Текст (слова, биграммы, маркеры, форма — как ZernoSP) +
контекст ``score`` (оценка алгоритма 0..9) и категории причин алгоритма
(контакт / ссылка / оффер / коммерческий скор / разбор сети).

**Формат ``zernoadj/1``.** JSON + int16-веса (zlib+base64); модель ~1 МБ,
для инференса только stdlib.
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

FORMAT = "zernoadj/1"

#: Корзин: классов мало (2), 2^18 — с запасом и ~1 МБ файла.
DEFAULT_BUCKETS = 1 << 18

CLASS_AD = "ad"
CLASS_NOT_AD = "not_ad"

WEIGHT_SCALE = 1000
WEIGHT_LIMIT = 32767

_OFFER_WORDS = (
    "реклам",
    "прайс",
    "размещ",
    "сотруднич",
    "бартер",
    "расценк",
    "коммерческ",
    "предлагаю услуг",
    "взаимопиар",
)


class AdJudgeFeatureSpace:
    """Признаки заявки: текст + score алгоритма + категории причин."""

    def __init__(self, buckets: int) -> None:
        self.buckets = int(buckets)
        self.mask = self.buckets - 1
        self.base = FeatureSpace(self.buckets)

    def features(self, text: str, context: Optional[Dict[str, Any]] = None) -> Dict[int, float]:
        context = context or {}
        feats: Dict[int, float] = dict(self.base.features(text or "", {}))
        raw: Dict[str, float] = {}
        score = context.get("score")
        if score is not None:
            try:
                bucket = max(0, min(9, int(score)))
            except (TypeError, ValueError):
                bucket = 0
            raw["score:" + str(bucket)] = 1.0
        reasons = context.get("reasons") or []
        blob = " ".join(str(r) for r in reasons).lower()
        if blob:
            if "контакт" in blob:
                raw["reason:contact"] = 1.0
            if "ссылк" in blob:
                raw["reason:link"] = 1.0
            if any(word in blob for word in _OFFER_WORDS):
                raw["reason:offer"] = 1.0
            if "commercial score" in blob:
                raw["reason:commercial"] = 1.0
            if "разбор сети" in blob:
                raw["reason:network"] = 1.0
        for key, value in raw.items():
            bucket = self.base.add(key)
            feats[bucket] = feats.get(bucket, 0.0) + value
        return feats


class AdJudgeNet:
    """Линейная микросеть: ``ad`` / ``not_ad``."""

    def __init__(self, *, buckets: int = DEFAULT_BUCKETS, loss: str = "ovr") -> None:
        self.buckets = int(buckets)
        self.loss = loss
        self.space = AdJudgeFeatureSpace(self.buckets)
        self.head = LinearHead("ad", self.buckets, loss=loss)
        self.stats: Dict[str, Any] = {}

    def add_class(self, name: str, threshold: float = 0.0) -> int:
        return self.head.add_class(name, threshold)

    def train_example(
        self,
        text: str,
        is_ad: bool,
        *,
        context: Optional[Dict[str, Any]] = None,
        learning_rate: Optional[float] = None,
        alpha: float = DEFAULT_ALPHA,
        weight: float = 1.0,
    ) -> int:
        name = CLASS_AD if is_ad else CLASS_NOT_AD
        if name not in self.head.classes:
            self.head.add_class(name)
        features = self.space.features(text, context)
        self.head.train_step(
            self.head.classes.index(name),
            features,
            learning_rate=learning_rate,
            alpha=alpha,
            weight=weight,
        )
        self.stats["learns"] = self.stats.get("learns", 0) + 1
        return len(features)

    def decide(self, text: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Вердикт: ``is_ad``, уверенность 0..1, класс."""
        features = self.space.features(text, context)
        head = self.head
        if not head.classes:
            return {"is_ad": False, "confidence": 0.0, "action": ""}
        scores = head.scores(features)
        order = head.top(scores)
        best = order[0]
        name = head.classes[best]
        probs = head.probabilities_from_scores(scores)
        confidence = probs[best] if probs else 0.0
        return {
            "is_ad": name == CLASS_AD,
            "confidence": round(float(confidence), 4),
            "action": name,
        }

    def save(self, path: Optional[Path] = None) -> Path:
        target = Path(path) if path else default_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        self.head.quantize()
        blobs = []
        for weights in self.head.weights:
            raw = weights.tobytes()
            blobs.append(base64.b64encode(zlib.compress(raw, COMPRESSION_LEVEL)).decode("ascii"))
        payload = json.dumps(
            {
                "format": FORMAT,
                "buckets": self.buckets,
                "loss": self.loss,
                "stats": dict(self.stats),
                "classes": list(self.head.classes),
                "thresholds": list(self.head.thresholds),
                "biases": list(self.head.biases),
                "weights": blobs,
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
    def load(cls, path: Optional[Path] = None) -> Optional["AdJudgeNet"]:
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
        head = LinearHead(
            "ad",
            net.buckets,
            classes=payload.get("classes") or [],
            thresholds=payload.get("thresholds") or [],
            biases=payload.get("biases") or [],
            quantized=True,
            loss=net.loss,
        )
        weights: List[array] = []
        for blob in payload.get("weights") or []:
            data = zlib.decompress(base64.b64decode(blob))
            values = array("h")
            values.frombytes(data)
            weights.append(values)
        head.weights = weights
        net.head = head
        net.stats = dict(payload.get("stats") or {})
        return net


_CACHE: Dict[str, tuple] = {}


def load_cached(path: Optional[Path] = None) -> Optional[AdJudgeNet]:
    """Загрузить модель с кэшем по mtime (как у ZernoSP)."""
    target = Path(path) if path else default_path()
    try:
        mtime = target.stat().st_mtime
    except OSError:
        return None
    key = str(target)
    cached = _CACHE.get(key)
    if cached and cached[1] == mtime:
        return cached[0]
    net = AdJudgeNet.load(target)
    if net is None:
        return None
    _CACHE[key] = (net, mtime)
    return net


def default_path() -> Path:
    env = os.getenv("ZERNE_ADJ_MODEL_PATH")
    if env:
        return Path(env)
    root = Path(__file__).resolve().parents[3]
    return root / "classifier_run" / "zerne" / "adjudge.zrn"


__all__ = [
    "AdJudgeFeatureSpace",
    "AdJudgeNet",
    "CLASS_AD",
    "CLASS_NOT_AD",
    "DEFAULT_BUCKETS",
    "FORMAT",
    "default_path",
    "load_cached",
]
