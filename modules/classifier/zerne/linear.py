"""Линейная ЗЕРНО — перцептрон по хешированным признакам.

Почему появилась: счётчиковая модель (``net.py``) на 150 тыс. постов дала
96 % точности лишь на 8 % постов, а на 20 % покрытия — около 89 %. Тот же
набор признаков, сведённый в линейный перцептрон, на 35 тыс. постов дал 95 %
на 16 % покрытия: классы лучше разделяются весами, а не суммой подъёмов.

Модель — набор целых весов ``weights[класс][корзина]`` и смещений. Признаки
хешируются в ``buckets`` корзин (``gid & (buckets-1)``); в корзину идут буквы,
форма, слова, биграммы слов и несколько признаков длины. Хеш устойчив
(``crc32``), всё на стандартной библиотеке. Модель — единицы-десятки мегабайт
при 10^6 корзин, обучение — перцептрон, предсказание — сумма весов по
признакам поста.
"""

from __future__ import annotations

import base64
import json
import math
import os
import re
import tempfile
import zlib
from array import array
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from modules.classifier.zerne.grains import MAX_GRAIN_REPEAT, grains
from modules.classifier.zerne.net import (
    HEAD_ACTION,
    HEAD_THEME,
    SILENT_THRESHOLD,
    TRASH_THEME,
    Decision,
)

FORMAT = "zerne-linear/1"
DEFAULT_BUCKETS = 1 << 20
WEIGHT_LIMIT = 30000

_MASK = (1 << 20) - 1
_BIGRAM_OFFSET = (1 << 21) + (1 << 20)
_SHAPE_OFFSET = _BIGRAM_OFFSET + (1 << 20)
_WORD_RE = re.compile(r"[^\W\d_]{3,}", re.UNICODE)
_SEED_B = zlib.crc32(b"B")
_SEED_F = zlib.crc32(b"F")


def _hash(text: str, seed: int, offset: int) -> int:
    return (zlib.crc32(text.encode("utf-8"), seed) & _MASK) + offset


def _shape_features(text: str) -> Dict[int, int]:
    counts: Dict[int, int] = {}
    cut = text[:900]
    words = _WORD_RE.findall(cut.lower())
    for a, b in zip(words, words[1:]):
        gid = _hash(a + " " + b, _SEED_B, _BIGRAM_OFFSET)
        counts[gid] = counts.get(gid, 0) + 1
    digits = sum(ch.isdigit() for ch in cut)
    upper = sum(ch.isupper() for ch in cut)
    emojis = sum(1 for ch in cut if ord(ch) > 127 and not ch.isalpha())

    def bucket(value: int, limit: int = 15) -> int:
        return min(limit, max(0, int(math.log2(value + 1))))

    features = {
        "len": bucket(len(text)),
        "digits": bucket(digits),
        "upper": bucket(upper),
        "emoji": bucket(emojis),
        "url": 1 if "http://" in cut.lower() or "https://" in cut.lower() else 0,
        "phone": 1 if re.search(r"\+?\d[\d\s\-()]{7,}\d", cut) else 0,
        "words": bucket(len(words)),
    }
    for name, value in features.items():
        gid = _hash(f"{name}:{value}", _SEED_F, _SHAPE_OFFSET)
        counts[gid] = counts.get(gid, 0) + 1
    return counts


def feature_counts(text: str, buckets: int) -> Dict[int, int]:
    """Признаки поста, сведённые в корзины: корзина → повтор (не больше 2)."""
    merged: Dict[int, int] = {}
    all_counts = grains(text)
    # Пока только базовые гранулы: биграммы/форма на замере 24.12 не дали
    # прироста линейной модели (в отличие от счётчиковой).
    for gid, value in all_counts.items():
        bucket = gid & (buckets - 1)
        merged[bucket] = merged.get(bucket, 0) + (
            value if value < MAX_GRAIN_REPEAT else MAX_GRAIN_REPEAT
        )
    return merged


class LinearHead:
    def __init__(
        self,
        name: str,
        buckets: int,
        classes: Optional[Sequence[str]] = None,
        thresholds: Optional[Sequence[float]] = None,
        weights: Optional[Sequence[array]] = None,
        biases: Optional[Sequence[int]] = None,
    ) -> None:
        self.name = name
        self.buckets = buckets
        self.classes: List[str] = list(classes or [])
        self.thresholds: List[float] = [float(v) for v in (thresholds or [])]
        self.weights: List[array] = list(weights or [])
        self.biases: List[int] = list(biases or [])

    def add_class(self, name: str, threshold: float = 0.0) -> int:
        if name in self.classes:
            return self.classes.index(name)
        self.classes.append(name)
        self.thresholds.append(float(threshold))
        self.weights.append(array("h", [0]) * self.buckets)
        self.biases.append(0)
        return len(self.classes) - 1

    def scores(self, counts: Dict[int, int]) -> List[float]:
        out: List[float] = []
        for index, weights in enumerate(self.weights):
            score = self.biases[index]
            for bucket, value in counts.items():
                score += weights[bucket] * value
            out.append(score)
        return out

    def top(self, scores: Sequence[float]) -> List[int]:
        return sorted(range(len(scores)), key=lambda i: (-scores[i], i))

    def active(self) -> List[int]:
        return [
            index for index, threshold in enumerate(self.thresholds) if threshold < SILENT_THRESHOLD
        ]

    def observe(self, class_index: int, counts: Dict[int, int], *, weight: int = 1) -> int:
        """Один шаг перцептрона по признакам-корзинам поста."""
        if not self.classes:
            return 0
        scores = self.scores(counts)
        order = self.top(scores)
        pred = order[0]
        if pred == class_index:
            return 0
        true_w = self.weights[class_index]
        pred_w = self.weights[pred]
        for bucket, value in counts.items():
            true_w[bucket] = max(-WEIGHT_LIMIT, min(WEIGHT_LIMIT, true_w[bucket] + value * weight))
            pred_w[bucket] = max(-WEIGHT_LIMIT, min(WEIGHT_LIMIT, pred_w[bucket] - value * weight))
        self.biases[class_index] += weight
        self.biases[pred] -= weight
        return len(counts)


class LinearZerne:
    """Две линейные головы (действие и тема) над хешированными признаками."""

    def __init__(self, *, buckets: int = DEFAULT_BUCKETS, margin: float = 0.0) -> None:
        self.buckets = int(buckets)
        self.margin = float(margin)
        self.heads: Dict[str, LinearHead] = {
            HEAD_ACTION: LinearHead(HEAD_ACTION, self.buckets),
            HEAD_THEME: LinearHead(HEAD_THEME, self.buckets),
        }
        self.stats: Dict[str, int] = {}

    # --- совместимость с интерфейсом счётчиковой модели --------------------

    def feature_counts(self, text: str) -> Dict[int, int]:
        return feature_counts(text, self.buckets)

    def add_class(self, head_name: str, name: str, threshold: float = 0.0) -> int:
        head = self.heads[head_name]
        index = head.add_class(name, threshold)
        self.stats["classes_added"] = self.stats.get("classes_added", 0) + 1
        return index

    def set_threshold(self, head_name: str, class_name: str, threshold: float) -> None:
        head = self.heads[head_name]
        if class_name in head.classes:
            head.thresholds[head.classes.index(class_name)] = float(threshold)

    def decide(self, text: str) -> Decision:
        counts = self.feature_counts(text)
        decision = Decision()
        action_head = self.heads[HEAD_ACTION]
        active = action_head.active()
        if active:
            scores = action_head.scores(counts)
            order = sorted(active, key=lambda index: (-scores[index], index))
            best = order[0]
            second = order[1] if len(order) > 1 else None
            margin = scores[best] - (scores[second] if second is not None else 0.0)
            decision.action_score = scores[best]
            threshold = action_head.thresholds[best] + self.margin
            if margin <= 0 or margin < threshold:
                decision.reasons.append(
                    f"запас {margin:.2f} ниже порога {threshold:.2f} — сеть не решила"
                )
            else:
                decision.action = action_head.classes[best]
                decision.confident = True

        theme_head = self.heads[HEAD_THEME]
        theme_active = theme_head.active()
        if theme_active and decision.action == "publish":
            tscores = theme_head.scores(counts)
            torder = sorted(theme_active, key=lambda index: (-tscores[index], index))
            tbest = torder[0]
            tsecond = torder[1] if len(torder) > 1 else None
            tmargin = tscores[tbest] - (tscores[tsecond] if tsecond is not None else 0.0)
            decision.theme_score = tscores[tbest]
            tthreshold = theme_head.thresholds[tbest] + self.margin
            if tmargin <= 0 or tmargin < tthreshold:
                decision.reasons.append(
                    f"тема не определена: запас {tmargin:.2f} ниже порога {tthreshold:.2f}"
                )
            else:
                decision.theme = theme_head.classes[tbest]
        elif decision.action and decision.action != "publish":
            decision.theme = TRASH_THEME
        return decision

    def learn_text(self, text: str, action: str, theme: str = "") -> Dict[str, int]:
        counts = self.feature_counts(text)
        report: Dict[str, int] = {}
        if action and action in self.heads[HEAD_ACTION].classes:
            index = self.heads[HEAD_ACTION].classes.index(action)
            report["action"] = self.heads[HEAD_ACTION].observe(index, counts)
            self.stats["learns"] = self.stats.get("learns", 0) + 1
        if action == "publish" and theme and theme not in ("", TRASH_THEME):
            head = self.heads[HEAD_THEME]
            if theme not in head.classes:
                self.add_class(HEAD_THEME, theme)
            report["theme"] = head.observe(head.classes.index(theme), counts)
        return report

    def prune(self, *args: Any, **kwargs: Any) -> int:
        return 0

    def observe_unclaimed(self, text: str, example: str = "") -> None:
        return None

    # --- порог ------------------------------------------------------------

    def calibrate(
        self,
        samples: Iterable[Tuple[str, str]],
        head_name: str,
        *,
        target_accuracy: float = 0.90,
    ) -> Dict[str, float]:
        head = self.heads[head_name]
        if not head.classes:
            return {}
        prepared = [(self.feature_counts(text), label) for text, label in samples]
        if not prepared:
            return {}
        total = len(prepared)
        label_counts: Dict[str, int] = {}
        for _counts, label in prepared:
            label_counts[label] = label_counts.get(label, 0) + 1
        baseline = max(label_counts.values()) / total if label_counts else 0.0
        required = max(float(target_accuracy), baseline)

        rows: List[Tuple[float, bool]] = []
        for counts, label in prepared:
            scores = head.scores(counts)
            order = head.top(scores)
            best = order[0]
            second = order[1] if len(order) > 1 else None
            margin = scores[best] - (scores[second] if second is not None else 0.0)
            rows.append((margin, head.classes[best] == label))

        groups: Dict[float, List[int]] = {}
        for margin, right in rows:
            bucket = groups.setdefault(margin, [0, 0])
            bucket[0] += 1
            bucket[1] += 1 if right else 0
        points: List[Tuple[float, float, float]] = []
        seen = correct = 0
        for margin in sorted(groups, reverse=True):
            size, right = groups[margin]
            seen += size
            correct += right
            points.append((float(margin), seen / total, correct / seen))
        best_meeting = None
        for point in points:
            if point[2] >= required and (best_meeting is None or point[1] > best_meeting[1]):
                best_meeting = point
        chosen_point = best_meeting
        if chosen_point is None:
            for fallback in (max(baseline, required - 0.05), baseline):
                candidates = [point for point in points if point[2] >= fallback]
                if candidates:
                    chosen_point = max(candidates, key=lambda point: point[1])
                    break
        if chosen_point is None:
            chosen_point = (SILENT_THRESHOLD, 0.0, 0.0)
        threshold, coverage, accuracy = chosen_point
        for index in range(len(head.classes)):
            head.thresholds[index] = threshold
        chosen = {name: threshold for name in head.classes}
        self.stats[f"accuracy_{head_name}"] = round(accuracy, 4)
        self.stats[f"coverage_{head_name}"] = round(coverage, 4)
        self.stats[f"baseline_{head_name}"] = round(baseline, 4)
        self.stats[f"target_{head_name}"] = round(required, 4)
        if threshold >= SILENT_THRESHOLD:
            self.stats[f"silenced_{head_name}"] = 1
        self.stats[f"threshold_{head_name}"] = len(chosen)
        self.stats[f"samples_{head_name}"] = total
        return chosen

    # --- хранение ---------------------------------------------------------

    def save(self, path: Optional[Path] = None) -> Path:
        target = Path(path) if path else default_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        heads: Dict[str, Any] = {}
        for name, head in self.heads.items():
            blobs = []
            for weights in head.weights:
                raw = weights.tobytes()
                blobs.append(base64.b64encode(zlib.compress(raw, 6)).decode("ascii"))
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
                "margin": self.margin,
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
    def load(cls, path: Optional[Path] = None) -> Optional["LinearZerne"]:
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
            margin=float(payload.get("margin", 1.0)),
        )
        for name, raw in (payload.get("heads") or {}).items():
            head = LinearHead(name, net.buckets)
            head.classes = list(raw.get("classes") or [])
            head.thresholds = [float(v) for v in raw.get("thresholds") or []]
            head.biases = [int(v) for v in raw.get("biases") or []]
            head.weights = []
            for blob in raw.get("weights") or []:
                data = zlib.decompress(base64.b64decode(blob))
                values = array("h")
                values.frombytes(data)
                head.weights.append(values)
            net.heads[name] = head
        net.stats = dict(payload.get("stats") or {})
        return net

    def __getstate__(self) -> Dict[str, Any]:
        return {
            "buckets": self.buckets,
            "margin": self.margin,
            "stats": self.stats,
            "heads": {
                name: {
                    "classes": head.classes,
                    "thresholds": head.thresholds,
                    "biases": head.biases,
                    "weights": [w.tobytes() for w in head.weights],
                }
                for name, head in self.heads.items()
            },
        }


def default_path() -> Path:
    env = os.getenv("ZERNE_MODEL_PATH")
    if env:
        return Path(env)
    root = Path(__file__).resolve().parents[3]
    return root / "classifier_run" / "zerne" / "model.zrn"


__all__ = [
    "DEFAULT_BUCKETS",
    "FORMAT",
    "LinearHead",
    "LinearZerne",
    "default_path",
    "feature_counts",
]
