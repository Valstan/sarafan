"""ЗЕРНО-СортПост (ZernoSP) — микросеть сортировки постов.

**Что это.** Линейная модель над хешированными признаками поста и его
контекста. Она отвечает на два вопроса: *что делать с постом* (опубликовать,
отправить в мусор, отдать оператору) и *в какую тему* его положить. Это
наследник линейной ЗЕРНО (``linear.py``), но с другим классом обучения и с
контекстом.

**Чем отличается от линейной ЗЕРНО.**

1. **Логистическая регрессия вместо перцептрона.** Перцептрон обновляет веса
   только на ошибке и плохо калибруется; логистическая модель (по умолчанию
   one-vs-rest, как у SGDClassifier; softmax доступен опцией) учится на
   вероятностях и на том же корпусе даёт заметно больше верных ответов
   (замер 25.12.2026: 77 % → 84–85 % на всей проверочной выборке).
2. **Контекст поста — часть признаков.** Район, сообщество-донор, его район
   и категория, совпадение районов, слова из названия сообщества, локальные
   топонимы и признаки дубля. Без этого модель не отличает «своё» событие от
   чужого и не понимает, что пост уже был.
3. **Тема — отдельная голова, которую можно переучивать.** Список тем не
   зашит в веса действий: тематическая голова обучается отдельно и
   перестраивается под новый список тем по размеченным примерам, не трогая
   голову действия. Новая тема добавляется одним вызовом
   ``add_theme``/``retrain_themes``.
4. **Формат ``zernosp/1``.** Веса — целые ``int16`` со шкалой; шапка —
   JSON с метаданными (сообщества, районы, локальные топонимы), поэтому
   модель самодостаточна: для решения достаточно текста и пары
   ``(район, сообщество)``.

**Минимализм.** Никаких внешних библиотек: только стандартная библиотека.
Предсказание — сумма весов по признакам поста, обучение — SGD по
кросс-энтропии. Модель — единицы-десятки мегабайт.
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

from modules.classifier.zerne.net import (
    HEAD_ACTION,
    HEAD_THEME,
    SILENT_THRESHOLD,
    TRASH_THEME,
    Decision,
)
from modules.donor_local_only import is_local_post, rule_for_owner

#: Версия формата модели. Новая цифра — при смене раскладки файла.
FORMAT = "zernosp/1"

#: Сколько корзин в хеш-пространстве признаков.
DEFAULT_BUCKETS = 1 << 21

#: Во сколько раз целочисленный вес масштабирован в файле.
WEIGHT_SCALE = 1000

#: Предел целого веса (int16).
WEIGHT_LIMIT = 32767

#: Уровень zlib при сохранении. Уровень 1 сжимает 48 МБ весов за ~0,8 с
#: против ~5,9 с у уровня 6, а файл больше всего на ~0,7 МБ. Онлайн-хук
#: переписывает модель после каждой пачки вердиктов/правки оператора,
#: поэтому скорость важнее пары сотен килобайт (замер 25.12.2026).
COMPRESSION_LEVEL = 1

#: Темп обучения по умолчанию для онлайн-дообучения.
DEFAULT_LEARNING_RATE = 0.1

#: L2-регуляризация для офлайн-обучения (как alpha в SGDClassifier).
DEFAULT_ALPHA = 1e-4

#: Сколько символов поста смотрим при выделении признаков.
MAX_CHARS = 900

#: Сколько слов и биграмм берём с поста.
MAX_WORDS = 400
MAX_BIGRAMS = 400
MAX_CROSS_WORDS = 150

_WORD_RE = re.compile(r"[^\W\d_]{3,}", re.UNICODE)

#: Слова-маркеры правил. Список не претендует на полноту: это подсказки
#: модели, а не замена словарю слов — слова и биграммы всё равно в модели.
MARKERS = frozenset(
    {
        "сво",
        "участников",
        "специальной",
        "военной",
        "операции",
        "поздравляем",
        "поздравление",
        "конкурс",
        "розыгрыш",
        "приз",
        "призы",
        "жеребьёвка",
        "олимпиада",
        "фестиваль",
        "мастер-класс",
        "продам",
        "куплю",
        "продаётся",
        "продается",
        "цена",
        "тел",
        "телефон",
        "whatsapp",
        "telegram",
        "рекрутер",
        "вакансия",
        "требуется",
        "зарплата",
        "дтп",
        "погиб",
        "погибла",
        "погибли",
        "полиция",
        "прокуратура",
        "суд",
        "штраф",
        "губернатор",
        "администрация",
        "мчс",
        "гидрометцентр",
        "росгвардия",
        "управляющая",
        "свалка",
        "потерялся",
        "пропал",
        "пропала",
        "найдена",
        "найден",
        "ориентировка",
        "подарок",
        "подписывайтесь",
        "присоединяйтесь",
        "приглашаем",
        "набор",
        "кружок",
        "секция",
        "школа",
        "детский",
        "сад",
        "библиотека",
        "культуры",
        "праздник",
        "мероприятие",
    }
)

#: Федеральные маркеры: их наличие без локальной привязки — сигнал «чужое».
FEDERAL_MARKERS = frozenset(
    {
        "госдума",
        "госдуме",
        "госдумы",
        "сенат",
        "минобороны",
        "минздрав",
        "минтруд",
        "минпросвещения",
        "правительство",
        "кабмин",
        "путин",
        "мишустин",
        "россия",
        "россии",
        "рф",
        "российской",
        "всероссийский",
        "всероссийская",
        "всероссийское",
        "федеральный",
        "федеральная",
        "рособрнадзор",
        "росздравнадзор",
        "роспотребнадзор",
        "вциом",
        "сбер",
        "сбербанк",
        "ozon",
        "wildberries",
        "яндекс",
        "госуслуги",
        "макс",
        "телеграм",
        "whatsapp",
        "пятёрочка",
        "пятерочка",
        "магнит",
        "озон",
        "авито",
        "тикток",
        "ютуб",
    }
)

#: Служебные слова, которые не годятся в «имя района».
_NAME_STOP = frozenset(
    {
        "инфо",
        "новости",
        "новость",
        "район",
        "района",
        "область",
        "области",
        "город",
        "село",
        "посёлок",
    }
)


def _hash(text: str) -> int:
    return zlib.crc32(text.encode("utf-8"))


def _softmax(scores: Sequence[float]) -> List[float]:
    if not scores:
        return []
    best = max(scores)
    exps = [math.exp(value - best) for value in scores]
    total = sum(exps)
    return [value / total for value in exps]


def _region_words(name: str) -> set:
    """Слова названия района для признака ``ownname``."""
    return {w for w in _WORD_RE.findall((name or "").lower()) if w not in _NAME_STOP}


class FeatureSpace:
    """Признаки поста: слова, маркеры, контекст, топонимы — всё в корзины.

    Метаданные (сообщества, районы, локальные топонимы) хранятся в самой
    модели: иначе в бою пришлось бы каждый раз ходить в БД за названием
    сообщества и списком сёл.
    """

    def __init__(
        self,
        buckets: int,
        owners: Optional[Dict[str, Sequence[str]]] = None,
        regions: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> None:
        self.buckets = int(buckets)
        self.mask = self.buckets - 1
        self.owners: Dict[str, Tuple[str, str, str]] = {}
        for owner, value in (owners or {}).items():
            if isinstance(value, (list, tuple)):
                region = str(value[0]) if len(value) > 0 and value[0] else ""
                category = str(value[1]) if len(value) > 1 and value[1] else ""
                name = str(value[2]) if len(value) > 2 and value[2] else ""
            else:  # старый формат: строка «район»
                region, category, name = str(value or ""), "", ""
            self.owners[str(owner)] = (region, category, name)
        self.regions: Dict[str, Dict[str, Any]] = {}
        for code, value in (regions or {}).items():
            if isinstance(value, dict):
                self.regions[str(code)] = {
                    "name": str(value.get("name") or ""),
                    "kind": str(value.get("kind") or ""),
                    "localities": [str(x) for x in (value.get("localities") or [])],
                }
            else:
                self.regions[str(code)] = {
                    "name": str(value or ""),
                    "kind": "",
                    "localities": [],
                }
        self.loc_index: Dict[str, set] = {}
        for code, info in self.regions.items():
            for name in info["localities"]:
                key = name.strip().lower()
                if len(key) >= 3:
                    self.loc_index.setdefault(key, set()).add(code)
        self.region_words: Dict[str, set] = {
            code: _region_words(info["name"]) for code, info in self.regions.items()
        }

    def add(self, key: str, value: float = 1.0) -> int:
        return _hash(key) & self.mask

    def features(self, text: str, context: Optional[Dict[str, Any]] = None) -> Dict[int, float]:
        """Корзина → значение признака для одного поста."""
        context = context or {}
        body = text or ""
        low = body[:MAX_CHARS].lower()
        words = _WORD_RE.findall(low)
        word_set = set(words)
        region = str(context.get("region") or context.get("region_code") or "")
        owner = str(context.get("owner") or "")
        if not owner:
            lip = context.get("lip") or ""
            owner = str(lip).split("_")[0] if lip else ""
        raw: Dict[str, float] = {}

        def add(key: str, value: float = 1.0) -> None:
            raw[key] = raw.get(key, 0.0) + value

        for word in words[:MAX_WORDS]:
            add("w:" + word)
        for first, second in list(zip(words, words[1:]))[:MAX_BIGRAMS]:
            add("b:" + first + "_" + second)
        for word in word_set:
            if word in MARKERS:
                add("m:" + word)
            if word in FEDERAL_MARKERS:
                add("fed:" + word)
        if "http" in low or "https" in low:
            add("url")
        if "max.ru" in low or "t.me/" in low:
            add("tg")
        add("len:" + str(min(10, len(body) // 100)))
        emojis = sum(1 for ch in body if ord(ch) > 127 and not ch.isalpha())
        add("emojis:" + str(min(5, emojis // 5)))
        if re.search(r"\+?\d[\d\s\-()]{7,}\d", body[:MAX_CHARS]):
            add("phone")
        if re.search(r"\d{3,}\s*(руб|р\b|₽)", low):
            add("price")

        if region:
            add("r:" + region)
        if owner:
            add("o:" + owner)
        meta = self.owners.get(owner)
        if meta:
            owner_region, category, name = meta
            if owner_region:
                add("or:" + owner_region)
            if category:
                add("cat:" + category)
            add("match:" + ("1" if owner_region == region else "0"))
            for word in _WORD_RE.findall(name.lower())[:8]:
                add("on:" + word)
        else:
            add("nometa")

        for word in list(dict.fromkeys(words[:MAX_CROSS_WORDS])):
            if owner:
                add("ow:" + owner + ":" + word)
            if region:
                add("rw:" + region + ":" + word)

        own_localities = foreign_localities = 0
        for word in word_set:
            where = self.loc_index.get(word)
            if not where:
                continue
            if region in where:
                own_localities += 1
                add("lo:" + word)
            else:
                foreign_localities += 1
                add("lf:" + word)
        if own_localities:
            add("hasown")
            add("own:" + str(min(own_localities, 5)))
        if foreign_localities:
            add("hasforeign")
            add("foreign:" + str(min(foreign_localities, 5)))
        own_name = bool(
            region and any(word in self.region_words.get(region, ()) for word in word_set)
        )
        if own_name:
            add("ownname")
        if owner:
            # Взаимодействие «сообщество × есть ли свой топоним»: без него
            # линейная голова не отличает пост донора не про наш район от
            # обычного поста без локального слова.
            add("olo:" + owner + ":" + ("1" if own_localities else "0"))
            add("ono:" + owner + ":" + ("1" if own_name else "0"))
            # Правило «донор — только свой район» (modules/donor_local_only.py):
            # сеть видит его решение отдельным признаком и учится на метках,
            # которые relabel-шаг обучения ставит по тому же правилу.
            if rule_for_owner(owner) is not None:
                local, _cues = is_local_post(body, owner)
                add("drl:" + owner + ":" + ("1" if local else "0"))

        if context.get("dup_region"):
            add("dup_region")
        if context.get("dup_global"):
            add("dup_global")
        if context.get("dup_prefix"):
            add("dup_prefix")
        age = context.get("dup_age_h", -1)
        if age is not None and age >= 0:
            if age <= 24:
                add("dup_24h")
            if age <= 72:
                add("dup_72h")

        merged: Dict[int, float] = {}
        for key, value in raw.items():
            bucket = _hash(key) & self.mask
            merged[bucket] = merged.get(bucket, 0.0) + value
        return merged


class LinearHead:
    """Линейная голова: классы и веса над хешированными признаками."""

    def __init__(
        self,
        name: str,
        buckets: int,
        classes: Optional[Sequence[str]] = None,
        thresholds: Optional[Sequence[float]] = None,
        biases: Optional[Sequence[float]] = None,
        quantized: bool = False,
        loss: str = "ovr",
    ) -> None:
        self.name = name
        self.buckets = int(buckets)
        self.classes: List[str] = list(classes or [])
        self.thresholds: List[float] = [float(v) for v in (thresholds or [])]
        self.biases: List[float] = [float(v) for v in (biases or [])]
        self.quantized = quantized
        self.loss = loss
        #: Сколько шагов обучения сделала голова (для расписания темпа).
        self.steps = 0
        #: Ленивый множитель L2 (как wscale у sklearn): вес = weights[b] * scale.
        self.scales: List[float] = [1.0] * len(self.classes)
        code = "h" if quantized else "f"
        self.weights: List[array] = [
            array(code, [0]) * self.buckets for _ in range(len(self.classes))
        ]

    def add_class(self, name: str, threshold: float = 0.0) -> int:
        if name in self.classes:
            return self.classes.index(name)
        self.classes.append(name)
        self.thresholds.append(float(threshold))
        self.biases.append(0.0)
        self.scales.append(1.0)
        self.weights.append(array("h" if self.quantized else "f", [0]) * self.buckets)
        return len(self.classes) - 1

    def remove_class(self, name: str) -> bool:
        if name not in self.classes:
            return False
        index = self.classes.index(name)
        del self.classes[index]
        del self.thresholds[index]
        del self.biases[index]
        del self.scales[index]
        del self.weights[index]
        return True

    def scores(self, features: Dict[int, float]) -> List[float]:
        if not self.weights:
            return []
        if self.quantized:
            totals = [0] * len(self.weights)
            for bucket, value in features.items():
                for index, weights in enumerate(self.weights):
                    totals[index] += weights[bucket] * value
            return [
                totals[i] * self.scales[i] / WEIGHT_SCALE + self.biases[i]
                for i in range(len(totals))
            ]
        out: List[float] = []
        for index, weights in enumerate(self.weights):
            score = self.biases[index]
            total = 0.0
            for bucket, value in features.items():
                total += weights[bucket] * value
            out.append(score + total * self.scales[index])
        return out

    def probabilities(self, features: Dict[int, float]) -> List[float]:
        return self.probabilities_from_scores(self.scores(features))

    def probabilities_from_scores(self, scores: Sequence[float]) -> List[float]:
        if self.loss == "ovr":
            return [1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, score)))) for score in scores]
        return _softmax(scores)

    def top(self, scores: Sequence[float]) -> List[int]:
        return sorted(range(len(scores)), key=lambda index: (-scores[index], index))

    def active(self) -> List[int]:
        return [
            index for index, threshold in enumerate(self.thresholds) if threshold < SILENT_THRESHOLD
        ]

    def auto_learning_rate(self, alpha: float, eta0: float = DEFAULT_LEARNING_RATE) -> float:
        """Темп по эвристике Ботту, как у SGDClassifier(learning_rate='optimal').

        ``t0 = 1 / (eta0 * alpha)``, ``eta0 = sqrt(1 / sqrt(alpha))`` — стартовый
        шаг получается заметно больше 0.1 (при alpha=1e-4 это 10), и модель
        успевает выучиться за 2–3 эпохи. Константа ``eta0`` используется только
        как запасной вариант при нулевой регуляризации.
        """
        self.steps += 1
        if alpha <= 0:
            return eta0
        initial = math.sqrt(1.0 / math.sqrt(alpha))
        t0 = 1.0 / (initial * alpha)
        return 1.0 / (alpha * (t0 + self.steps - 1))

    def _errors(self, scores: Sequence[float], class_index: int) -> List[float]:
        """Градиент по классам: softmax (multinomial) или sigmoid (OvR)."""
        if self.loss == "ovr":
            out = []
            for index, score in enumerate(scores):
                p = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, score))))
                out.append(p - (1.0 if index == class_index else 0.0))
            return out
        probs = _softmax(scores)
        return [probs[i] - (1.0 if i == class_index else 0.0) for i in range(len(scores))]

    def train_step(
        self,
        class_index: int,
        features: Dict[int, float],
        *,
        learning_rate: Optional[float] = None,
        alpha: float = DEFAULT_ALPHA,
        weight: float = 1.0,
    ) -> int:
        """Один шаг SGD по кросс-энтропии (веса float32)."""
        if not self.classes or not 0 <= class_index < len(self.classes):
            return 0
        if learning_rate is None:
            learning_rate = self.auto_learning_rate(alpha)
        if self.quantized:
            return self.observe(class_index, features, weight=weight, learning_rate=learning_rate)
        scores = self.scores(features)
        errors = self._errors(scores, class_index)
        decay = 1.0 - alpha * learning_rate
        for index in range(len(self.classes)):
            # L2 глобальный и ленивый (wscale): действует на все веса, а не
            # только на затронутые, как у SGDClassifier. Иначе при большом
            # стартовом шаге эвристики Ботту веса растут без тормоза.
            self.scales[index] *= decay
            error = errors[index]
            if abs(error) < 1e-7:
                continue
            delta = learning_rate * error * weight
            scale = self.scales[index]
            if scale < 1e-12:
                self.materialize_scales()
                scale = self.scales[index]
            weights = self.weights[index]
            change = delta / scale
            for bucket, value in features.items():
                weights[bucket] = weights[bucket] - change * value
            self.biases[index] -= delta
        if min(self.scales, default=1.0) < 1e-6:
            self.materialize_scales()
        return len(features)

    def materialize_scales(self) -> None:
        """Внести ленивый L2-множитель в сами веса."""
        for index, scale in enumerate(self.scales):
            if scale == 1.0:
                continue
            weights = self.weights[index]
            for bucket in range(len(weights)):
                weights[bucket] = weights[bucket] * scale
            self.scales[index] = 1.0

    def observe(
        self,
        class_index: int,
        features: Dict[int, float],
        *,
        weight: float = 1.0,
        learning_rate: float = DEFAULT_LEARNING_RATE,
    ) -> int:
        """Один шаг онлайн-дообучения (целые веса, без L2)."""
        if not self.classes or not 0 <= class_index < len(self.classes):
            return 0
        if not self.quantized and any(scale != 1.0 for scale in self.scales):
            self.materialize_scales()
        scores = self.scores(features)
        errors = self._errors(scores, class_index)
        for index in range(len(self.classes)):
            error = errors[index]
            if abs(error) < 1e-7:
                continue
            weights = self.weights[index]
            if self.quantized:
                delta = learning_rate * error * weight * WEIGHT_SCALE
                if abs(delta) < 0.5:
                    continue
                step = int(round(delta))
                for bucket, value in features.items():
                    change = int(round(step * value))
                    new_value = weights[bucket] - change
                    if new_value > WEIGHT_LIMIT:
                        new_value = WEIGHT_LIMIT
                    elif new_value < -WEIGHT_LIMIT:
                        new_value = -WEIGHT_LIMIT
                    weights[bucket] = new_value
                self.biases[index] -= learning_rate * error * weight
            else:
                delta = learning_rate * error * weight
                for bucket, value in features.items():
                    weights[bucket] = weights[bucket] - delta * value
                self.biases[index] -= delta
        return len(features)

    def quantize(self) -> None:
        """Перевести float-веса в int16 со шкалой ``WEIGHT_SCALE``."""
        if self.quantized:
            return
        self.materialize_scales()
        converted: List[array] = []
        for weights in self.weights:
            values = array("h", [0]) * self.buckets
            for index, value in enumerate(weights):
                scaled = int(round(value * WEIGHT_SCALE))
                if scaled > WEIGHT_LIMIT:
                    scaled = WEIGHT_LIMIT
                elif scaled < -WEIGHT_LIMIT:
                    scaled = -WEIGHT_LIMIT
                values[index] = scaled
            converted.append(values)
        self.weights = converted
        self.quantized = True


class ZernoSP:
    """Микросеть ЗЕРНО-СортПост: голова действия и переучиваемая голова темы."""

    def __init__(
        self,
        *,
        buckets: int = DEFAULT_BUCKETS,
        margin: float = 0.0,
        owners: Optional[Dict[str, Sequence[str]]] = None,
        regions: Optional[Dict[str, Dict[str, Any]]] = None,
        loss: str = "ovr",
    ) -> None:
        self.buckets = int(buckets)
        self.margin = float(margin)
        self.loss = loss
        self.space = FeatureSpace(self.buckets, owners=owners, regions=regions)
        self.heads: Dict[str, LinearHead] = {
            HEAD_ACTION: LinearHead(HEAD_ACTION, self.buckets, loss=loss),
            HEAD_THEME: LinearHead(HEAD_THEME, self.buckets, loss=loss),
        }
        self.stats: Dict[str, Any] = {}

    # --- совместимость с интерфейсом прежних моделей -----------------------

    def feature_counts(
        self, text: str, context: Optional[Dict[str, Any]] = None
    ) -> Dict[int, float]:
        return self.space.features(text, context)

    def add_class(self, head_name: str, name: str, threshold: float = 0.0) -> int:
        head = self.heads[head_name]
        index = head.add_class(name, threshold)
        self.stats["classes_added"] = self.stats.get("classes_added", 0) + 1
        return index

    def set_threshold(self, head_name: str, class_name: str, threshold: float) -> None:
        head = self.heads[head_name]
        if class_name in head.classes:
            head.thresholds[head.classes.index(class_name)] = float(threshold)

    def decide(self, text: str, context: Optional[Dict[str, Any]] = None) -> Decision:
        """Решение по посту: действие, тема, вероятности и запас."""
        features = self.space.features(text, context)
        decision = Decision()
        action_head = self.heads[HEAD_ACTION]
        active = action_head.active()
        if active:
            scores = action_head.scores(features)
            order = sorted(active, key=lambda index: (-scores[index], index))
            best = order[0]
            second = order[1] if len(order) > 1 else None
            margin = scores[best] - (scores[second] if second is not None else 0.0)
            decision.action_score = scores[best]
            decision.action = action_head.classes[best]
            decision.confident = True
            decision.reasons.append(f"действие {decision.action}: запас {margin:.2f}")
        theme_head = self.heads[HEAD_THEME]
        theme_active = theme_head.active()
        if theme_active and decision.action == "publish":
            tscores = theme_head.scores(features)
            torder = sorted(theme_active, key=lambda index: (-tscores[index], index))
            tbest = torder[0]
            decision.theme = theme_head.classes[tbest]
            decision.theme_score = tscores[tbest]
        elif decision.action and decision.action != "publish":
            decision.theme = TRASH_THEME
        return decision

    def assess(self, text: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Компактная подсказка для ленты оператора: действие, тема, уверенность."""
        features = self.space.features(text, context)
        action_head = self.heads[HEAD_ACTION]
        scores = action_head.scores(features)
        order = action_head.top(scores)
        action = action_head.classes[order[0]] if order else ""
        probs = action_head.probabilities_from_scores(scores)
        confidence = probs[order[0]] if order and probs else 0.0
        theme = ""
        theme_confidence = 0.0
        if action == "publish":
            theme_head = self.heads[HEAD_THEME]
            if theme_head.classes:
                tscores = theme_head.scores(features)
                torder = theme_head.top(tscores)
                theme = theme_head.classes[torder[0]]
                tprobs = theme_head.probabilities_from_scores(tscores)
                theme_confidence = tprobs[torder[0]] if tprobs else 0.0
        elif action:
            theme = TRASH_THEME
        return {
            "action": action,
            "theme": theme,
            "confidence": round(confidence, 4),
            "theme_confidence": round(theme_confidence, 4),
        }

    def probabilities(
        self, text: str, context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, float]:
        features = self.space.features(text, context)
        return {
            "action": dict(
                zip(
                    self.heads[HEAD_ACTION].classes, self.heads[HEAD_ACTION].probabilities(features)
                )
            ),
            "theme": dict(
                zip(self.heads[HEAD_THEME].classes, self.heads[HEAD_THEME].probabilities(features))
            ),
        }

    # --- обучение ----------------------------------------------------------

    def train_example(
        self,
        text: str,
        action: str,
        theme: str = "",
        *,
        context: Optional[Dict[str, Any]] = None,
        learning_rate: Optional[float] = None,
        alpha: float = DEFAULT_ALPHA,
        weight: float = 1.0,
    ) -> Dict[str, int]:
        features = self.space.features(text, context)
        report: Dict[str, int] = {}
        head = self.heads[HEAD_ACTION]
        if action and action in head.classes:
            report["action"] = head.train_step(
                head.classes.index(action),
                features,
                learning_rate=learning_rate,
                alpha=alpha,
                weight=weight,
            )
            self.stats["learns"] = self.stats.get("learns", 0) + 1
        if action == "publish" and theme and theme not in ("", TRASH_THEME):
            theme_head = self.heads[HEAD_THEME]
            if theme not in theme_head.classes:
                self.add_class(HEAD_THEME, theme)
            report["theme"] = theme_head.train_step(
                theme_head.classes.index(theme),
                features,
                learning_rate=learning_rate,
                alpha=alpha,
                weight=weight,
            )
        return report

    def learn_text(
        self,
        text: str,
        action: str,
        theme: str = "",
        *,
        context: Optional[Dict[str, Any]] = None,
        learning_rate: float = DEFAULT_LEARNING_RATE,
        weight: float = 1.0,
    ) -> Dict[str, int]:
        """Онлайн-дообучение на одном примере (целые веса)."""
        features = self.space.features(text, context)
        report: Dict[str, int] = {}
        head = self.heads[HEAD_ACTION]
        if action and action in head.classes:
            report["action"] = head.observe(
                head.classes.index(action), features, weight=weight, learning_rate=learning_rate
            )
            self.stats["learns"] = self.stats.get("learns", 0) + 1
        if action == "publish" and theme and theme not in ("", TRASH_THEME):
            theme_head = self.heads[HEAD_THEME]
            if theme not in theme_head.classes:
                self.add_class(HEAD_THEME, theme)
            report["theme"] = theme_head.observe(
                theme_head.classes.index(theme),
                features,
                weight=weight,
                learning_rate=learning_rate,
            )
        return report

    def retrain_themes(
        self,
        samples: Iterable[Tuple[str, str, Optional[Dict[str, Any]]]],
        *,
        epochs: int = 2,
        learning_rate: float = 0.1,
        alpha: float = DEFAULT_ALPHA,
        max_examples: int = 0,
        themes: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Переучить тематическую голову под новый список тем.

        ``samples`` — тройки ``(текст, тема, контекст)``. Голова действия не
        затрагивается: новый список тем не ломает сортировку. Если передан
        ``themes``, лишние старые темы убираются из головы.
        """
        prepared: List[Tuple[Dict[int, float], str]] = []
        allowed = set(themes) if themes else None
        for text, theme, context in samples:
            if not theme or theme == TRASH_THEME:
                continue
            if allowed is not None and theme not in allowed:
                continue
            prepared.append((self.space.features(text, context), theme))
            if max_examples and len(prepared) >= max_examples:
                break
        if not prepared:
            return {"examples": 0, "themes": []}
        head = self.heads[HEAD_THEME]
        if allowed is not None:
            for old in list(head.classes):
                if old not in allowed:
                    head.remove_class(old)
            for name in themes or ():
                if name not in head.classes:
                    head.add_class(name)
        for name in sorted({theme for _features, theme in prepared}):
            if name not in head.classes:
                head.add_class(name)
        order = list(range(len(prepared)))
        import random

        rng = random.Random(42)
        for _ in range(max(1, epochs)):
            rng.shuffle(order)
            for index in order:
                features, theme = prepared[index]
                head.train_step(
                    head.classes.index(theme),
                    features,
                    learning_rate=learning_rate,
                    alpha=alpha,
                )
        self.stats["theme_retrains"] = self.stats.get("theme_retrains", 0) + 1
        return {"examples": len(prepared), "themes": list(head.classes), "epochs": epochs}

    def add_theme(
        self,
        name: str,
        samples: Iterable[Tuple[str, Optional[Dict[str, Any]]]],
        *,
        epochs: int = 2,
        learning_rate: float = 0.1,
        alpha: float = DEFAULT_ALPHA,
    ) -> Dict[str, Any]:
        """Добавить новую тему и быстро обучить её по примерам."""
        head = self.heads[HEAD_THEME]
        if name not in head.classes:
            head.add_class(name)
        prepared = [(self.space.features(text, context), name) for text, context in samples]
        if not prepared:
            return {"examples": 0, "theme": name}
        import random

        rng = random.Random(42)
        for _ in range(max(1, epochs)):
            rng.shuffle(prepared)
            for features, theme in prepared:
                head.train_step(
                    head.classes.index(theme),
                    features,
                    learning_rate=learning_rate,
                    alpha=alpha,
                )
        self.stats["theme_retrains"] = self.stats.get("theme_retrains", 0) + 1
        return {"examples": len(prepared), "theme": name, "epochs": epochs}

    def prune(self, *args: Any, **kwargs: Any) -> int:
        return 0

    def observe_unclaimed(self, text: str, example: str = "") -> None:
        return None

    def calibrate(self, *args: Any, **kwargs: Any) -> Dict[str, float]:
        return {}

    # --- хранение ----------------------------------------------------------

    def save(self, path: Optional[Path] = None) -> Path:
        target = Path(path) if path else default_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        self.quantize_heads()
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
        meta = {
            "owners": {
                owner: [value[0], value[1], value[2]] for owner, value in self.space.owners.items()
            },
            "regions": {
                code: {
                    "name": info.get("name") or "",
                    "kind": info.get("kind") or "",
                    "localities": list(info.get("localities") or []),
                }
                for code, info in self.space.regions.items()
            },
        }
        payload = json.dumps(
            {
                "format": FORMAT,
                "buckets": self.buckets,
                "margin": self.margin,
                "loss": self.loss,
                "stats": dict(self.stats),
                "heads": heads,
                "meta": meta,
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

    def quantize_heads(self) -> None:
        for head in self.heads.values():
            head.quantize()

    @classmethod
    def load(cls, path: Optional[Path] = None) -> Optional["ZernoSP"]:
        target = Path(path) if path else default_path()
        if not target.is_file():
            return None
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        if payload.get("format") != FORMAT:
            return None
        meta = payload.get("meta") or {}
        net = cls(
            buckets=int(payload.get("buckets", DEFAULT_BUCKETS)),
            margin=float(payload.get("margin", 0.0)),
            owners=meta.get("owners") or {},
            regions=meta.get("regions") or {},
            loss=str(payload.get("loss") or "softmax"),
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

    def __getstate__(self) -> Dict[str, Any]:
        return {
            "buckets": self.buckets,
            "margin": self.margin,
            "loss": self.loss,
            "stats": self.stats,
            "space": {
                "owners": self.space.owners,
                "regions": self.space.regions,
            },
            "heads": {
                name: {
                    "classes": head.classes,
                    "thresholds": head.thresholds,
                    "biases": head.biases,
                    "weights": [w.tobytes() for w in head.weights],
                    "quantized": head.quantized,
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
    "COMPRESSION_LEVEL",
    "DEFAULT_BUCKETS",
    "FEDERAL_MARKERS",
    "FORMAT",
    "MARKERS",
    "FeatureSpace",
    "LinearHead",
    "ZernoSP",
    "default_path",
]
