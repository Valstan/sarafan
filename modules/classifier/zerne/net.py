"""ЗЕРНО — целочисленная гранульная сеть для сортировки постов.

**Что это.** Своя технология построения маленьких сетей под одну задачу Сарафана:
разложить пост текстом на гранулы и решить по ним ровно два вопроса — **публиковать
или нет** и **в какую тему**.

**Устройство.**

* **Гранула** — признак (см. ``grains.py``): кусок текста, сведённый к
  идентификатору. Признаков всего два слоя: буквы и форма.
* **Створка** — канал решения: «publish», «delete», «hold» для действия и одна
  створка на тему. У створки есть свой счётчик свидетелей и порог.
* **Голова** — набор створок одного смысла: голова «действие» и голова «тема».

**Своё здесь и где честно.** Новое в этой технологии — не линейная алгебра
(она классическая), а четыре вещи вокруг неё:

1. **Признак — символ, а не слово.** Сеть не знает словаря и не умеет читать
   смысл; она видит набор символов. Правила постулатов Сарафана в большинстве
   случаев описаны ФОРМОЙ поста («заголовок + текст», «телефон + цифры»,
   «доброе утро»), и форма ловится символьно.
2. **Модель — целые счётчики, а не веса с плавающей точкой.** Сеть не
   «обучается» в привычном смысле: она СЧИТАЕТ, сколько раз гранула встретилась
   в постах створки. Отсюда два свойства: обучение воспроизводится до бита, и
   в самой модели счётчики — целые (``uint16``). Дробные числа остаются в
   двух местах: пороги створок и вычисление подъёма — то есть в оценке, а не
   в памяти модели.
3. **Доказательность гранулы, а не вес.** Решает не «сколько раз встретилась»,
   а насколько гранула характерна ИМЕННО для этой створки: подъём (lift)
   считается против остальных створок, и гранула, одинаково частая везде, не
   доказывает ничего. Прототип каждой створки ограничен по размеру — сеть не
   растёт бесконечно, а забывание старых свидетелей встроено в саму
   структуру.
4. **Затухание и прорастание.** Счётчики можно забыть (затухание), а
   повторяющийся набор редких гранул в постах, которых сеть не узнала,
   превращается в **росток** — предложение новой темы.

**Что сеть умеет говорить.** «Не знаю» — честный третий ответ: если лучшая
створка не дотянула до своего порога или две створки идут вровень, сеть не
решает, и пост уходит наверх, к человеку или к большой модели. Молчаливый
неверный ответ дороже отказа.

**Границы.** Сеть видит только текст. Правила, зависящие от района донора,
источника и медиа, остаются в детерминированном конвейере (правило 18
постулатов) — они не про символы, и учить их на символах нельзя.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from modules.classifier.zerne.grains import MAX_GRAIN_REPEAT, grains

#: Имена голов. Действие и тема — разные смыслы, разные створки.
HEAD_ACTION = "action"
HEAD_THEME = "theme"

#: Сколько свидетелей (гранул) створка держит в готовой модели.
MAX_WITNESSES = 512

#: Сколько свидетелей створка держит во время обучения (до финальной обрезки).
SOFT_WITNESS_LIMIT = 2048

#: Порог по умолчанию: минимальный **запас** между лучшей и второй створкой.
#: Решение принимается по запасу, а не по абсолютному счёту: счёт зависит от
#: длины поста и от того, сколько свидетелей у створки, а запас — это
#: «насколько лучшая створка лучше второй», и только он означает уверенность.
DEFAULT_THRESHOLD = 0.0

#: Минимальный запас между лучшей и второй створкой по умолчанию.
DEFAULT_MARGIN = 0.0

#: Сколько свидетелей одного поста учитываются в счёте створки.
#:
#: **Почему не все.** Счёт по всем совпавшим гранулам складывает сотни слабых
#: улик («слово чуть чаще в этой створке») и они перебивают единичную сильную.
#: Из-за этого широкая створка «опубликовать» выигрывала у узкой «удалить»
#: почти всегда (замер: 3005 постов «удалить» уходили в «опубликовать»).
#: Учитываются только сильнейшие улики — сколько их набралось, столько и весит
#: створка.
TOP_EVIDENCE = 8

#: Минимальный подъём гранулы, чтобы она вошла в прототип створки.
#:
#: **Зачем.** Слабый подъём (гранула чуть чаще в этой створке) сам по себе
#: ничего не доказывает, но таких гранул сотни, и их сумма перебивает единичную
#: сильную улику: без отсечения сеть «залипала» на самой многочисленной
#: створке (замер: 3055 постов «удалить» уходили в «опубликовать»).
MIN_LIFT = 1.0

#: Сколько свидетелей оставить створке, у которой иначе не осталось ни одного.
#: Молча выбросить целый класс (например, «hold», где в корпусе девять постов)
#: — значит выпадение класса без следа: сеть никогда его не выберет.
MIN_WITNESSES_FOR_RARE_CLASS = 16

#: Сглаживание в формуле подъёма.
ALPHA = 1.0

#: Сколько постов с одинаковым «отпечатком» нужны, чтобы вырос росток.
SPROUT_MIN_POSTS = 5

#: Сколько гранул в отпечатке ростка.
SPROUT_SEEDS = 8

#: Порог створки, которая не имеет права заявлять: сеть молчит по ней всегда.
SILENT_THRESHOLD = 1e9

#: Лестница кандидатов для порога-запаса: значения нелинейные, потому что
#: запас — это сумма подъёмов, и её масштаб заранее неизвестен.
MARGIN_LADDER: Tuple[float, ...] = (
    0.0,
    0.25,
    0.5,
    1.0,
    1.5,
    2.0,
    3.0,
    4.0,
    6.0,
    8.0,
    12.0,
    16.0,
    24.0,
    32.0,
    48.0,
    64.0,
    96.0,
    128.0,
)

#: Строки, означающие «сеть не знает».
UNKNOWN = "unknown"

#: Служебная тема для всего, что не публикуется.
TRASH_THEME = "мусор"


@dataclass
class Head:
    """Голова сети: створки одного смысла и их счётчики свидетелей."""

    name: str
    classes: List[str] = field(default_factory=list)
    thresholds: List[float] = field(default_factory=list)
    #: Счётчики створок: ``counts[створка][гранула] → сколько раз встретилась``.
    counts: List[Dict[int, int]] = field(default_factory=list)
    #: Счётчики по всем створкам сразу (фон): гранула → сколько раз в сети.
    background: Dict[int, int] = field(default_factory=dict)
    #: Кэш значений подъёма: (счёт, фон) → подъём.
    _lift_cache: Dict[Tuple[int, int], float] = field(default_factory=dict, repr=False)

    def add_class(self, name: str, threshold: float = DEFAULT_THRESHOLD) -> int:
        """Добавить створку; возвращает её индекс."""
        if name in self.classes:
            return self.classes.index(name)
        self.classes.append(name)
        self.thresholds.append(threshold)
        self.counts.append({})
        return len(self.classes) - 1

    # --- Счётчики ----------------------------------------------------------

    def observe(self, class_index: int, grain_counts: Dict[int, int], *, weight: int = 1) -> int:
        """Учесть гранулы поста в створке (то самое «обучение»).

        ``weight`` — вес примера: правка оператора учится вдвое весомее
        подтверждения, потому что подтверждение повторяет то, что сеть и так
        сказала, а правка приносит новый сигнал.
        """
        table = self.counts[class_index]
        added = 0
        for gid, count in grain_counts.items():
            table[gid] = table.get(gid, 0) + count * weight
            self.background[gid] = self.background.get(gid, 0) + count * weight
            added += 1
        self._lift_cache.clear()
        return added

    def lift(self, class_index: int, gid: int) -> float:
        """Насколько гранула характерна для створки против остальных.

        Подъём — это логарифм отношения «сколько раз здесь» к «сколько раз в
        остальных створках». Гранула, одинаково частая везде, даёт подъём около
        нуля и не доказывает ничего: она выпадает из прототипа.
        """
        own = self.counts[class_index].get(gid, 0)
        if not own:
            return 0.0
        others = self.background.get(gid, 0) - own
        key = (own, others)
        cached = self._lift_cache.get(key)
        if cached is None:
            cached = math.log((own + ALPHA) / (others + ALPHA))
            self._lift_cache[key] = cached
        return cached

    def prune(
        self, limit: int = MAX_WITNESSES, min_lift: float = MIN_LIFT, *, rebuild: bool = True
    ) -> int:
        """Оставить у каждой створки только самые доказательные гранулы.

        Прототип ограничен: сеть не растёт бесконечно и не залипает на
        свидетелях прошлого сезона. Обрезка и есть забывание — то, что сеть
        забывает, не хранится вовсе.

        Слабые гранулы (подъём ниже ``min_lift``) выбрасываются тоже: они не
        доказывают ничего, но набираются сотнями и перебивают сильную единичную
        улику.

        **``rebuild`` — почему это важно.** Фон (сколько раз гранула встречалась
        во всех створках) пересобирается по уцелевшим свидетелям. Если
        пересобирать его при каждой обрезке во время обучения, подъёмы считаются
        по всё сужающемуся кругу гранул: створка, у которой гранулы остались,
        начинает «подтверждать» саму себя, и сеть учится не на данных, а на
        собственном эхе. Поэтому при обучении фон не трогаем (``rebuild=False``),
        а пересобираем один раз — в конце, перед калибровкой и оценкой.
        """
        removed = 0
        for index, table in enumerate(self.counts):
            if len(table) <= limit and min_lift <= 0:
                continue
            ranked = sorted(table, key=lambda gid: (-self.lift(index, gid), gid))
            keep = set()
            for gid in ranked:
                if len(keep) >= limit:
                    break
                if self.lift(index, gid) < min_lift:
                    continue
                keep.add(gid)
            if not keep and table:
                # Створка не осилила даже слабых свидетелей (например, «hold»:
                # девять постов в корпусе). Оставить её пустой — значит выбросить
                # класс из сети молча, и сеть его никогда не выберет. Лучше
                # оставить немного слабых свидетелей и показать это в отчёте.
                for gid in ranked[:MIN_WITNESSES_FOR_RARE_CLASS]:
                    keep.add(gid)
            for gid in list(table):
                if gid not in keep:
                    del table[gid]
                    removed += 1
        if not rebuild:
            self._lift_cache.clear()
            return removed
        # Фон пересобирается по уцелевшим свидетелям — иначе он считает
        # гранулы, которых в модели уже нет.
        self.background.clear()
        for table in self.counts:
            for gid, count in table.items():
                self.background[gid] = self.background.get(gid, 0) + count
        self._lift_cache.clear()
        return removed

    # --- Счёт --------------------------------------------------------------

    def scores(self, grain_counts: Dict[int, int]) -> List[float]:
        """Счёт каждой створки по гранулам поста.

        В счёт идут **сильнейшие** совпавшие свидетели (не больше
        ``TOP_EVIDENCE``): их подъём, помноженный на повтор. Сотни слабых
        улик не суммируются — иначе широкая створка всегда выигрывает у узкой.

        Повтор подтверждает улику, но не удваивает её: «доброе утро» ×2 — всё
        ещё одна улика, иначе одна строчка правила перевешивала бы всё
        остальное.
        """
        out: List[float] = []
        for index, table in enumerate(self.counts):
            evidence: List[Tuple[float, int]] = []
            for gid, own in table.items():
                post_count = grain_counts.get(gid)
                if not post_count:
                    continue
                lift = self.lift(index, gid)
                if lift <= 0:
                    continue
                repeat = post_count if post_count < MAX_GRAIN_REPEAT else MAX_GRAIN_REPEAT
                evidence.append((lift * repeat, gid))
            evidence.sort(key=lambda pair: (-pair[0], pair[1]))
            out.append(sum(value for value, _gid in evidence[:TOP_EVIDENCE]))
        return out

    def top(self, scores: Sequence[float]) -> List[int]:
        """Индексы створок по убыванию счёта (стабильно: при равенстве — по индексу)."""
        return sorted(range(len(scores)), key=lambda i: (-scores[i], i))

    def total_witnesses(self) -> int:
        """Сколько свидетелей у головы."""
        return sum(len(table) for table in self.counts)


@dataclass
class Sprout:
    """Росток — предложение новой темы.

    Сеть не знает, как называть тему: имя даёт человек. Поэтому росток живёт
    со статусом ``proposed`` и в сеть попадает только после решения.
    """

    id: str
    seeds: List[int]
    count: int
    examples: List[str] = field(default_factory=list)
    status: str = "proposed"
    name: str = ""


@dataclass
class Decision:
    """Ответ сети по одному посту."""

    action: str = UNKNOWN
    theme: str = UNKNOWN
    action_score: float = 0.0
    theme_score: float = 0.0
    confident: bool = False
    reasons: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, object]:
        return {
            "action": self.action,
            "theme": self.theme,
            "action_score": round(self.action_score, 3),
            "theme_score": round(self.theme_score, 3),
            "confident": self.confident,
            "reasons": list(self.reasons),
        }


class Zerne:
    """Сеть ЗЕРНО: две головы, счётчики гранул, затухание и ростки."""

    def __init__(
        self,
        *,
        margin: float = DEFAULT_MARGIN,
        max_repeat: int = MAX_GRAIN_REPEAT,
    ) -> None:
        self.heads: Dict[str, Head] = {
            HEAD_ACTION: Head(name=HEAD_ACTION),
            HEAD_THEME: Head(name=HEAD_THEME),
        }
        #: Частота гранул (Rare vs Common) — нужна росткам.
        self.df: Dict[int, int] = {}
        self.sprouts: Dict[str, Sprout] = {}
        self.stats: Dict[str, int] = {}
        self.margin = margin
        self.max_repeat = max_repeat
        self._sprout_seq = 0
        #: Накопитель неопознанных постов: отпечаток → счётчик.
        self._unclaimed: Dict[Tuple[int, ...], Dict[str, object]] = {}

    # --- Правки створок ----------------------------------------------------

    def add_class(self, head_name: str, name: str, threshold: float = DEFAULT_THRESHOLD) -> int:
        """Завести створку (новую тему или новый вид действия)."""
        head = self.heads[head_name]
        index = head.add_class(name, threshold)
        self.stats["classes_added"] = self.stats.get("classes_added", 0) + 1
        return index

    def set_threshold(self, head_name: str, class_name: str, threshold: float) -> None:
        """Поставить порог уверенности створке."""
        head = self.heads[head_name]
        if class_name not in head.classes:
            return
        head.thresholds[head.classes.index(class_name)] = float(threshold)

    # --- Предсказание ------------------------------------------------------

    def decide(self, text: str) -> Decision:
        """Что сеть решила про пост.

        Решение принимается по **запасу** между лучшей и второй створкой, а не
        по абсолютному счёту: счёт зависит от длины поста и от числа
        свидетелей у створки, а запас — это «насколько лучшая створка лучше
        второй», и только он означает уверенность.

        Два независимых вопроса: действие и тема. Тема имеет смысл только
        для публикуемого поста — у мусора темы нет.
        """
        counts = grains(text)
        decision = Decision()

        action_head = self.heads[HEAD_ACTION]
        if action_head.classes:
            scores = action_head.scores(counts)
            order = action_head.top(scores)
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
        if theme_head.classes and decision.action == "publish":
            tscores = theme_head.scores(counts)
            torder = theme_head.top(tscores)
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

    # --- Обучение ----------------------------------------------------------

    def learn_text(self, text: str, action: str, theme: str = "") -> Dict[str, int]:
        """Обучить на одном посте с готовым вердиктом.

        Действие учится всегда, тема — только для публикуемых постов: у
        удалённого поста темы нет, и учить её «мусором» значит учить сеть
        спорить с самой собой.
        """
        counts = grains(text)
        report: Dict[str, int] = {}
        if action and action in self.heads[HEAD_ACTION].classes:
            index = self.heads[HEAD_ACTION].classes.index(action)
            report["action"] = self.heads[HEAD_ACTION].observe(index, counts)
            self.stats["learns"] = self.stats.get("learns", 0) + 1
        if action == "publish" and theme and theme not in ("", TRASH_THEME):
            if theme not in self.heads[HEAD_THEME].classes:
                self.add_class(HEAD_THEME, theme)
            index = self.heads[HEAD_THEME].classes.index(theme)
            report["theme"] = self.heads[HEAD_THEME].observe(index, counts)
        return report

    def prune(
        self,
        limit: int = MAX_WITNESSES,
        min_lift: float = MIN_LIFT,
        *,
        rebuild: bool = True,
    ) -> int:
        """Обрезать прототипы створок до заданного размера."""
        removed = 0
        for head in self.heads.values():
            removed += head.prune(limit, min_lift, rebuild=rebuild)
        return removed

    # --- Затухание ---------------------------------------------------------

    def decay(self, factor: int = 2) -> int:
        """Забыть часть свидетелей: счётчики делятся пополам.

        Целые числа — потому и деление целочисленное: голос, который никто не
        подтверждает, слабеет и в конце концов исчезает. Так сеть не залипает
        на темах прошлого сезона.
        """
        if factor < 2:
            raise ValueError("factor должен быть ≥ 2")
        changed = 0
        for head in self.heads.values():
            for table in head.counts:
                for gid, count in list(table.items()):
                    new_count = count // factor
                    if new_count == 0:
                        del table[gid]
                    else:
                        table[gid] = new_count
                    changed += 1
            head.background.clear()
            for table in head.counts:
                for gid, count in table.items():
                    head.background[gid] = head.background.get(gid, 0) + count
            head._lift_cache.clear()
        self.stats["decays"] = self.stats.get("decays", 0) + 1
        return changed

    # --- Ростки (новая тема) ---------------------------------------------

    def _rarest(self, counts: Dict[int, int]) -> List[int]:
        """Самые редкие гранулы поста (по таблице частот).

        Редкая гранула — характерная: «открыто воскресное отделение почты» и
        «открыто воскресное отделение ЖКХ» отличаются редкими оборотами, а не
        общей частью. Без таблицы частот отпечаток ростка был бы шумом.
        """
        if not self.df:
            return sorted(counts)[:SPROUT_SEEDS]
        ranked = sorted(counts, key=lambda gid: (self.df.get(gid, 0), gid))
        return ranked[:SPROUT_SEEDS]

    def observe_unclaimed(self, text: str, example: str = "") -> Optional[Sprout]:
        """Отметить пост, которого сеть не узнала.

        Если такие посты повторяются с одинаковым «отпечатком» редких гранул —
        это и есть зачаток новой темы. Сеть предлагает, человек называет.
        """
        counts = grains(text)
        theme_head = self.heads[HEAD_THEME]
        if not theme_head.classes:
            return None
        scores = theme_head.scores(counts)
        order = theme_head.top(scores)
        best = order[0]
        runner = order[1] if len(order) > 1 else None
        margin = scores[best] - (scores[runner] if runner is not None else 0.0)
        recognised = margin > 0 and margin >= theme_head.thresholds[best] + self.margin
        if recognised:
            return None  # сеть справилась — это не росток
        signature = tuple(self._rarest(counts)[:SPROUT_SEEDS])
        if not signature:
            return None
        bucket = self._unclaimed.setdefault(signature, {"count": 0, "examples": [], "sprout": ""})
        bucket["count"] = int(bucket["count"]) + 1
        examples: List[str] = bucket["examples"]  # type: ignore[assignment]
        if example and len(examples) < 5:
            examples.append(example)
        if int(bucket["count"]) >= SPROUT_MIN_POSTS and not bucket["sprout"]:
            self._sprout_seq += 1
            sprout_id = f"s{self._sprout_seq}"
            sprout = Sprout(
                id=sprout_id,
                seeds=list(signature),
                count=int(bucket["count"]),
                examples=list(examples),
            )
            self.sprouts[sprout_id] = sprout
            bucket["sprout"] = sprout_id
            self.stats["sprouts"] = self.stats.get("sprouts", 0) + 1
            return sprout
        return None

    def accept_sprout(self, sprout_id: str, name: str) -> bool:
        """Принять росток: завести тему и засеять её гранулы."""
        sprout = self.sprouts.get(sprout_id)
        if not sprout or sprout.status != "proposed":
            return False
        index = self.add_class(HEAD_THEME, name)
        table = self.heads[HEAD_THEME].counts[index]
        for gid in sprout.seeds:
            table[gid] = table.get(gid, 0) + 1
            head = self.heads[HEAD_THEME]
            head.background[gid] = head.background.get(gid, 0) + 1
        head = self.heads[HEAD_THEME]
        head._lift_cache.clear()
        sprout.status = "accepted"
        sprout.name = name
        return True

    def reject_sprout(self, sprout_id: str) -> bool:
        """Отклонить росток."""
        sprout = self.sprouts.get(sprout_id)
        if not sprout or sprout.status != "proposed":
            return False
        sprout.status = "rejected"
        return True

    def pending_sprouts(self) -> List[Sprout]:
        """Ростки, ждущие решения человека."""
        return [s for s in self.sprouts.values() if s.status == "proposed"]

    # --- Пороги ------------------------------------------------------------

    def calibrate(self, samples: Iterable[Tuple[str, str]], head_name: str) -> Dict[str, float]:
        """Подобрать минимальный запас, при котором створка ещё решает.

        Запас — порог уверенности: чем он больше, тем реже сеть отвечает и тем
        реже ошибается. Для каждой створки ищем запас, при котором **точность
        среди решённых максимальна**, а решённых не меньше половины случаев,
        где створка лидирует.

        **Абсолютный пол.** Заявленная створка обязана быть лучше **базы
        «всегда назвать самую частую метку»** — иначе она не отвечает, а
        заявляет. Порог «лучше случайного угадывания» (1/8 для восьми тем)
        слишком мягок: тема при 19,5 % точности формально его проходит и при
        этом ошибается в четырёх случаях из пяти. Если створка не обгоняет
        базу, её порог отправляется в бесконечность, и створка молчит.
        """
        head = self.heads[head_name]
        if not head.classes:
            return {}
        prepared = [(grains(text), label) for text, label in samples]
        if not prepared:
            return {}
        total = len(prepared)
        label_counts: Dict[str, int] = {}
        for _counts, label in prepared:
            label_counts[label] = label_counts.get(label, 0) + 1
        # База: всегда назвать самую частую метку набора.
        baseline = max(label_counts.values()) / total if label_counts else 0.0

        # Для каждой створки — случаи, где она лидирует: (запас, метка).
        by_class: Dict[str, List[Tuple[float, str]]] = {}
        for counts, label in prepared:
            scores = head.scores(counts)
            order = head.top(scores)
            best = order[0]
            second = order[1] if len(order) > 1 else None
            margin = scores[best] - (scores[second] if second is not None else 0.0)
            by_class.setdefault(head.classes[best], []).append((margin, label))

        chosen: Dict[str, float] = {}
        for name in head.classes:
            cases = by_class.get(name) or []
            index = head.classes.index(name)
            if not cases:
                chosen[name] = head.thresholds[index]
                continue
            best_threshold = 0.0
            best_accuracy = -1.0
            for candidate in MARGIN_LADDER:
                seen = [case for case in cases if case[0] >= candidate]
                if len(seen) < len(cases) * 0.5:
                    break
                accuracy = sum(1 for _margin, label in seen if label == name) / len(seen)
                if accuracy > best_accuracy:
                    best_accuracy = accuracy
                    best_threshold = candidate
            if best_accuracy < baseline:
                # Створка не обгоняет базу «всегда назвать самую частую метку»:
                # молчит.
                chosen[name] = SILENT_THRESHOLD
            else:
                chosen[name] = best_threshold
            head.thresholds[index] = chosen[name]

        # Проверка головы целиком: если даже с лучшими порогами голова не
        # обгоняет базу, она молчит вся. Иначе получается «уверенно названная»
        # тема, которая ошибается чаще, чем угадывает (замер: тема — 19,5 %
        # при покрытии 90,7 %, то есть четыре из пяти названий неверны).
        decided = correct = 0
        for counts, label in prepared:
            scores = head.scores(counts)
            order = head.top(scores)
            best = order[0]
            second = order[1] if len(order) > 1 else None
            margin = scores[best] - (scores[second] if second is not None else 0.0)
            if margin <= 0 or margin < head.thresholds[best] + self.margin:
                continue
            decided += 1
            if head.classes[best] == label:
                correct += 1
        head_accuracy = correct / decided if decided else 0.0
        self.stats[f"accuracy_{head_name}"] = round(head_accuracy, 4)
        self.stats[f"baseline_{head_name}"] = round(baseline, 4)
        if decided and head_accuracy < baseline:
            for index in range(len(head.classes)):
                head.thresholds[index] = SILENT_THRESHOLD
                chosen[head.classes[index]] = SILENT_THRESHOLD
            self.stats[f"silenced_{head_name}"] = 1
        self.stats[f"threshold_{head_name}"] = len(chosen)
        self.stats[f"samples_{head_name}"] = total
        return chosen

    # --- Размер и счёт -----------------------------------------------------

    def grain_count(self) -> int:
        """Сколько гранул вообще знает сеть."""
        seen = set()
        for head in self.heads.values():
            for table in head.counts:
                seen.update(table.keys())
        return len(seen)

    def witness_count(self) -> int:
        """Сколько свидетелей (пар «створка — гранула») в сети."""
        return sum(head.total_witnesses() for head in self.heads.values())

    def packed_size(self) -> int:
        """Размер модели в байтах (в том виде, в котором она лежит на диске)."""
        from modules.classifier.zerne.store import pack_net

        return len(pack_net(self))
