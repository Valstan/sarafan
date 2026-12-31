"""ЗЕРНО-ДисКатегория (ZernoDC): категоризация сообществ-доноров.

**Задача.** По карточке сообщества (название, описание, последние посты)
определить одну из категорий донора: `admin`, `novost`, `reklama`, `sosed`,
`kultura`, `sport`, `detsad`, `proisshestviya`, `molodezh`, `nauka`,
`promyshlennost`, `selhoz`, `zdorovie`, `zhkh`, `priroda`, `union`, `other`.

Это тот же класс моделей, что и ZernoSP: линейная логистика (softmax) над
хешированными признаками, `int16`-веса, один файл модели. Отличие — вход не
пост, а карточка сообщества, и голова одна — категория. Признаки: слова,
биграммы и маркеры из `FeatureSpace` плюс символьные n-граммы (`grain_ids`)
из названия и последних постов; всё в одном хеш-пространстве корзин.

**Уверенность — из отрыва, а не из softmax.** Softmax этой модели
переуверен (вероятность >0.9 почти на всех постах при точности ~74 %).
Поэтому в модель пишется калибровка `p(correct) = sigmoid(a * margin/scale + b)`,
подобранная на калибровочной выборке: `margin = top1 - top2`. По замеру
31.12.2026 верхние 20 % по отрыву дают ~97 % точности, верхние 50 % — ~93 %,
при общей точности ~74 %. Порог дрейфа категории в discovery должен быть
консервативным (см. `ZERNE_DISCOVERY_DRIFT_THRESHOLD`).

**Формат** `zernodc/1`: JSON-шапка + `base64(zlib(int16))` весов; запись
атомарная. Метаданные сообществ в модель не входят — вход самодостаточен.
"""

from __future__ import annotations

import base64
import json
import math
import os
import tempfile
import threading
import zlib
from array import array
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from modules.classifier.zerne.grains import grain_ids
from modules.classifier.zerne.sortpost import (
    COMPRESSION_LEVEL,
    DEFAULT_ALPHA,
    FeatureSpace,
    LinearHead,
)

FORMAT = "zernodc/1"
MODEL_NAME = "ZernoDC"
DEFAULT_BUCKETS = 1 << 17
DEFAULT_LOSS = "softmax"
CHAR_WEIGHT = 0.5
MAX_RECENT_POSTS = 10

DEFAULT_CLASSES: Tuple[str, ...] = (
    "admin",
    "novost",
    "reklama",
    "sosed",
    "kultura",
    "sport",
    "detsad",
    "proisshestviya",
    "molodezh",
    "nauka",
    "promyshlennost",
    "selhoz",
    "zdorovie",
    "zhkh",
    "priroda",
    "union",
    "other",
)

#: Кэш открытой модели: путь → (модель, время изменения файла).
_CACHE: Dict[str, Tuple["ZernoDC", float]] = {}
_LOCK = threading.Lock()


def build_text(
    name: str,
    description: Optional[str] = None,
    recent_posts: Optional[Sequence[str]] = None,
) -> str:
    """Текст карточки сообщества: название, описание, последние посты."""
    parts: List[str] = [str(name or "").strip()]
    if description:
        parts.append(str(description).strip()[:600])
    for post in list(recent_posts or [])[:MAX_RECENT_POSTS]:
        text = str(post or "").strip()
        if text:
            parts.append(text[:250])
    return "\n".join(part for part in parts if part)


def default_path() -> Path:
    env = os.getenv("ZERNE_DISCOVERY_MODEL_PATH")
    if env:
        return Path(env)
    root = Path(__file__).resolve().parents[3]
    return root / "classifier_run" / "zerne" / "discovery.zrn"


def _softmax(scores: Sequence[float]) -> List[float]:
    if not scores:
        return []
    best = max(scores)
    exps = [math.exp(value - best) for value in scores]
    total = sum(exps)
    return [value / total for value in exps]


def _margin(scores: Sequence[float]) -> float:
    if not scores:
        return 0.0
    ordered = sorted(scores, reverse=True)
    return float(ordered[0] - (ordered[1] if len(ordered) > 1 else 0.0))


def fit_margin_calibration(
    pairs: Sequence[Tuple[float, bool]],
    *,
    scale: float = 1000.0,
    iterations: int = 3000,
    learning_rate: float = 0.5,
) -> Optional[Dict[str, float]]:
    """Подобрать `p(correct) = sigmoid(a * margin/scale + b)` по калибровке."""
    if not pairs:
        return None
    scale = float(scale) or 1.0
    a = 0.0
    b = 0.0
    count = float(len(pairs))
    for _ in range(max(1, iterations)):
        grad_a = 0.0
        grad_b = 0.0
        for margin, correct in pairs:
            x = float(margin) / scale
            z = max(-30.0, min(30.0, a * x + b))
            prob = 1.0 / (1.0 + math.exp(-z))
            error = prob - (1.0 if correct else 0.0)
            grad_a += error * x
            grad_b += error
        a -= learning_rate * grad_a / count
        b -= learning_rate * grad_b / count
    return {"a": round(a, 6), "b": round(b, 6), "scale": scale}


def _calibrated_confidence(margin: float, calibration: Optional[Dict[str, float]]) -> float:
    if not calibration:
        return 0.0
    scale = float(calibration.get("scale") or 1.0) or 1.0
    z = float(calibration.get("a") or 0.0) * (float(margin) / scale) + float(
        calibration.get("b") or 0.0
    )
    z = max(-30.0, min(30.0, z))
    return 100.0 / (1.0 + math.exp(-z))


class ZernoDC:
    """Линейная softmax-модель категории сообщества."""

    def __init__(
        self,
        *,
        buckets: int = DEFAULT_BUCKETS,
        classes: Optional[Sequence[str]] = None,
        loss: str = DEFAULT_LOSS,
        margin_calibration: Optional[Dict[str, float]] = None,
    ) -> None:
        self.buckets = int(buckets)
        self.loss = loss
        self.space = FeatureSpace(self.buckets, owners={}, regions={})
        self.head = LinearHead("category", self.buckets, loss=loss)
        for name in classes or DEFAULT_CLASSES:
            self.head.add_class(str(name), 0.0)
        self.stats: Dict[str, Any] = {}
        self.margin_calibration: Optional[Dict[str, float]] = (
            dict(margin_calibration) if margin_calibration else None
        )

    @property
    def classes(self) -> List[str]:
        return list(self.head.classes)

    def features(self, text: str, context: Optional[Dict[str, Any]] = None) -> Dict[int, float]:
        feats = self.space.features(text or "", context or {})
        for gid in grain_ids(text or ""):
            bucket = gid & (self.buckets - 1)
            feats[bucket] = feats.get(bucket, 0.0) + CHAR_WEIGHT
        return feats

    def _scores(self, text: str, context: Optional[Dict[str, Any]] = None) -> List[float]:
        return self.head.scores(self.features(text, context))

    def assess(self, text: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Категория, уверенность (0–100) и отрыв лучшей оценки от второй."""
        scores = self._scores(text, context)
        probs = (
            _softmax(scores) if self.loss != "ovr" else self.head.probabilities_from_scores(scores)
        )
        best = max(range(len(probs)), key=lambda index: probs[index]) if probs else 0
        category = self.head.classes[best] if self.head.classes else "other"
        margin = _margin(scores)
        raw_confidence = float(probs[best]) * 100.0 if probs else 0.0
        confidence = (
            _calibrated_confidence(margin, self.margin_calibration)
            if self.margin_calibration
            else raw_confidence
        )
        confidence = max(0.0, min(100.0, confidence))
        return {
            "category": category,
            "confidence": round(confidence, 1),
            "margin": round(margin, 2),
            "reasoning": "ZernoDC: %s (%d%%)" % (category, int(round(confidence))),
        }

    def train_example(
        self,
        text: str,
        category: str,
        context: Optional[Dict[str, Any]] = None,
        *,
        learning_rate: Optional[float] = None,
        alpha: float = DEFAULT_ALPHA,
        weight: float = 1.0,
    ) -> int:
        if category not in self.head.classes:
            self.head.add_class(category, 0.0)
        feats = self.features(text, context)
        return self.head.train_step(
            self.head.classes.index(category),
            feats,
            learning_rate=learning_rate,
            alpha=alpha,
            weight=weight,
        )

    def save(self, path: Optional[Path] = None) -> Path:
        target = Path(path) if path else default_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        self.head.quantize()
        weights = [
            base64.b64encode(zlib.compress(item.tobytes(), COMPRESSION_LEVEL)).decode("ascii")
            for item in self.head.weights
        ]
        payload = {
            "format": FORMAT,
            "buckets": self.buckets,
            "loss": self.loss,
            "classes": list(self.head.classes),
            "weights": weights,
            "biases": [float(value) for value in self.head.biases],
            "stats": dict(self.stats),
            "margin_calibration": self.margin_calibration,
        }
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        handle, tmp_name = tempfile.mkstemp(
            dir=str(target.parent), prefix=target.name, suffix=".tmp"
        )
        try:
            with os.fdopen(handle, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, str(target))
        except BaseException:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        return target

    @classmethod
    def load(cls, path: Optional[Path] = None) -> Optional["ZernoDC"]:
        target = Path(path) if path else default_path()
        if not target.is_file():
            return None
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        if payload.get("format") != FORMAT:
            return None
        classes = list(payload.get("classes") or DEFAULT_CLASSES)
        net = cls(
            buckets=int(payload.get("buckets") or DEFAULT_BUCKETS),
            classes=classes,
            loss=str(payload.get("loss") or DEFAULT_LOSS),
            margin_calibration=payload.get("margin_calibration"),
        )
        weights: List[array] = []
        for blob in payload.get("weights") or []:
            data = zlib.decompress(base64.b64decode(blob))
            values = array("h")
            values.frombytes(data)
            weights.append(values)
        net.head.weights = weights
        net.head.quantized = True
        biases = [float(value) for value in (payload.get("biases") or [])]
        if biases:
            net.head.biases = biases
        net.stats = dict(payload.get("stats") or {})
        return net


def load_cached(path: Optional[Path] = None) -> Optional[ZernoDC]:
    target = Path(path) if path else default_path()
    try:
        mtime = target.stat().st_mtime
    except OSError:
        return None
    key = str(target)
    with _LOCK:
        cached = _CACHE.get(key)
        if cached and cached[1] == mtime:
            return cached[0]
    net = ZernoDC.load(target)
    if net is None:
        return None
    with _LOCK:
        _CACHE[key] = (net, mtime)
    return net


def forget_cache(path: Optional[Path] = None) -> None:
    target = Path(path) if path else default_path()
    with _LOCK:
        _CACHE.pop(str(target), None)


__all__ = [
    "CHAR_WEIGHT",
    "DEFAULT_BUCKETS",
    "DEFAULT_CLASSES",
    "FORMAT",
    "MODEL_NAME",
    "ZernoDC",
    "build_text",
    "default_path",
    "fit_margin_calibration",
    "forget_cache",
    "load_cached",
]
