"""Рейтинговая сеть — вторая ЗЕРНО, ещё компактнее.

**Задача.** Сортировать посты по рейтинговым оценкам. На эту задачу в проекте
есть рукописная формула (``utils.post_utils.post_rating``): отклик, делённый на
охват в степени ``alpha``. Рукописная формула — это чужой вес, зашитый руками:
почему комментарий стоит двух лайков, а репост трёх, никто не проверял; это
договорённость, а не измерение.

**Сеть учит этот вес из данных.** Признаки — числа, а не символы: охват,
возраст поста, наличие медиа и длина текста. Цель — отклик (лайки + 2×комментария
+ 3×репоста), как в действующей формуле, но вес выбирается по данным, а не
задан руками.

**Почему она ещё компактнее.** Признаки квантуются в маленькие целые (log2 от
величины), и веса хранятся в фиксированном байтовом массиве: вся модель — 256
байт плюс шапка. Это не «маленькая нейросеть», это таблица «признак → вес»;
называть её нейросетью можно только с оговоркой, и оговорка здесь честная:
архитектура — линейная, обучение — дельта-правило.

**Чего сеть не делает.** Она не выдумывает рейтинг для постов без метрик:
пост с неизмеренными просмотрами уходит в хвост, как и сейчас (правило
``post_rating``: ``None`` — не ноль).
"""

from __future__ import annotations

import base64
import json
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from utils.post_utils import post_rating

#: Признаки: (имя, число значений, потолок квантования).
FEATURES: Tuple[Tuple[str, int, int], ...] = (
    ("views", 16, 15),  # log2(views + 1)
    ("likes", 16, 15),  # log2(likes + 1)
    ("comments", 16, 15),  # log2(comments + 1)
    ("reposts", 16, 15),  # log2(reposts + 1)
    ("age_hours", 16, 12),  # log2(часы + 1)
    ("media", 16, 1),  # есть ли вложения
    ("text_len", 16, 10),  # log2(символы + 1)
    ("engagement_rate", 16, 15),  # взвешенный отклик на 1000 просмотров
)

#: Ширина одного признака в идентификаторах гранул (степень двойки).
FEATURE_STRIDE = 16

#: Во сколько «ступенек» делится октава log2. Шаг выбран замером, а не на глаз:
#: на одном шаге на октаву ранговая корреляция сети против истинного отклика —
#: 0,512 (проверка на отложенных постах). База «просто по просмотрам» даёт
#: 0,549, то есть **сеть эту базу не обгоняет**: на живых метриках вторая
#: сеть как ранжировщик не годится (см. ADR-0031 и P300). Число названо
#: прямо, чтобы никто не решил, будто замер не сделан.
QUANT_STEPS = 1

#: Размер весовой таблицы: признаки × их значения.
WEIGHTS_SIZE = 256

#: Шаг обучения: насколько вес сдвигается за один пример.
LEARNING_STEP = 1

#: Потолок веса (в байтовой таблице — ±127).
WEIGHT_MIN = -120
WEIGHT_MAX = 120


def _bucket(value: Optional[float], cap: int) -> int:
    """Квантовать величину по log2 (по ``QUANT_STEPS`` шагов на октаву) и обрезать."""
    if value is None or value < 0:
        return 0
    if value <= 0:
        return 0
    bucket = int(math.log2(value + 1) * QUANT_STEPS)
    return bucket if bucket < cap else cap


@dataclass
class RatingFeatures:
    """Признаки поста для рейтинговой сети — все доступные метрики ВК.

    likes/comments/reposts добавлены в 23.12.2026: без них сеть видела только
    охват и возраст, а «успех» поста в ВК — это и вовлечённость тоже.
    """

    views: Optional[int]
    age_hours: Optional[float]
    has_media: bool
    text_len: int
    likes: Optional[int] = None
    comments: Optional[int] = None
    reposts: Optional[int] = None

    def engagement(self) -> int:
        return engagement(self.likes, self.comments, self.reposts)

    def engagement_rate(self) -> float:
        """Взвешенный отклик на 1000 просмотров (0, если охват не измерен)."""
        if self.views is None:
            return 0.0
        return self.engagement() / (int(self.views) + 1) * 1000.0

    def grains(self) -> List[int]:
        """Идентификаторы гранул-признаков.

        Потолки квантов — **ниже ширины признака** (``FEATURE_STRIDE``), иначе
        бакет «просмотров» наезжает на соседний признак и две разные величины
        получают один идентификатор гранулы.
        """
        values = (
            _bucket(self.views, 15),
            _bucket(self.likes, 15),
            _bucket(self.comments, 15),
            _bucket(self.reposts, 15),
            _bucket(self.age_hours, 12),
            1 if self.has_media else 0,
            _bucket(self.text_len, 10),
            _bucket(self.engagement_rate(), 15),
        )
        return [index * FEATURE_STRIDE + value for index, value in enumerate(values)]

    def to_dict(self) -> Dict[str, object]:
        return {
            "views": self.views,
            "likes": self.likes,
            "comments": self.comments,
            "reposts": self.reposts,
            "age_hours": self.age_hours,
            "has_media": self.has_media,
            "text_len": self.text_len,
            "engagement_rate": round(self.engagement_rate(), 2),
        }


def engagement(likes: Optional[int], comments: Optional[int], reposts: Optional[int]) -> int:
    """Отклик поста по формуле проекта (лайк + 2 комментария + 3 репоста)."""
    return (likes or 0) + (comments or 0) * 2 + (reposts or 0) * 3


def engagement_bucket(value: int) -> int:
    """Квант отклика по log2 — старая целевая величина (оставлена для совместимости)."""
    if value <= 0:
        return 0
    return int(math.log2(value + 1))


#: Показатель охвата в композитной оценке успеха — как у post_rating (alpha 0.25).
SUCCESS_ALPHA = 0.25


def success_score(
    views: Optional[int],
    likes: Optional[int],
    comments: Optional[int],
    reposts: Optional[int],
) -> Optional[float]:
    """Комплексная оценка успеха: (лайки + 2·комменты + 3·репосты) / (views+1)^0.25.

    Это действующая формула проекта; она учитывает и охват, и все три вида
    вовлечённости. None, если охват не измерен (как в post_rating).
    """
    return post_rating(views, likes, comments, reposts, alpha=SUCCESS_ALPHA)


def success_bucket(score: Optional[float], cutoffs: Sequence[float]) -> int:
    """Класс успеха по квантилям обучающей выборки: 0..len(cutoffs)."""
    if score is None:
        return 0
    for index, cutoff in enumerate(cutoffs):
        if score < cutoff:
            return index
    return len(cutoffs)


class RatingNet:
    """Линейная сеть отклика: 256 байт весов и ничего больше."""

    def __init__(self, cutoffs: Optional[Sequence[float]] = None) -> None:
        self.weights: List[int] = [0] * WEIGHTS_SIZE
        self.stats: Dict[str, int] = {}
        #: Границы классов успеха (квантили success_score обучающей выборки).
        self.cutoffs: List[float] = [float(value) for value in (cutoffs or [])]

    # --- Счёт и обучение ----------------------------------------------------

    def predict(self, features: RatingFeatures) -> int:
        """Оценка поста (чем больше, тем выше ожидается успех)."""
        return sum(self.weights[gid] for gid in features.grains())

    def classify(self, features: RatingFeatures) -> int:
        """Класс успеха 0..len(cutoffs) по предсказанной оценке."""
        if not self.cutoffs:
            return self.predict(features)
        return max(0, min(len(self.cutoffs), int(round(self.predict(features)))))

    def learn(self, features: RatingFeatures, target_bucket: int) -> int:
        """Дельта-правило: подвинуть веса к цели.

        Ошибка — разница между целевым квантом и текущим счётом. Шаг на один
        вес меняет счёт на единицу, поэтому движется ровно столько гранул,
        сколько составляет ошибка, — иначе счёт перелетает цель и сеть
        начинает колебаться вокруг неё.

        Двигаются те гранулы, на которые сеть меньше всего опирается: иначе
        один и тот же признак вбирает в себя всё, и модель перестаёт быть
        разложимой по признакам.

        Целые числа вместо дробей: обучение воспроизводится до бита.
        """
        score = self.predict(features)
        error = target_bucket - score
        if error == 0:
            return 0
        step = LEARNING_STEP if error > 0 else -LEARNING_STEP
        remaining = abs(error)
        ordered = sorted(features.grains(), key=lambda gid: (abs(self.weights[gid]), gid))
        for gid in ordered:
            if remaining <= 0:
                break
            new_weight = self.weights[gid] + step
            if new_weight > WEIGHT_MAX:
                new_weight = WEIGHT_MAX
            elif new_weight < WEIGHT_MIN:
                new_weight = WEIGHT_MIN
            self.weights[gid] = new_weight
            remaining -= 1
        self.stats["learns"] = self.stats.get("learns", 0) + 1
        return abs(error)

    # --- Размер и хранение --------------------------------------------------

    def packed(self) -> bytes:
        """Модель целиком: 256 байт весов."""
        out = bytearray()
        for weight in self.weights:
            if weight < 0:
                out.append(256 + weight)
            else:
                out.append(weight)
        return bytes(out)

    @classmethod
    def unpack(cls, data: bytes) -> "RatingNet":
        net = cls()
        for index, byte in enumerate(data[:WEIGHTS_SIZE]):
            net.weights[index] = byte - 256 if byte > 127 else byte
        return net

    def size_bytes(self) -> int:
        """Размер модели в байтах (веса + шапка)."""
        return WEIGHTS_SIZE + 64

    def save(self, path: Optional[Path] = None) -> Path:
        """Записать модель атомарно."""
        target = Path(path) if path else default_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {
                "format": "zerne-rating/2",
                "weights": base64.b64encode(self.packed()).decode("ascii"),
                "cutoffs": list(self.cutoffs),
                "stats": dict(self.stats),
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
    def load(cls, path: Optional[Path] = None) -> Optional["RatingNet"]:
        """Прочитать модель; нет файла — ``None``."""
        target = Path(path) if path else default_path()
        if not target.is_file():
            return None
        payload = json.loads(target.read_text(encoding="utf-8"))
        if payload.get("format") != "zerne-rating/2":
            raise ValueError(f"неизвестный формат модели: {payload.get('format')!r}")
        net = cls.unpack(base64.b64decode(payload["weights"]))
        net.cutoffs = [float(value) for value in payload.get("cutoffs") or []]
        net.stats = dict(payload.get("stats") or {})
        return net


#: Имя семейства ЗЕРНО для рейтинговой сети: Зерно-Рейтинг (ZernoR).
ZernoR = RatingNet


def default_path() -> Path:
    """Путь к рейтинговой модели."""
    env = os.getenv("ZERNE_RATING_PATH")
    if env:
        return Path(env)
    root = Path(__file__).resolve().parents[3]
    return root / "classifier_run" / "zerne" / "rating.json"


def spearman(pairs: Sequence[Tuple[float, float]]) -> float:
    """Ранговая корреляция двух порядков (для оценки сортировки).

    Считается прямо, без numpy: пара — (оценка, истина). Возвращает 0.0 на
    выборке меньше трёх пар или при полном совпадении порядков — там
    корреляция не определена, и рисовать «1.0» было бы враньём.
    """
    if len(pairs) < 3:
        return 0.0
    first = _ranks([p[0] for p in pairs])
    second = _ranks([p[1] for p in pairs])
    n = len(pairs)
    mean = (n + 1) / 2
    num = sum((a - mean) * (b - mean) for a, b in zip(first, second))
    den_a = math.sqrt(sum((a - mean) ** 2 for a in first))
    den_b = math.sqrt(sum((b - mean) ** 2 for b in second))
    if den_a == 0 or den_b == 0:
        return 0.0
    return num / (den_a * den_b)


def _ranks(values: Iterable[float]) -> List[float]:
    """Средние ранги (одинаковые значения — одинаковый ранг)."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    index = 0
    while index < len(order):
        stop = index
        while stop + 1 < len(order) and values[order[stop + 1]] == values[order[index]]:
            stop += 1
        average = (index + stop) / 2 + 1
        for position in range(index, stop + 1):
            ranks[order[position]] = average
        index = stop + 1
    return ranks
