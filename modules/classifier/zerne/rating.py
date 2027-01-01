"""ZernoR — рейтинговая микросеть: один общий балл поста из многих сигналов.

**Задача.** Отобрать для публикации посты, которые интересны людям, и не дать
крупным сообществам/районам монополизировать ленту. Рейтинг — не будущее
предсказание, а обучаемая сводка наблюдаемых сигналов: охват, лайки,
комментарии, репосты, возраст, медиа, длина текста, размер сообщества и
района. Цель обучения — относительный успех поста среди постов того же
района и темы: среднее ранговых перцентилей трёх компонент — охвата на
подписчика, сглаженной вовлечённости и отклика на подписчика.

**Мировая практика, на которую опирается формула:**
* Wilson / Bayesian shrinkage — маленькая выборка не должна давать крайний
  рейтинг (IMDb Top 250, Reddit «Best»);
* нормализация на размер аудитории — иначе большое сообщество всегда выше;
* rank aggregation (Borda) — несколько метрик переводятся в перцентили и
  складываются, а не сравниваются в несопоставимых шкалах;
* сглаживание `engagement/(views+prior)` — у поста с 3 просмотрами не бывает
  «100 % вовлечённости» без доверия к выборке;
* rank-based оценка вместо абсолютных счётчиков — район/сообщество влияет на
  шкалу, но не на справедливость сравнения.

**Чего модель не делает.** Не выдаёт рейтинг посту без измеренных просмотров:
`score()` возвращает ``None``, и он уходит в хвост очереди, а не наверх.
Темы не вшиты в признаки — состав тем меняется, рейтинг остаётся.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from utils.post_utils import post_counts, post_rating

#: Формат файла модели. v2 был таблицей 256 байтов; v3 — взвешенная линейная
#: модель по нормализованным признакам и контексту (размер сообщества/района).
FORMAT = "zerne-rating/3"
LEGACY_FORMATS = ("zerne-rating/2",)

#: Значения по умолчанию, если размер аудитории неизвестен. Медианы боевой
#: базы на 01.01.2027: сообщество ~616, главная группа района — сильно меньше,
#: но для нормировки достаточно порядка; конкретное значение влияет только на
#: масштаб признака, не на порядок.
DEFAULT_COMMUNITY_MEMBERS = 600
DEFAULT_REGION_MEMBERS = 5000

#: Сглаживание вовлечённости: псевдонаблюдения с априорной ставкой.
#: При 30 просмотрах и 0.5 % отклика пост с 1 лайком не получает «100 %».
PRIOR_STRENGTH = 30
PRIOR_ENGAGEMENT_RATE = 0.005

#: Минимум постов в группе (район+тема), чтобы строить ранг-цель.
MIN_TARGET_GROUP = 5

#: Признаки в фиксированном порядке. Меняешь состав/порядок — поднимай
#: версию сети в neural_nets/catalog.json (гейт watched-файлов).
FEATURE_NAMES: Tuple[str, ...] = (
    "log_views",
    "log_likes",
    "log_comments",
    "log_reposts",
    "log_engagement",
    "smoothed_engagement_rate",
    "comments_rate",
    "reposts_rate",
    "log_age_hours",
    "has_media",
    "log_text_len",
    "log_community_members",
    "log_region_members",
    "log_views_per_member",
    "log_engagement_per_member",
    "log_views_per_region",
)


def engagement(likes: Optional[int], comments: Optional[int], reposts: Optional[int]) -> int:
    """Отклик поста по формуле проекта (лайк + 2 комментария + 3 репоста)."""
    return (likes or 0) + (comments or 0) * 2 + (reposts or 0) * 3


def engagement_bucket(value: int) -> int:
    """Старый квант отклика по log2 (оставлен для совместимости тестов)."""
    if value <= 0:
        return 0
    return int(math.log2(value + 1))


def _positive(value: Optional[int], default: int) -> int:
    try:
        number = int(value) if value is not None else 0
    except (TypeError, ValueError):
        number = 0
    return number if number > 0 else default


@dataclass
class RatingFeatures:
    """Признаки поста и его контекста для ZernoR — всё, что известно до отбора."""

    views: Optional[int]
    age_hours: Optional[float]
    has_media: bool
    text_len: int
    likes: Optional[int] = None
    comments: Optional[int] = None
    reposts: Optional[int] = None
    community_members: Optional[int] = None
    region_members: Optional[int] = None

    def engagement(self) -> int:
        return engagement(self.likes, self.comments, self.reposts)

    def community_size(self) -> int:
        return _positive(self.community_members, DEFAULT_COMMUNITY_MEMBERS)

    def region_size(self) -> int:
        return _positive(self.region_members, DEFAULT_REGION_MEMBERS)

    def engagement_rate(self) -> float:
        """Сырой отклик на просмотр (для описания/совместимости)."""
        if self.views is None:
            return 0.0
        return self.engagement() / (int(self.views) + 1)

    def smoothed_engagement_rate(self) -> float:
        """Сглаженная вовлечённость: (отклик + prior) / (просмотры + сила prior)."""
        views = max(0, int(self.views or 0))
        prior = PRIOR_STRENGTH * PRIOR_ENGAGEMENT_RATE
        return (self.engagement() + prior) / (views + PRIOR_STRENGTH)

    def comments_rate(self) -> float:
        views = max(0, int(self.views or 0))
        return (self.comments or 0) / (views + PRIOR_STRENGTH)

    def reposts_rate(self) -> float:
        views = max(0, int(self.views or 0))
        return (self.reposts or 0) / (views + PRIOR_STRENGTH)

    def vector(self) -> List[float]:
        """Числовой вектор фиксированной длины (порядок = FEATURE_NAMES)."""
        views = max(0, int(self.views or 0))
        likes = max(0, int(self.likes or 0))
        comments = max(0, int(self.comments or 0))
        reposts = max(0, int(self.reposts or 0))
        eng = self.engagement()
        community = self.community_size()
        region = self.region_size()
        age = max(0.0, float(self.age_hours or 0.0))
        return [
            math.log1p(views),
            math.log1p(likes),
            math.log1p(comments),
            math.log1p(reposts),
            math.log1p(eng),
            self.smoothed_engagement_rate(),
            self.comments_rate(),
            self.reposts_rate(),
            math.log1p(age),
            1.0 if self.has_media else 0.0,
            math.log1p(max(0, int(self.text_len or 0))),
            math.log1p(community),
            math.log1p(region),
            math.log1p(views / community),
            math.log1p(eng / community),
            math.log1p(views / region),
        ]

    def to_dict(self) -> Dict[str, object]:
        return {
            "views": self.views,
            "likes": self.likes,
            "comments": self.comments,
            "reposts": self.reposts,
            "age_hours": self.age_hours,
            "has_media": self.has_media,
            "text_len": self.text_len,
            "community_members": self.community_members,
            "region_members": self.region_members,
            "engagement": self.engagement(),
            "smoothed_engagement_rate": round(self.smoothed_engagement_rate(), 6),
        }


def features_from_post(
    post: Dict[str, Any],
    *,
    community_members: Optional[int] = None,
    region_members: Optional[int] = None,
    now: Optional[float] = None,
) -> RatingFeatures:
    """Собрать признаки из словаря поста ВК (парсер/сборщик)."""
    counts = post_counts(post)
    date = post.get("date")
    age_hours: Optional[float] = None
    if date is not None:
        try:
            timestamp = float(date)
        except (TypeError, ValueError):
            timestamp = None
        if timestamp:
            current = time.time() if now is None else float(now)
            age_hours = max(0.0, (current - timestamp) / 3600.0)
    text = str(post.get("text") or "")
    return RatingFeatures(
        views=counts["views"],
        age_hours=age_hours,
        has_media=bool(post.get("attachments") or post.get("media") or post.get("has_media")),
        text_len=len(text),
        likes=counts["likes"],
        comments=counts["comments"],
        reposts=counts["reposts"],
        community_members=community_members,
        region_members=region_members,
    )


def success_score(
    views: Optional[int],
    likes: Optional[int],
    comments: Optional[int],
    reposts: Optional[int],
) -> Optional[float]:
    """Действующая формула проекта (оставлена как fallback/база сравнения)."""
    return post_rating(views, likes, comments, reposts, alpha=0.25)


def success_bucket(score: Optional[float], cutoffs: Sequence[float]) -> int:
    """Класс успеха по квантилям — оставлено для обратной совместимости."""
    if score is None:
        return 0
    for index, cutoff in enumerate(cutoffs):
        if score < cutoff:
            return index
    return len(cutoffs)


class RatingNet:
    """Взвешенная линейная рейтинговая сеть над нормализованными признаками."""

    def __init__(
        self,
        weights: Optional[Sequence[float]] = None,
        bias: float = 0.0,
        stats: Optional[Dict[str, Any]] = None,
    ) -> None:
        if weights is None:
            weights = [0.0] * len(FEATURE_NAMES)
        if len(weights) != len(FEATURE_NAMES):
            raise ValueError("число весов не совпадает с FEATURE_NAMES")
        self.weights: List[float] = [float(w) for w in weights]
        self.bias: float = float(bias)
        self.stats: Dict[str, Any] = dict(stats or {})

    def predict(self, features: RatingFeatures) -> float:
        """Балл поста: больше — лучше. Это не абсолютная шкала, а порядок."""
        vector = features.vector()
        return self.bias + sum(weight * value for weight, value in zip(self.weights, vector))

    def score(self, features: RatingFeatures) -> Optional[float]:
        """Балл поста; без измеренных просмотров — ``None`` (в хвост, не наверх)."""
        if features.views is None:
            return None
        return self.predict(features)

    def size_bytes(self) -> int:
        return len(self.packed())

    def packed(self) -> bytes:
        payload = self.to_payload()
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def to_payload(self) -> Dict[str, Any]:
        return {
            "format": FORMAT,
            "target": "relative_success_rank",
            "features": list(FEATURE_NAMES),
            "weights": [round(value, 9) for value in self.weights],
            "bias": round(self.bias, 9),
            "stats": self.stats,
        }

    def save(self, path: Optional[Path] = None) -> Path:
        target = Path(path) if path else default_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        data = self.packed()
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
    def load(cls, path: Optional[Path] = None) -> Optional["RatingNet"]:
        target = Path(path) if path else default_path()
        if not target.is_file():
            return None
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if payload.get("format") != FORMAT:
            raise ValueError(f"неизвестный формат модели: {payload.get('format')!r}")
        features = list(payload.get("features") or [])
        if features != list(FEATURE_NAMES):
            raise ValueError("признаки модели не совпадают с FEATURE_NAMES")
        net = cls(
            weights=payload.get("weights") or [],
            bias=float(payload.get("bias") or 0.0),
            stats=dict(payload.get("stats") or {}),
        )
        return net


#: Имя семейства ЗЕРНО для рейтинговой сети: Зерно-Рейтинг (ZernoR).
ZernoR = RatingNet


_CACHE: Dict[str, Tuple[int, RatingNet]] = {}


def load_cached(path: Optional[Path] = None) -> Optional[RatingNet]:
    """Загрузить модель с кэшем по mtime: переобучение подхватывается без рестарта."""
    target = Path(path) if path else default_path()
    try:
        mtime = target.stat().st_mtime_ns
    except OSError:
        return None
    key = str(target.resolve())
    cached = _CACHE.get(key)
    if cached is not None and cached[0] == mtime:
        return cached[1]
    try:
        net = RatingNet.load(target)
    except (OSError, ValueError):
        return None
    if net is not None:
        _CACHE[key] = (mtime, net)
    return net


def default_path() -> Path:
    """Путь к рейтинговой модели."""
    env = os.getenv("ZERNE_RATING_PATH")
    if env:
        return Path(env)
    root = Path(__file__).resolve().parents[3]
    return root / "classifier_run" / "zerne" / "rating.json"


def spearman(pairs: Sequence[Tuple[float, float]]) -> float:
    """Ранговая корреляция двух порядков (для оценки сортировки)."""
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
    values = list(values)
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
