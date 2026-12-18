"""Сигналы алгоритмического разбора предложек: загрузка, разбор, сопоставление.

**Что это.** Алгоритмический судья не «понимает» текст — он считает веса сигналов.
Сигналы описаны **в файле** (``rules/ad_network_signals.json``): признаки заявки,
мусора и обычного поста с их весами. Файл правится руками, без релиза кода, —
ровно так же, как ``rules/ad_network.md`` для нейросетевого судьи.

**Почему не в коде.** Редакционное решение владельца («пристройство животных —
мусор») не должно требовать выкатки. Файл — единственный источник сигналов:
в коде их нет, поэтому разойтись они не могут.

**Путь файла.** Переопределяется env ``AD_NETWORK_SIGNALS_PATH``: на боевой
машине файл должен оставаться **вне git** (tracked-файл, правленый на проде,
ломает ``git pull`` грязным деревом — ADR-0002). Если переопределённый путь
не читается — берётся репозиторный файл, а не «пустые правила»: работа не
встаёт из-за того, что файл на диске переехал.

**Битая регулярка обезвреживается сама.** Ошибка компиляции отключает **только
свой** шаблон (запись в лог), остальные сигналы работают: одна опечатка в файле
не должна обнулять весь набор и вставать весь бэклог предложок.

**Выученный слой.** Правки оператора обучают не текст, а **веса сигналов**:
одобренное правило вида ``[algo] signal=trash.greeting weight=1`` меняет вес
конкретного сигнала (вес 0 — сигнал выключен). Формат разбирает
:mod:`modules.ad_network.rules`; сам разбор — в :mod:`modules.ad_network.algo_judge`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: Файл сигналов (в каталоге ``rules/``).
SIGNALS_FILE = "ad_network_signals.json"

#: Переопределение пути к файлу сигналов (на боевой машине — вне git).
ENV_SIGNALS_PATH = "AD_NETWORK_SIGNALS_PATH"

#: Сопоставители сигнала. ``regex`` — обычный шаблон; ``no_content`` — «в тексте
#: нет ни букв, ни цифр» (пусто, одни эмодзи, одни знаки препинания);
#: ``foreign_place`` — «объявление из чужого места» (см. раздел «Места»).
MATCHER_REGEX = "regex"
MATCHER_NO_CONTENT = "no_content"
MATCHER_FOREIGN_PLACE = "foreign_place"
MATCHER_OWN_PLACE = "own_place"

#: Исходы разбора — те же четыре, что у нейросетевого судьи.
OUTCOME_AD_REQUEST = "ad_request"
OUTCOME_TRASH = "trash"
OUTCOME_REGULAR = "regular"
OUTCOME_HOLD = "hold"

OUTCOMES = (OUTCOME_AD_REQUEST, OUTCOME_TRASH, OUTCOME_REGULAR, OUTCOME_HOLD)

#: Пороги по умолчанию, если в файле их нет.
DEFAULT_THRESHOLDS: Dict[str, int] = {
    OUTCOME_AD_REQUEST: 3,
    OUTCOME_TRASH: 3,
    OUTCOME_REGULAR: 2,
}

_LETTER_RE = re.compile(r"[a-zа-яё]", re.IGNORECASE)
_DIGIT_RE = re.compile(r"\d")

#: Русские окончания, которые отбрасываются при сравнении названий мест
#: («Кумёны» и «по Кумёну» — одно место).
_PLACE_ENDINGS: Tuple[str, ...] = (
    "ами",
    "ями",
    "ого",
    "его",
    "ому",
    "ему",
    "ыми",
    "ими",
    "ой",
    "ей",
    "ый",
    "ий",
    "ая",
    "яя",
    "ое",
    "ее",
    "ые",
    "ие",
    "ам",
    "ям",
    "ах",
    "ях",
    "ом",
    "ем",
    "ов",
    "ев",
    "ю",
    "у",
    "а",
    "я",
    "ы",
    "и",
    "о",
    "е",
    "й",
)

#: «по <Место>» / «из <Место>» — с заглавной буквы: только так видно, что это
#: название, а не обычное слово («по адресу», «из дома» — с маленькой).
#: Дефис и внутренние заглавные разрешены: «Кирово-Чепецк» — одно название.
#: Предлог в любом регистре («По Кумёну…», «Из Кирова…»), а вот само название —
#: строго с заглавной: иначе «по адресу» стало бы «местом».
_PLACE_REF_RE = re.compile(r"(?:^|[\s,.;!?()\[\]])(по|из|По|Из|ПО|ИЗ)\s+([А-ЯЁ][а-яёА-ЯЁ-]*)")


def place_stem(word: str) -> str:
    """Основа названия места: без окончания («Кумёны» → «кумен»)."""
    base = normalize(word).strip()
    if len(base) <= 4:
        return base
    for ending in _PLACE_ENDINGS:
        if base.endswith(ending) and len(base) - len(ending) >= 3:
            return base[: -len(ending)]
    return base


def is_own_place(word: str, own_places: Sequence[str]) -> bool:
    """Наше ли это место (список своих районов — из файла сигналов).

    Сравнение идёт по **основам** («Кумёны» и «по Кумёну» — одно место) и
    осторожно: основа короче шести символов совпадает только целиком. Иначе
    «Киров» считался бы нашим местом из-за «Кирово-Чепецка» и «Кировской
    области», а объявление из чужого города перестало бы быть мусором.
    """
    stem = place_stem(word)
    if not stem:
        return False
    for place in own_places or []:
        other = place_stem(place)
        if not other:
            continue
        if stem == other:
            return True
        if len(stem) >= 6 and stem.startswith(other) and len(stem) - len(other) <= 3:
            return True
    return False


def get_rules_dir() -> Path:
    """Каталог правил: env ``AD_NETWORK_RULES_DIR`` либо ``rules/`` в корне репо."""
    raw = (os.getenv("AD_NETWORK_RULES_DIR") or "").strip()
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parents[2] / "rules"


def get_signals_path() -> Path:
    """Путь к файлу сигналов: env ``AD_NETWORK_SIGNALS_PATH`` либо ``rules/``."""
    raw = (os.getenv(ENV_SIGNALS_PATH) or "").strip()
    if raw:
        return Path(raw)
    return get_rules_dir() / SIGNALS_FILE


def normalize(text: str) -> str:
    """Нормализовать текст для сопоставления: нижний регистр, «ё»→«е», один пробел."""
    lowered = (text or "").lower().replace("ё", "е")
    return re.sub(r"\s+", " ", lowered).strip()


@dataclass
class Signal:
    """Один сигнал: исход, вес, причина (её видит человек) и шаблоны."""

    id: str
    outcome: str
    weight: int
    reason: str
    matcher: str = MATCHER_REGEX
    patterns: List[str] = field(default_factory=list)
    compiled: List["re.Pattern[str]"] = field(default_factory=list)
    broken: int = 0
    suppress_if_district: bool = False

    def with_weight(self, weight: int) -> "Signal":
        """Копия сигнала с другим весом (выученное правило)."""
        return Signal(
            id=self.id,
            outcome=self.outcome,
            weight=int(weight),
            reason=self.reason,
            matcher=self.matcher,
            patterns=list(self.patterns),
            compiled=list(self.compiled),
            broken=self.broken,
            suppress_if_district=self.suppress_if_district,
        )


@dataclass
class SignalSet:
    """Набор сигналов с порогами, местами и отпечатком (в вердикт пишется он)."""

    signals: List[Signal]
    thresholds: Dict[str, int]
    version: str
    source: str
    own_places: List[str] = field(default_factory=list)
    commercial_markers: List[str] = field(default_factory=list)
    address_stems: List[str] = field(default_factory=list)

    def by_id(self, signal_id: str) -> Optional[Signal]:
        for sig in self.signals:
            if sig.id == signal_id:
                return sig
        return None


@dataclass
class Match:
    """Сработавший сигнал и набранный им вес."""

    signal: Signal
    weight: int
    evidence: str


def compile_patterns(
    signal_id: str, patterns: Sequence[str]
) -> Tuple[List["re.Pattern[str]"], int]:
    """Скомпилировать шаблоны сигнала. Битый шаблон отключается, сигнал — нет."""
    compiled: List["re.Pattern[str]"] = []
    broken = 0
    for raw in patterns or []:
        pattern = str(raw or "").strip()
        if not pattern:
            continue
        try:
            compiled.append(re.compile(pattern))
        except re.error as e:
            broken += 1
            logger.warning(
                "ad network: шаблон сигнала %s не скомпилирован (%s) — отключён: %r",
                signal_id,
                e,
                pattern[:120],
            )
    return compiled, broken


#: Внутренний псевдоним (историческое имя).
_compile_patterns = compile_patterns


def _build(payload: Dict[str, object], source: str) -> Optional[SignalSet]:
    """Собрать набор сигналов из разобранного JSON."""
    raw_signals = payload.get("signals")
    if not isinstance(raw_signals, list) or not raw_signals:
        logger.error("ad network: в файле сигналов %s нет ни одного сигнала", source)
        return None

    thresholds = dict(DEFAULT_THRESHOLDS)
    raw_thresholds = payload.get("thresholds")
    if isinstance(raw_thresholds, dict):
        for key, value in raw_thresholds.items():
            try:
                thresholds[str(key)] = int(value)
            except (TypeError, ValueError):
                logger.warning(
                    "ad network: порог %r в %s не число — беру дефолт %s",
                    key,
                    source,
                    DEFAULT_THRESHOLDS.get(str(key)),
                )

    signals: List[Signal] = []
    for item in raw_signals:
        if not isinstance(item, dict):
            continue
        signal_id = str(item.get("id") or "").strip()
        outcome = str(item.get("outcome") or "").strip()
        if not signal_id or outcome not in OUTCOMES:
            logger.warning("ad network: сигнал %r пропущен (нет id или неизвестный исход)", item)
            continue
        try:
            weight = int(item.get("weight", 1))
        except (TypeError, ValueError):
            weight = 1
        matcher = str(item.get("matcher") or MATCHER_REGEX).strip()
        patterns = item.get("patterns")
        patterns = [str(p) for p in patterns] if isinstance(patterns, list) else []
        compiled, broken = _compile_patterns(signal_id, patterns)
        signals.append(
            Signal(
                id=signal_id,
                outcome=outcome,
                weight=weight,
                reason=str(item.get("reason") or "").strip()[:400],
                matcher=matcher,
                patterns=patterns,
                compiled=compiled,
                broken=broken,
                suppress_if_district=bool(item.get("suppress_if_district")),
            )
        )

    if not signals:
        logger.error("ad network: в файле сигналов %s не осталось ни одного рабочего", source)
        return None

    places = payload.get("places")
    own_places: List[str] = []
    commercial_markers: List[str] = []
    address_stems: List[str] = []
    if isinstance(places, dict):
        raw_own = places.get("own")
        if isinstance(raw_own, list):
            own_places = [str(p).strip().lower() for p in raw_own if str(p).strip()]
        raw_markers = places.get("commercial_markers")
        if isinstance(raw_markers, list):
            commercial_markers = [str(p).strip().lower() for p in raw_markers if str(p).strip()]
        raw_address = places.get("address")
        if isinstance(raw_address, list):
            address_stems = sorted(
                {
                    place_stem(str(p))
                    for p in raw_address
                    if str(p).strip() and len(place_stem(str(p))) >= 5
                }
            )

    return SignalSet(
        signals=signals,
        thresholds=thresholds,
        version=fingerprint(signals, thresholds),
        source=source,
        own_places=own_places,
        commercial_markers=commercial_markers,
        address_stems=address_stems,
    )


def fingerprint(signals: Sequence[Signal], thresholds: Dict[str, int]) -> str:
    """Отпечаток набора сигналов — по нему вердикт помнит, по чему вынесен."""
    parts = [
        f"{sig.id}|{sig.outcome}|{sig.weight}|{sig.matcher}|{';'.join(sig.patterns)}"
        for sig in sorted(signals, key=lambda s: s.id)
    ]
    parts.append("thresholds:" + ",".join(f"{k}={thresholds[k]}" for k in sorted(thresholds)))
    return hashlib.sha1("\n".join(parts).encode("utf-8", "replace")).hexdigest()[:10]


#: Внутренний псевдоним (историческое имя).
_fingerprint = fingerprint


def load_signal_set(path: Optional[Path] = None) -> Optional[SignalSet]:
    """Загрузить набор сигналов. ``None`` — файла нет или он нечитаем.

    Отсутствие сигналов — это **не** «всё мусор» и не «всё заявки»: судья без
    сигналов не выносит вердикта вовсе, предложка ждёт и разбор повторим.
    """
    target = path if path is not None else get_signals_path()
    signal_set = _load_from(target)
    if signal_set is not None:
        return signal_set

    # Переопределённый путь не читается — берём репозиторный файл: работа не
    # встаёт из-за того, что файл на диске переехал. Наоборот не делаем:
    # переопределённый файл, который прочитан, — источник истины, иначе правка
    # на боевой машине молча игнорировалась бы.
    fallback = get_rules_dir() / SIGNALS_FILE
    if path is not None or Path(target) == fallback:
        return None
    fallback_set = _load_from(fallback)
    if fallback_set is not None:
        logger.warning(
            "ad network: сигналы взяты из репозитория (%s) — %s не читается",
            fallback,
            target,
        )
    return fallback_set


def _load_from(target: Path) -> Optional[SignalSet]:
    """Прочитать набор сигналов из файла. ``None`` — файла нет или он нечитаем."""
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        logger.error("ad network: файл сигналов не найден: %s", target)
        return None
    except (OSError, ValueError) as e:
        logger.error("ad network: файл сигналов не прочитан (%s): %s", e, target)
        return None

    try:
        payload = json.loads(raw)
    except ValueError as e:
        logger.error("ad network: файл сигналов не разобран (%s): %s", e, target)
        return None
    if not isinstance(payload, dict):
        logger.error("ad network: файл сигналов — не объект: %s", target)
        return None
    return _build(payload, str(target))


def apply_overrides(signal_set: SignalSet, overrides: Sequence[Dict[str, object]]) -> SignalSet:
    """Применить выученные правила вида «сигнал → вес».

    Правило с неизвестным id игнорируется (правило может остаться в файле, а
    сигнала может уже не быть). Вес 0 — сигнал выключен целиком.
    """
    if not overrides:
        return signal_set
    changed = False
    signals: List[Signal] = []
    for sig in signal_set.signals:
        new_weight = sig.weight
        for rule in overrides:
            if str(rule.get("signal") or "") != sig.id:
                continue
            try:
                weight = int(rule.get("weight"))
            except (TypeError, ValueError):
                continue
            if weight != new_weight:
                new_weight = weight
                changed = True
        signals.append(sig.with_weight(new_weight) if new_weight != sig.weight else sig)
    if not changed:
        return signal_set
    return SignalSet(
        signals=signals,
        thresholds=dict(signal_set.thresholds),
        version=_fingerprint(signals, signal_set.thresholds),
        source=signal_set.source,
        own_places=list(signal_set.own_places),
        commercial_markers=list(signal_set.commercial_markers),
        # ⚠️ **Основания названий мест — обязаны пережить пересборку набора.**
        # Без них замолкает сопоставитель «наше место»: пост «поздравляем жителей
        # Слободского района» перестал бы узнаваться как обычный (и ушёл бы в
        # мусор) — и молча, с первого же принятого правила веса.
        address_stems=list(signal_set.address_stems),
    )


def _own_place(text: str, signal_set: SignalSet) -> str:
    """Упомянуто ли наше место («жителей Слободского района»). Основа или ''.

    Сравнение по **основе** и по началу слова: «Слободского района»,
    «Слободской район», «Слободское» — всё одно место. Основы короче пяти
    символов не берём: они ловят посторонние слова («уни» внутри «коммунист»).
    """
    body = normalize(text)
    if not body or not signal_set.address_stems:
        return ""
    words = re.findall(r"[a-zа-я]+", body)
    for word in words:
        for stem in signal_set.address_stems:
            if len(stem) >= 5 and word.startswith(stem):
                return stem
    return ""


def _district_fact(text: str, signal_set: SignalSet) -> bool:
    """Есть ли в тексте факт о нашем районе.

    Факт — это либо упоминание нашего места, либо «в нашем районе/городе» и
    подобное (шаблоны сигнала ``regular.district``). Факт о районе отличает
    «поздравление жителей Слободского района» (обычный пост) от «доброе
    утро» (мусор) — ровно как в файле правил.
    """
    if _own_place(text, signal_set):
        return True
    body = normalize(text)
    for sig in signal_set.signals:
        if not sig.id.startswith("regular.district"):
            continue
        for pattern in sig.compiled:
            if pattern.search(body):
                return True
    return False


def _foreign_place(text: str, signal_set: SignalSet) -> str:
    """Свидетельство «объявление из чужого места» либо пустая строка.

    Правило разбора относит к мусору объявления из другого города или района
    («по Кумёну», «продам из Кирова»). Место видно по **заглавной букве** —
    поэтому поиск идёт по исходному тексту, а не по нормализованному.

    Условия, все четыре:
    - в тексте есть коммерческий маркер («продам», «реклама», «услуги»);
    - есть конструкция «по <Место>» или «из <Место>» с заглавной буквы;
    - место **не наше** (список своих районов — из файла сигналов);
    - длина названия — от 4 символов (иначе это не название).
    """
    body = normalize(text)
    if not signal_set.commercial_markers:
        return ""
    if not any(marker in body for marker in signal_set.commercial_markers):
        return ""
    for match in _PLACE_REF_RE.finditer(text or ""):
        word = match.group(2)
        if len(word) < 4:
            continue
        if is_own_place(word, signal_set.own_places):
            continue
        return f"{match.group(1)} {word}"
    return ""


def match_signals(text: str, signal_set: SignalSet) -> List[Match]:
    """Сработавшие сигналы с их весом и свидетельством (какой шаблон зацепил)."""
    body = normalize(text)
    if not body:
        return []
    matches: List[Match] = []
    district_fact = _district_fact(text, signal_set)
    for sig in signal_set.signals:
        if sig.weight <= 0:
            continue
        if sig.suppress_if_district and district_fact:
            continue
        evidence = ""
        if sig.matcher == MATCHER_NO_CONTENT:
            if not _LETTER_RE.search(body) and not _DIGIT_RE.search(body):
                evidence = "в тексте нет ни букв, ни цифр"
        elif sig.matcher == MATCHER_FOREIGN_PLACE:
            evidence = _foreign_place(text, signal_set)
        elif sig.matcher == MATCHER_OWN_PLACE:
            evidence = _own_place(text, signal_set)
        else:
            for pattern in sig.compiled:
                match = pattern.search(body)
                if match:
                    evidence = match.group(0).strip()[:120]
                    break
        if evidence:
            matches.append(Match(signal=sig, weight=sig.weight, evidence=evidence))
    return matches


__all__ = (
    "DEFAULT_THRESHOLDS",
    "ENV_SIGNALS_PATH",
    "MATCHER_FOREIGN_PLACE",
    "MATCHER_NO_CONTENT",
    "MATCHER_OWN_PLACE",
    "MATCHER_REGEX",
    "OUTCOMES",
    "OUTCOME_AD_REQUEST",
    "OUTCOME_HOLD",
    "OUTCOME_REGULAR",
    "OUTCOME_TRASH",
    "SIGNALS_FILE",
    "Match",
    "Signal",
    "SignalSet",
    "apply_overrides",
    "compile_patterns",
    "get_rules_dir",
    "get_signals_path",
    "is_own_place",
    "load_signal_set",
    "match_signals",
    "normalize",
    "place_stem",
)
