"""Разбор доноров: общие группы и доноры, которые молчат (P236 / P235).

**Что это чинит.** Два хвоста, которые остались за владельцем:

* **общие группы** (P236) — одна VK-группа заведена в нескольких регионах.
  Правило «город региона против города группы» (см.
  ``scripts/dedupe_shared_communities.py``) решает только случай, когда город
  группы совпал с городом **главной** группы региона. Остаются два класса:
  группа из деревни (город региона — районный центр, а группа живёт в селе) и
  группа, которая **честно охватывает несколько районов** («Объявления Свеча,
  Лебяжье, Даровской, Котельнич»). Первый класс решается локалитетом из
  названия группы, второй — не решается ничем: такая группа в нескольких
  районах и **должна** там быть.
* **молчащие доноры** (P235) — тема без слота в beat-расписании
  (``nauka``, ``sosed``, ``molodezh``, ``selhoz``, ``zdorovie``, ``priroda``,
  ``promyshlennost``): волны такой темы нет, и донор не публикуется вообще.
  Часть таких доноров вынужденно молчала и до 24.11 — прежнюю тему
  восстановить не из чего (в журнале публикаций их нет).

**Что делает модуль.** По данным решает, что можно решить **автоматически**,
и отдаёт остальное с рекомендацией и объяснением: решение остаётся за
человеком, но не с нуля — с подготовленным вариантом.

**Как решает автоматически.** По названию группы ищутся **локалитеты наших
регионов** (``RegionConfig.localities`` + название региона). Сравнение — по
основе слова, а не по подстроке: «Елабужского района» ← «Елабуга», «Молодежь
Советск43» ← «Советск».

**Чего не делает.** Ничего не пишет: модуль только считает и советует. Запись
делает либо ``scripts/donor_triage.py --apply`` (с файлом решений), либо
страница разбора (``/donor-triage``) — по одному и тому же коду, чтобы
headless- и браузерный пути не разошлись.
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

#: Темы, у которых есть слот в beat-расписании (см.
#: ``scripts/restore_silenced_categories.py``): донор в такой теме публикуется.
SLOTTED_THEMES = ("novost", "reklama", "kultura", "sport", "admin", "union", "detsad")

#: Темы **без** слота: донор в них не публикуется (молчит).
NO_SLOT_THEMES = (
    "sosed",
    "molodezh",
    "zdorovie",
    "nauka",
    "selhoz",
    "priroda",
    "promyshlennost",
)

#: Тема, куда рекомендуем переводить локального донора, который молчит:
#: новости района — единственная тема, где любая местная группа уместна.
DEFAULT_SILENT_THEME = "novost"

#: Причина, которой помечаем выключенного донора.
REASON_SHARED = "pool_shared_group"
REASON_NOT_LOCAL = "not_local_region"
REASON_DORMANT = "dormant_t1_auto"

#: Минимальная длина слова, чтобы искать его основу (короче — слишком много
#: случайных совпадений: «св», «ун», «ок»).
_MIN_STEM_LEN = 5

#: Длина ключа сопоставления. Четыре буквы хватает, чтобы падеж не ломал
#: совпадение: «Елабужского района» и «Елабуга» дают один ключ «елабу»,
#: «Ютазы» и «Ютаза» — «ютаз».
_KEY_LEN = 4

#: Слова-мусор, которые встречаются в названиях групп и ничего не значат.
#: Часть из них — типовые прилагательные («малые», «верхние»): они и в
#: названии НП, и в любом названии группы, и совпали бы с чужими регионами.
#: Список закрыт по всем формам таких прилагательных: сопоставление идёт по
#: первым четырём буквам, и «стари» из «Старые Ерыклы» ловил сразу полтора
#: десятка чужих деревень («Старое Дрожжаное», «Старые Нары», …).
_NOISE_WORDS = (
    "инфо",
    "группа",
    "официальная",
    "официальный",
    "сообщество",
    "новости",
    "малые",
    "малая",
    "малое",
    "малый",
    "большие",
    "большая",
    "большое",
    "большой",
    "верхние",
    "верхний",
    "верхняя",
    "верхнее",
    "нижние",
    "нижний",
    "нижняя",
    "нижнее",
    "новый",
    "новая",
    "новые",
    "новое",
    "старая",
    "старый",
    "старые",
    "старое",
    "средние",
    "средняя",
    "среднее",
    "русские",
    "русская",
    "русское",
    "русский",
    "татарские",
    "татарская",
    "татарское",
    "татарский",
    "черные",
    "черная",
    "черное",
    "черный",
    "село",
    "деревня",
    "поселок",
    "город",
    "район",
    "района",
)


def norm_text(value: Optional[str]) -> str:
    """Привести текст к сравнимому виду: нижний регистр, «ё»→«е», без пунктуации.

    Пунктуация заменяется пробелом — иначе «Зуевка-Фалёнки» не нашлось бы по
    локалитету «Фалёнки».
    """
    text = (value or "").strip().lower().replace("ё", "е")
    text = re.sub(r"[^0-9a-zа-я]+", " ", text)
    return " ".join(text.split())


def stem(word: str) -> str:
    """Ключ сопоставления слова: первые ``_KEY_LEN`` букв.

    Ключ, а не подстрока: «Елабужского района» и «Елабуга» — одно и то же
    место, но разными буквами в конце.
    """
    return word[:_KEY_LEN]


#: Минимальная длина маркера района. Короче — слишком много случайных
#: совпадений («мало», «верх», «татар»).
_MARKER_LEN = 5

#: Слова, которые не называют район, а только страну/область/тип пункта.
_NOT_DISTRICT_WORDS = (
    "инфо",
    "новости",
    "новость",
    "область",
    "области",
    "район",
    "города",
    "город",
)

#: Разделитель районной части в названии региона — дефис **с пробелами**.
#: Дефис внутри названия района («МАРИ-ТУРЕКСКИЙ», «КИРОВО-ЧЕПЕЦК») разделителем
#: не является: резать по нему нельзя, иначе район теряет маркер (P269).
_DISTRICT_SEP_RE = re.compile(r"\s+-\s+")


def district_part(region_name: Optional[str]) -> str:
    """Районная часть названия региона — то, что называет наш район.

    Название региона начинается с названия района («ТУЖА, Кировская область»,
    «ЛАИШЕВО - ИНФО»), дальше идёт либо суффикс «- ИНФО», либо область.
    Суффикс отделяем по **последнему** разделителю « - »: дефис внутри
    названия района («КИРОВО-ЧЕПЕЦК») разделителем не является, и резать по
    первому дефису нельзя — так «МАРИ-ТУРЕКСКИЙ - ИНФО» терял половину
    названия и маркер района (P269).

    «ТУЖА, Кировская область» → «ТУЖА»: запятая отделяет район от области.
    """
    text = (region_name or "").strip()
    if not text:
        return ""
    separators = list(_DISTRICT_SEP_RE.finditer(text))
    if separators:
        text = text[: separators[-1].start()]
    return text.split(",")[0].strip()


def district_words(region_name: Optional[str]) -> List[str]:
    """Значимые слова районной части названия региона.

    Без слов-мусора («инфо», «группа») и без слов «не район» («район»,
    «область»): они не называют район и только засоряли бы разбор.
    """
    words: List[str] = []
    for word in norm_text(district_part(region_name)).split():
        if word in _NOISE_WORDS or word in _NOT_DISTRICT_WORDS:
            continue
        words.append(word)
    return words


def district_markers(region_name: Optional[str]) -> List[str]:
    """Маркеры района по его названию: «ВЕРХНИЙ УСЛОН - ИНФО» → «услон».

    Берутся **начала всех значимых слов** районной части (по 5 букв): они
    одинаковы в именительном и прилагательном падеже («Елабуга» /
    «Елабужского района»), поэтому описание вида «... Верхнеуслонского
    муниципального района» узнаёт свой район. Раньше районная часть
    обрезалась по первому дефису, и название с дефисом внутри («МАРИ-ТУРЕКСКИЙ
    - ИНФО») теряло маркер вовсе — отсюда и «все слова», а не первое (P269).

    Типовые слова («верхний», «нижний», «малые») в маркер не идут: они
    принадлежат десяткам наших районов и только засоряли бы разбор.
    """
    return [word[:_MARKER_LEN] for word in district_words(region_name) if len(word) >= _MARKER_LEN]


def district_compound_marker(region_name: Optional[str]) -> str:
    """Составной маркер района: «МАРИ-ТУРЕКСКИЙ - ИНФО» → «мари турек».

    Нужен там, где слово-маркер **не уникально**: «Турек» — общий ключ с
    «Русский Турек» (ur), и словом-маркером быть не может, а назвать район
    надо (P269). Составной маркер называет район целиком («мари турек»),
    поэтому чужим быть не может.

    Пустая строка — в названии меньше двух значимых слов: составной маркер
    тогда не отличается от обычного.
    """
    words = district_words(region_name)
    if len(words) < 2:
        return ""
    return " ".join(word[:_MARKER_LEN] for word in words)


def _region_words(region_name: Optional[str], localities: Iterable[str]) -> List[str]:
    """Все значимые слова региона: название + локалитеты.

    Ровно то, что видит ``LocalityIndex``: по тем словам сверяется название
    группы, и по ним же проверяется уникальность маркера.
    """
    words = [w for w in norm_text(region_name or "").split() if w not in _NOISE_WORDS]
    for locality in localities:
        words.extend(w for w in norm_text(str(locality or "")).split() if w not in _NOISE_WORDS)
    return words


def _region_claims(
    regions: Dict[int, Any],
    locality_index: Optional["LocalityIndex"] = None,
) -> Dict[str, Set[int]]:
    """Кто занимает каждый ключ (первые четыре буквы слова).

    Ключи берутся из ``LocalityIndex`` — того же, по которому сверяется
    название группы. Иначе проверка уникальности смотрела бы на другую
    сеть, чем разбор, и маркер, общий у двух районов, прошёл бы как
    уникальный.

    Ключ — тот же, что у ``stem``: падеж не должен ломать сопоставление, но
    и различать районы ключ в четыре буквы не может — именно поэтому «Турек»
    и «Русский Турек» делят один ключ.
    """
    owners: Dict[str, Set[int]] = defaultdict(set)
    if locality_index is not None:
        for key, bucket in locality_index.stem_owners().items():
            owners[key].update(bucket)
        return owners
    for region_id, region in regions.items():
        words = _region_words(str(getattr(region, "name", "") or ""), [])
        for word in words:
            if len(word) >= _KEY_LEN:
                owners[stem(word)].add(int(region_id))
    return owners


def _phrase_holds(words: List[str], prefixes: List[str]) -> bool:
    """Есть ли в словах подряд идущие слова, начинающиеся с этих префиксов."""
    count = len(prefixes)
    if not count or len(words) < count:
        return False
    for start in range(len(words) - count + 1):
        if all(words[start + i].startswith(prefixes[i]) for i in range(count)):
            return True
    return False


def _network_phrases(
    regions: Dict[int, Any],
    locality_index: Optional["LocalityIndex"] = None,
) -> Dict[int, List[List[str]]]:
    """Фразы всей сети: районная часть названия + локалитеты, по словам.

    Берутся из ``LocalityIndex`` — той же сети, по которой идёт разбор
    названия группы. Иначе составной маркер мог бы считаться уникальным
    из-за того, что чужой район в проверку не попал.
    """
    out: Dict[int, List[List[str]]] = defaultdict(list)
    if locality_index is not None:
        for region_id, name in locality_index.names_by_region.items():
            words = norm_text(district_part(name)).split()
            if words:
                out[int(region_id)].append(words)
        for region_id, localities in locality_index.by_region.items():
            for locality in localities:
                words = norm_text(str(locality or "")).split()
                if words:
                    out[int(region_id)].append(words)
        return out
    for region_id, region in regions.items():
        words = norm_text(district_part(str(getattr(region, "name", "") or ""))).split()
        if words:
            out[int(region_id)].append(words)
    return out


def unique_district_markers(
    regions: Dict[int, Any],
    locality_index: Optional["LocalityIndex"] = None,
) -> Dict[int, List[str]]:
    """Маркеры района по названию **с проверкой уникальности по сети**.

    **Зачем проверка.** Маркер — это правило «название группы называет наш
    район». Если тот же маркер (или тот же ключ) носит и другой район,
    маркер ничего не различает: группа чужого района уедет не в «чужой», а
    в «не знаю» — или, что хуже, в «чужой» по ошибке. Тогда такой маркер
    выключается целиком: лучше «не знаю», чем «чужой» по ошибке (P269).

    **Что проверяется.**
    * маркер не совпадает с маркером другого региона;
    * маркер не совпадает с **общим ключом** другого района — пример из
      P269: «Турек» делит ключ с «Русский Турек» (ur).

    **Что с составным маркером.** Если ни один слово-маркер не уникален,
    берётся составной маркер района («мари турек»): он называет район
    целиком, поэтому чужим быть не может. Он тоже проверяется — на
    совпадение с такой же последовательностью слов у другого района.

    **Чего проверка не трогает.** Районы, в названии которых **нет дефиса**,
    оставляют маркеры как были: правило «название называет чужой район»
    должно работать как работало, а не «поправиться» (P269). Проверка
    включается там, где маркеры изменились из-за разбора названия.
    """
    claims = _region_claims(regions, locality_index)
    phrases = _network_phrases(regions, locality_index)
    out: Dict[int, List[str]] = {}
    for region_id, region in regions.items():
        name = str(getattr(region, "name", "") or "")
        candidates = district_markers(name)
        if "-" not in district_part(name):
            out[int(region_id)] = candidates
            continue
        # Название с дефисом: слово-маркер сам по себе районы не различает
        # («Кирово» — город области, «Камск» — «Камские Поляны» в nizhnekamsk),
        # поэтому маркеры проверяются на уникальность по сети.
        unique = [
            marker for marker in candidates if claims.get(stem(marker), set()) <= {int(region_id)}
        ]
        if not unique:
            compound = district_compound_marker(name)
            if compound and not any(
                other_id != int(region_id)
                and any(_phrase_holds(words, compound.split(" ")) for words in other_phrases)
                for other_id, other_phrases in phrases.items()
            ):
                unique = [compound]
        out[int(region_id)] = unique
    return out


@dataclass(frozen=True)
class _RegionRow:
    """Название и тип региона — когда маркеры собираются по самому индексу."""

    name: str
    kind: str


@dataclass(frozen=True)
class LocalityPlace:
    """Место (название) региона — вместе со словами названия.

    **Зачем хранить целиком.** Правило «название называет наш район» должно
    отличать «Мари-Турек» (наше место целиком) от «Турек» (слово из названия
    чужого места «Русский Турек»). Одного ключа в четыре буквы для этого
    мало: «Нолинск» и «Нолишки» делят ключ «ноли», а это разные места.

    * ``words`` — значимые слова (без слов-мусора): по ним судят, названо ли
      место целиком;
    * ``all_words`` — все слова названия: слово-признак («Русский»,
      «Верхняя») отличает одно место от другого, и без него «Мари-Турек» не
      отличить от «Турека» (P271).
    """

    label: str
    words: Tuple[str, ...]
    all_words: Tuple[str, ...]


def _covers_key(group_word: str, place_word: str) -> bool:
    """Правило индекса: длинное слово — по первым четырём буквам, короткое — точно."""
    if len(group_word) >= _MIN_STEM_LEN:
        return group_word[:_KEY_LEN] == place_word[:_KEY_LEN]
    return group_word == place_word


#: Падежные окончания, которыми слово продолжается: «Нолинского» — «Нолинск» +
#: «ого», «Холуницу» — «Холуница» + «у». Хвост короче двух букв не считается:
#: «Лумарь» — это не «Лум» в падеже, а «Николая» — не «Никола».
_CASE_TAILS = (
    "ами",
    "ями",
    "ого",
    "ому",
    "ыми",
    "ими",
    "ых",
    "им",
    "ым",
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
    "ов",
    "ев",
    "ем",
    "ом",
    "ою",
    "ую",
    "ам",
    "ах",
)


def _covers_name(group_word: str, place_word: str) -> bool:
    """Строгий признак: слово места — начало слова названия (или равно ему).

    Ключ для этого не годится: «Нолинск» и «Нолишки» делят ключ «ноли», но
    это **разные** места. Слово-признак («Нолинского» → «Нолинск») — начало
    слова названия, а «Нолишки» — нет. Хвост после слова места должен быть
    падежным окончанием, иначе «Лумарь» сочлось бы с «Лум», а «Николая» —
    с «Никола».
    """
    if group_word == place_word:
        return True
    if not group_word.startswith(place_word):
        return False
    tail = group_word[len(place_word) :]
    return len(tail) >= 2 and tail in _CASE_TAILS


def _named_words(
    group_words: List[str],
    place_words: Sequence[str],
    covers: Any,
) -> int:
    """Сколько слов названия называют место (0 — место не названо)."""
    if not place_words:
        return 0
    used = 0
    for place_word in place_words:
        for group_word in group_words:
            if covers(group_word, place_word):
                used += 1
                break
        else:
            return 0
    return used


def _phrase_in_words(words: List[str], prefixes: List[str]) -> bool:
    """Есть ли в словах подряд идущие слова, начинающиеся с этих префиксов.

    Составной маркер («мари турек») требует **все** свои слова подряд:
    иначе «Русский Турек» сошёл бы за «Мари-Турекский» (P269).
    """
    count = len(prefixes)
    if not count or len(words) < count:
        return False
    for start in range(len(words) - count + 1):
        if all(words[start + i].startswith(prefixes[i]) for i in range(count)):
            return True
    return False


def mentions_district_marker(
    text: str,
    markers_by_region: Dict[int, List[str]],
) -> List[int]:
    """Какие районы названы в тексте **по маркеру района**.

    Маркер бывает двух видов: слово («услон») и составной («мари турек»).
    Слово сверяется по началу (5 букв), составной — по всем своим словам
    подряд.

    **Один счётчик маркеров на проект.** И путь «наш район по названию
    группы», и путь «район назван в описании» (``recommend_shared``) считают
    маркер по этой функции: иначе у них было бы по две меры строгости, и
    описание с «Чепецкий» называло бы `chepetsk`, чей маркер уникален не
    везде (P271).
    """
    words = [w for w in re.split(r"[^0-9a-zа-я]+", (text or "").lower().replace("ё", "е")) if w]
    stems = {w[:5] for w in words if len(w) >= 4}
    found: List[int] = []
    for region_id, markers in (markers_by_region or {}).items():
        for marker in markers:
            if " " in marker:
                matched = _phrase_in_words(words, marker.split(" "))
            else:
                matched = marker in stems
            if matched:
                found.append(int(region_id))
                break
    return sorted(found)


class LocalityIndex:
    """Наши населённые пункты и названия регионов → регион, которому они belong.

    Строится один раз на разбор: ``RegionConfig.localities`` (список НП) плюс
    название региона («АРБАЖ - ИНФО» → «арбаж»).

    **Два вида совпадений.** Короткие слова («Арск», «Тужа», «Уни») сравниваются
    **точно**: иначе «Университет» сошёлся бы с «Уни». Длинные — по началу
    слова: так «Елабужского района» находит «Елабуга», а «Ютазы» — «Ютаза».

    **Места — целиком, а не по ключу (P271).** Ключ в четыре буквы общий у
    «Нолинска» и «Нолишек» (``ur``), у «Турека» и «Русского Турека» (``ur``) —
    и по ключу группа чужой деревни объявлялась бы нашей. Поэтому у места
    хранятся **слова названия**: значимые (по ним судят, названо ли место) и
    все (слово-признак «Русский» отличает «Русский Турек» от «Мари-Турек»).
    """

    def __init__(self) -> None:
        #: короткие слова (точное совпадение) → {region_id: название}
        self._exact: Dict[str, Dict[int, str]] = defaultdict(dict)
        #: начало длинного слова → {region_id: название}
        self._stems: Dict[str, Dict[int, str]] = defaultdict(dict)
        #: регион → его НП (исходные названия)
        self.by_region: Dict[int, List[str]] = defaultdict(list)
        #: регион → его название (как в таблице регионов)
        self.names_by_region: Dict[int, str] = {}
        #: регион → его места (названия) со словами
        self._places: Dict[int, List[LocalityPlace]] = defaultdict(list)
        #: регион → тип региона («raion»/«oblast»/«strana»)
        self._kinds: Dict[int, str] = {}
        #: уникальные маркеры районов (считаются один раз)
        self._district_markers: Optional[Dict[int, List[str]]] = None

    def stem_owners(self) -> Dict[str, Set[int]]:
        """Кто занимает каждый ключ (первые четыре буквы слова).

        Ключ — единица сопоставления проекта: падеж его не ломает, а вот
        два района с одним ключом различаются уже только полным названием.
        """
        return {key: set(bucket) for key, bucket in self._stems.items()}

    def _add_word(self, region_id: int, word: str, label: str) -> None:
        if word in _NOISE_WORDS:
            return
        self._exact[word][int(region_id)] = label
        self._stems[word[:_KEY_LEN]][int(region_id)] = label

    def _add_place(
        self,
        region_id: int,
        label: str,
        words: Iterable[str],
        all_words: Iterable[str],
    ) -> None:
        """Запомнить место региона вместе со словами его названия."""
        self._places[int(region_id)].append(
            LocalityPlace(label=label, words=tuple(words), all_words=tuple(all_words))
        )

    def add_region(self, region_id: int, name: Optional[str], kind: str = "raion") -> None:
        """Добавить название региона (оно тоже работает как локалитет)."""
        self.names_by_region[int(region_id)] = str(name or "")
        self._kinds[int(region_id)] = str(kind or "raion")
        for word in norm_text(name).split():
            self._add_word(region_id, word, word)
        head = district_part(name)
        if head:
            self._add_place(
                region_id,
                head,
                district_words(name),
                norm_text(head).split(),
            )

    def add_locality(self, region_id: int, locality: Optional[str]) -> None:
        """Добавить населённый пункт региона."""
        cleaned = norm_text(locality)
        if not cleaned:
            return
        self.by_region[int(region_id)].append(cleaned)
        for word in cleaned.split():
            self._add_word(region_id, word, cleaned)
        words = [w for w in cleaned.split() if w not in _NOISE_WORDS]
        if words:
            self._add_place(region_id, cleaned, words, cleaned.split())

    def regions_mentioned(self, text: Optional[str]) -> Dict[int, List[str]]:
        """Какие регионы упомянуты в тексте (по названиям НП и регионов).

        Возвращает ``{region_id: [совпавшие названия]}`` — только регионы,
        которые действительно упомянуты.
        """
        found: Dict[int, List[str]] = defaultdict(list)
        for word in norm_text(text).split():
            if word in _NOISE_WORDS:
                continue
            if len(word) >= _MIN_STEM_LEN:
                bucket = self._stems.get(word[:_KEY_LEN], {})
            else:
                bucket = self._exact.get(word, {})
            for region_id, label in bucket.items():
                if label not in found[region_id]:
                    found[region_id].append(label)
        return dict(found)

    def district_markers(self) -> Dict[int, List[str]]:
        """Уникальные маркеры районов — из данных самого индекса.

        Маркер — начало названия района («ОПАРИНО - ИНФО» → «опари»), и он
        проверяется на уникальность по сети (P269). Собранные здесь маркеры
        — те же, что у ``region_locality.district_marker_index``: один
        счётчик маркеров на проект, иначе путь «наш район по названию группы»
        и путь «район назван в описании» считали бы маркер по-разному (P271).
        """
        if self._district_markers is None:
            regions = {
                int(rid): _RegionRow(
                    name=str(name or ""),
                    kind=str(self._kinds.get(int(rid), "raion")),
                )
                for rid, name in self.names_by_region.items()
            }
            self._district_markers = unique_district_markers(regions, self)
        return dict(self._district_markers)

    def locality_claim(self, text: str, own_region_id: int) -> Tuple[bool, str]:
        """Называет ли название группы наш район однозначно.

        **Правило.** Название объявляет район нашим, только если:

        1. называет одно из наших мест **целиком** — все значимые слова места
           названы (по ключу индекса, как и раньше);
        2. не называет при этом место **другого района** не хуже — все слова
           чужого места названы, и названо их не меньше, чем наше.

        **Почему не «общий ключ».** Ключ — четыре буквы, и он общий у половины
        сети: «Нолинск» делит ключ «ноли» с «Нолишками» (``ur``), «Речной» —
        с десятком мест. По ключу «Нолинск» стал бы «не знаю» в своём же
        районе. Место **целиком** — мера строже и честнее: «Турек» не называет
        ни «Мари-Турек», ни «Русский Турек» целиком, а «Мари-Турек» называет
        наше место целиком (P271).

        **Возвращает** ``(да, место)`` либо ``(нет, причина)``.
        """
        group_words = [w for w in norm_text(text).split() if w not in _NOISE_WORDS]
        own_label = ""
        own_count = 0
        for place in self._places.get(int(own_region_id), []):
            count = _named_words(group_words, place.words, _covers_key)
            if count > own_count:
                own_label, own_count = place.label, count
        if not own_count:
            return False, "название не называет наше место целиком"
        rivals: List[str] = []
        for region_id, places in self._places.items():
            if int(region_id) == int(own_region_id):
                continue
            if self._kinds.get(int(region_id)) != "raion":
                # Область и страна — не «чужой район»: они не спорят место
                # с районом (канон ``district_marker_index``).
                continue
            for place in places:
                if _named_words(group_words, place.all_words, _covers_name) >= own_count:
                    rivals.append(place.label)
                    break
        if rivals:
            return (
                False,
                "название называет наше место (%s) и место другого района (%s)"
                % (own_label, ", ".join(rivals[:3])),
            )
        return True, own_label


# ---------------------------------------------------------------------------
# Сбор данных и запись решений
# ---------------------------------------------------------------------------

#: Темы, у которых волна берёт «весь пул» — если у региона есть сообщества в
#: каждой из них, донор темы без слота никем не будет подобран (тёмный).
FALLBACK_THEMES = ("novost", "kultura", "sport", "admin", "union", "detsad")


async def _load_base(session: Any) -> Dict[str, Any]:
    """Регионы, конфиги, активные сообщества и журнал публикаций."""
    from sqlalchemy import select

    from database.models import Community, Region
    from database.models_extended import PublishedPost, RegionConfig

    regions = {int(r.id): r for r in (await session.execute(select(Region))).scalars().all()}
    configs = {
        str(c.region_code): c for c in (await session.execute(select(RegionConfig))).scalars().all()
    }
    rows = list(
        (await session.execute(select(Community).where(Community.is_active.is_(True))))
        .scalars()
        .all()
    )
    published = list((await session.execute(select(PublishedPost))).scalars().all())
    return {
        "regions": regions,
        "configs": configs,
        "rows": rows,
        "published": published,
    }


def build_locality_index(regions: Dict[int, Any], configs: Dict[str, Any]) -> LocalityIndex:
    """Собрать индекс наших НП: названия регионов + ``localities`` из конфига."""
    index = LocalityIndex()
    for region_id, region in regions.items():
        index.add_region(
            region_id,
            str(getattr(region, "name", "") or ""),
            str(getattr(region, "kind", "") or "raion"),
        )
        code = str(getattr(region, "code", "") or "")
        config = configs.get(code)
        for locality in getattr(config, "localities", None) or []:
            index.add_locality(region_id, str(locality))
    return index


def _own_main_groups(regions: Dict[int, Any]) -> Dict[int, int]:
    """Наши собственные главные группы: их регистрацию не выключаем никогда."""
    return {
        int(rid): abs(int(r.vk_group_id))
        for rid, r in regions.items()
        if getattr(r, "vk_group_id", None)
    }


def _publications_by_owner(published: Iterable[Any]) -> Dict[int, int]:
    """Сколько раз выходил каждый донор: ``lip`` = ``owner_id_post_id``."""
    counts: Dict[int, int] = defaultdict(int)
    for post in published:
        try:
            owner = abs(int(str(post.lip or "").split("_", 1)[0]))
        except (TypeError, ValueError):
            continue
        counts[owner] += 1
    return dict(counts)


def collect_shared_groups(
    rows: Sequence[Any],
    regions: Dict[int, Any],
    own_main: Dict[int, int],
    publications: Dict[int, int],
) -> List[Dict[str, Any]]:
    """Общие группы: одна VK-группа заведена в нескольких регионах."""
    by_vk: Dict[int, List[Any]] = defaultdict(list)
    for row in rows:
        by_vk[abs(int(row.vk_id or 0))].append(row)

    groups: List[Dict[str, Any]] = []
    for vk_id, group_rows in by_vk.items():
        if not vk_id:
            continue
        region_ids = {int(r.region_id) for r in group_rows}
        if len(region_ids) < 2:
            continue
        regs: List[Dict[str, Any]] = []
        for row in sorted(group_rows, key=lambda r: int(r.region_id)):
            region_id = int(row.region_id)
            region = regions.get(region_id)
            regs.append(
                {
                    "row_id": int(row.id),
                    "region_id": region_id,
                    "region_code": str(getattr(region, "code", "") or ""),
                    "region_name": str(getattr(region, "name", "") or "")[:60],
                    "category": str(getattr(row, "category", "") or ""),
                    "posts_count": int(getattr(row, "posts_count", 0) or 0),
                    "members": getattr(row, "members_count", None),
                    "created_at": str(getattr(row, "created_at", "") or "")[:10],
                    "last_post_at": str(getattr(row, "last_post_at", "") or "")[:16],
                    "is_own_main": own_main.get(region_id) == vk_id,
                }
            )
        groups.append(
            {
                "vk_id": vk_id,
                "name": str(getattr(group_rows[0], "name", "") or "")[:120],
                "publications": int(publications.get(vk_id, 0)),
                "regs": regs,
            }
        )
    groups.sort(key=lambda g: (-len(g["regs"]), g["vk_id"]))
    return groups


def collect_silent_donors(
    rows: Sequence[Any],
    regions: Dict[int, Any],
    own_main: Dict[int, int],
    publications: Dict[int, int],
) -> List[Dict[str, Any]]:
    """Доноры в темах без слота, которые никогда не публиковались.

    «Тёмный» донор — тот, кого не возьмёт ни одна волна: у региона есть
    сообщества в каждой теме с запасным путём («весь пул»), поэтому донор
    темы без слота остаётся невидимым.
    """
    by_region: Dict[int, List[Any]] = defaultdict(list)
    for row in rows:
        by_region[int(row.region_id)].append(row)

    donors: List[Dict[str, Any]] = []
    for region_id, region_rows in by_region.items():
        categories = Counter(str(getattr(r, "category", "") or "") for r in region_rows)
        for row in region_rows:
            category = str(getattr(row, "category", "") or "")
            if category not in NO_SLOT_THEMES:
                continue
            if not all(categories[theme] > 0 for theme in FALLBACK_THEMES):
                continue
            vk_id = abs(int(row.vk_id or 0))
            if own_main.get(region_id) == vk_id:
                continue
            if publications.get(vk_id, 0):
                continue
            region = regions.get(region_id)
            donors.append(
                {
                    "row_id": int(row.id),
                    "vk_id": vk_id,
                    "region_id": region_id,
                    "region_code": str(getattr(region, "code", "") or ""),
                    "region_name": str(getattr(region, "name", "") or "")[:60],
                    "name": str(getattr(row, "name", "") or "")[:120],
                    "category": category,
                    "suggested_category": str(getattr(row, "suggested_category", "") or ""),
                    "health": str(getattr(row, "health_status", "") or ""),
                    "members": getattr(row, "members_count", None),
                    "posts_count": int(getattr(row, "posts_count", 0) or 0),
                    "last_post_at": str(getattr(row, "last_post_at", "") or "")[:16],
                    "created_at": str(getattr(row, "created_at", "") or "")[:10],
                    "publications": 0,
                }
            )
    donors.sort(key=lambda d: (d["region_code"], d["name"]))
    return donors


async def collect_candidates(
    session: Any,
    *,
    group_cities: Optional[Dict[int, str]] = None,
    region_cities: Optional[Dict[int, str]] = None,
    group_descriptions: Optional[Dict[int, str]] = None,
) -> Dict[str, Any]:
    """Собрать оба разбора с рекомендациями.

    ``group_cities`` / ``region_cities`` / ``group_descriptions`` — данные VK
    (``groups.getById fields=city,description``). Без них часть правил не
    работает, но разбор не падает:city-правило просто не срабатывает.
    """
    base = await _load_base(session)
    regions = base["regions"]
    configs = base["configs"]
    rows = base["rows"]
    own_main = _own_main_groups(regions)
    publications = _publications_by_owner(base["published"])
    index = build_locality_index(regions, configs)

    group_cities = group_cities or {}
    region_cities = region_cities or {}
    group_descriptions = group_descriptions or {}

    shared: List[Dict[str, Any]] = []
    for group in collect_shared_groups(rows, regions, own_main, publications):
        description = group_descriptions.get(int(group["vk_id"]), "")
        rec = recommend_shared(
            group["regs"],
            group_name=group["name"],
            group_description=description,
            group_city=group_cities.get(int(group["vk_id"]), ""),
            region_cities=region_cities,
            index=index,
        )
        group["group_city"] = group_cities.get(int(group["vk_id"]), "")
        group["description"] = description[:200]
        group["recommendation"] = rec
        shared.append(group)

    donors: List[Dict[str, Any]] = []
    for donor in collect_silent_donors(rows, regions, own_main, publications):
        donor["description"] = group_descriptions.get(int(donor["vk_id"]), "")[:200]
        donor["recommendation"] = recommend_donor(donor, index=index)
        donors.append(donor)

    return {
        "shared": shared,
        "donors": donors,
        "slotted_themes": list(SLOTTED_THEMES),
        "no_slot_themes": list(NO_SLOT_THEMES),
    }


async def fetch_vk_info(vk_ids: Sequence[int], main_group_ids: Sequence[int]) -> Dict[str, Any]:
    """Города и описания групп из VK (``groups.getById fields=city,description``).

    Без VK разбор не падает: часть правил просто не срабатывает, и решение
    уходит человеку.
    """
    cities: Dict[int, str] = {}
    descriptions: Dict[int, str] = {}
    error = ""
    if not vk_ids and not main_group_ids:
        return {"cities": cities, "descriptions": descriptions, "error": "нет групп для опроса"}
    try:
        from database.connection import AsyncSessionLocal
        from modules.vk_monitor.vk_client import VKClient
        from modules.vk_token_router import pick_healthy_read_token

        async with AsyncSessionLocal() as session:
            candidate = await pick_healthy_read_token(session)
        token = getattr(candidate, "token", None) if candidate else None
        if not token:
            from config.runtime import VK_TOKENS

            token = next(iter(VK_TOKENS.values()), None)
        if not token:
            return {"cities": cities, "descriptions": descriptions, "error": "нет VK-токена"}

        client = VKClient(token=token)

        def _read(infos: List[Any]) -> None:
            for info in infos or []:
                city = (info or {}).get("city") or {}
                gid = abs(int((info or {}).get("id") or 0))
                if city.get("title"):
                    cities[gid] = str(city.get("title"))
                if (info or {}).get("description"):
                    descriptions[gid] = str((info or {}).get("description"))

        if main_group_ids:
            _read(
                await asyncio.to_thread(
                    client.get_groups_by_ids, list(main_group_ids), fields="city"
                )
            )
        if vk_ids:
            _read(
                await asyncio.to_thread(
                    client.get_groups_by_ids, list(vk_ids), fields="city,description"
                )
            )
    except Exception as exc:  # noqa: BLE001 — без VK разбор не падает
        error = "%s: %s" % (type(exc).__name__, exc)
    return {"cities": cities, "descriptions": descriptions, "error": error}


async def collect_with_vk(session: Any) -> Dict[str, Any]:
    """Полный разбор: общие группы + молчащие доноры + рекомендации.

    Один и тот же вход и для скрипта, и для страницы разбора.
    """
    from sqlalchemy import select

    from database.models import Community, Region

    regions = {int(r.id): r for r in (await session.execute(select(Region))).scalars().all()}
    rows = list(
        (await session.execute(select(Community).where(Community.is_active.is_(True))))
        .scalars()
        .all()
    )

    regions_by_vk: Dict[int, set] = {}
    for row in rows:
        regions_by_vk.setdefault(abs(int(row.vk_id or 0)), set()).add(int(row.region_id))
    shared_vk = sorted(vk for vk, rids in regions_by_vk.items() if vk and len(rids) > 1)
    main_ids = sorted({abs(int(r.vk_group_id)) for r in regions.values() if r.vk_group_id})

    vk = await fetch_vk_info(shared_vk, main_ids)
    region_cities = {
        rid: vk["cities"].get(abs(int(r.vk_group_id)), "")
        for rid, r in regions.items()
        if getattr(r, "vk_group_id", None)
    }
    report = await collect_candidates(
        session,
        group_cities=vk["cities"],
        region_cities=region_cities,
        group_descriptions=vk["descriptions"],
    )
    report["vk_error"] = vk["error"]
    return report


async def apply_decisions(session: Any, decisions: Dict[str, Any]) -> Dict[str, Any]:
    """Записать решения: что выключить, куда перевести.

    ``decisions``::

        {"shared": {"<vk_id>": {"action": "keep_region", "keep_region_id": 5}},
         "donors": {"<row_id>": {"action": "set_theme", "theme": "novost"}}}

    Действия: ``keep_region`` (оставить в одном регионе, остальные выключить),
    ``keep_all`` / ``skip`` (ничего не делать), ``disable_all`` (выключить
    везде); для доноров — ``set_theme`` (перевести в тему со слотом),
    ``disable`` (выключить), ``skip``.

    **Наши собственные главные группы не выключаются никогда** — даже при
    ``disable_all``.
    """
    from datetime import datetime

    from sqlalchemy import select

    from database.models import Community, Region

    now = datetime.utcnow()
    applied: Dict[str, Any] = {"shared": [], "donors": [], "skipped": []}

    regions = {int(r.id): r for r in (await session.execute(select(Region))).scalars().all()}
    own_main = _own_main_groups(regions)

    # --- общие группы ---
    shared_decisions = decisions.get("shared") or {}
    if shared_decisions:
        vk_ids = [abs(int(v)) for v in shared_decisions]
        rows = list(
            (
                await session.execute(
                    select(Community).where(
                        Community.is_active.is_(True),
                        Community.vk_id.in_(vk_ids + [-v for v in vk_ids]),
                    )
                )
            )
            .scalars()
            .all()
        )
        by_vk: Dict[int, List[Any]] = defaultdict(list)
        for row in rows:
            by_vk[abs(int(row.vk_id or 0))].append(row)

        for vk_key, decision in shared_decisions.items():
            vk_id = abs(int(vk_key))
            action = str((decision or {}).get("action") or "skip")
            group_rows = by_vk.get(vk_id, [])
            if action in ("skip", "keep_all") or not group_rows:
                applied["skipped"].append({"scope": "shared", "vk_id": vk_id, "action": action})
                continue
            if action == "keep_region":
                keep_region_id = int((decision or {}).get("keep_region_id") or 0)
                targets = [r for r in group_rows if int(r.region_id) != keep_region_id]
            elif action == "disable_all":
                targets = list(group_rows)
            else:
                applied["skipped"].append(
                    {
                        "scope": "shared",
                        "vk_id": vk_id,
                        "action": action,
                        "why": "неизвестное действие",
                    }
                )
                continue
            for row in targets:
                region_id = int(row.region_id)
                if own_main.get(region_id) == vk_id:
                    applied["skipped"].append(
                        {
                            "scope": "shared",
                            "vk_id": vk_id,
                            "row_id": int(row.id),
                            "why": "наша главная группа — не выключаем",
                        }
                    )
                    continue
                row.is_active = False
                row.disabled_at = now
                row.disabled_reason = REASON_SHARED
                applied["shared"].append(
                    {
                        "vk_id": vk_id,
                        "row_id": int(row.id),
                        "region_id": region_id,
                        "action": action,
                    }
                )

    # --- молчащие доноры ---
    donor_decisions = decisions.get("donors") or {}
    if donor_decisions:
        row_ids = [int(v) for v in donor_decisions]
        rows = list(
            (
                await session.execute(
                    select(Community).where(
                        Community.id.in_(row_ids), Community.is_active.is_(True)
                    )
                )
            )
            .scalars()
            .all()
        )
        by_id = {int(r.id): r for r in rows}
        for row_key, decision in donor_decisions.items():
            row_id = int(row_key)
            action = str((decision or {}).get("action") or "skip")
            row = by_id.get(row_id)
            if row is None or action == "skip":
                applied["skipped"].append({"scope": "donors", "row_id": row_id, "action": action})
                continue
            if action == "set_theme":
                theme = str((decision or {}).get("theme") or "").strip()
                if theme not in SLOTTED_THEMES:
                    applied["skipped"].append(
                        {
                            "scope": "donors",
                            "row_id": row_id,
                            "action": action,
                            "why": "тема %s без слота — переводить некуда" % theme,
                        }
                    )
                    continue
                old_theme = str(getattr(row, "category", "") or "")
                row.category = theme
                # AI-подсказка не теряется: тема без слота остаётся видимой,
                # её можно вернуть, когда у темы появится слот.
                row.suggested_category = old_theme or getattr(row, "suggested_category", None)
                row.health_status = "changed_category"
                row.updated_at = now
                applied["donors"].append(
                    {
                        "row_id": row_id,
                        "action": action,
                        "theme": theme,
                        "was": old_theme,
                    }
                )
            elif action == "disable":
                row.is_active = False
                row.disabled_at = now
                row.disabled_reason = (
                    REASON_DORMANT
                    if str(getattr(row, "health_status", "") or "") == "dormant"
                    else REASON_NOT_LOCAL
                )
                applied["donors"].append(
                    {
                        "row_id": row_id,
                        "action": action,
                        "name": str(getattr(row, "name", "") or "")[:80],
                    }
                )
            else:
                applied["skipped"].append(
                    {
                        "scope": "donors",
                        "row_id": row_id,
                        "action": action,
                        "why": "неизвестное действие",
                    }
                )

    await session.commit()
    return applied


def _index_markers(index: Optional[LocalityIndex]) -> Dict[int, List[str]]:
    """Уникальные маркеры районов из индекса локалитетов (пусто — индекса нет)."""
    if index is None:
        return {}
    try:
        return index.district_markers()
    except Exception:  # noqa: BLE001 — разбор не должен ронять разбор
        return {}


def recommend_shared(
    regs: Sequence[Dict[str, Any]],
    *,
    group_name: str = "",
    group_description: str = "",
    group_city: str = "",
    region_cities: Optional[Dict[int, str]] = None,
    index: Optional[LocalityIndex] = None,
    markers_by_region: Optional[Dict[int, List[str]]] = None,
) -> Dict[str, Any]:
    """Что делать с общей группой: где оставить, что выключить, что спросить.

    Правила (по убыванию уверенности):

    1. **Город совпал ровно с одним регионом** → оставляем там, остальное
       выключаем (это уже сделано правилом из P236).
    2. **Название группы само называет несколько наших мест** («Объявления
       Свеча, Лебяжье, Даровской») → группа честно многорайонная:
       **оставляем везде**, ничего не выключаем.
    3. **В описании назван ровно один наш район** → оставляем там. Описание
       группы — это её официальный адрес («... Верхнеуслонского муниципального
       района»), и оно сильнее названия: название может называть деревню,
       одинаково названную в двух наших районах. Район опознаётся по
       **уникальному** маркеру — тому же, что и в пути «наш район по названию
       группы» (P271).
    4. **В названии группы — НП ровно одного из наших регионов** → оставляем
       там. Так отсеиваются группы из деревень (город региона — районный
       центр, а группа живёт в селе).
    5. **В названии одно место, но наши НП с таким названием — в нескольких
       районах** («с. Куралово» есть и в Спасском, и в Верхнеуслонском) →
       оставляем везде: какой из них — вопрос человека.
    6. **В описании — наш НП** (район не назван) → оставляем там.
    7. **Ничего не нашли** → по истории: регион, где у группы больше постов
       (с заметным отрывом) → оставляем там; иначе — **решение за человеком**.
    """
    region_cities = region_cities or {}
    if not regs:
        return {
            "action": "skip",
            "reason": "нет регистраций",
            "keep_region_ids": [],
            "drop_row_ids": [],
            "confidence": "low",
        }

    ids = [int(r["region_id"]) for r in regs]

    # 1. город
    gcity = norm_text(group_city)
    by_city = [
        r for r in regs if gcity and gcity == norm_text(region_cities.get(int(r["region_id"]), ""))
    ]
    if len(by_city) == 1:
        keep_id = int(by_city[0]["region_id"])
        return {
            "action": "keep_region",
            "keep_region_ids": [keep_id],
            "drop_row_ids": [int(r["row_id"]) for r in regs if int(r["region_id"]) != keep_id],
            "reason": "город группы совпал с городом региона %s"
            % by_city[0].get("region_code", ""),
            "confidence": "high",
        }

    # 2. название само называет несколько наших мест → группа многорайонная
    mentions = index.regions_mentioned(group_name) if index else {}
    mentioned_here = {rid: labels for rid, labels in mentions.items() if rid in ids}
    distinct_labels = {label for labels in mentioned_here.values() for label in labels}
    if len(distinct_labels) >= 2:
        return {
            "action": "keep_all",
            "keep_region_ids": ids,
            "drop_row_ids": [],
            "reason": "группа охватывает несколько наших районов (%s) — в каждом она своя"
            % ", ".join(
                str(r.get("region_code", "")) for r in regs if int(r["region_id"]) in mentioned_here
            ),
            "confidence": "medium",
        }

    # 3. район назван в описании: официальный адрес сильнее названия группы
    #
    # Маркер берётся из **уникального набора** (тот же, что у пути «наш район по
    # названию группы»): иначе у этого пути была бы своя, более мягкая мера
    # строгости, и описание с «Чепецкий» называло бы `chepetsk`, чей маркер
    # уникален не везде (P271).
    #
    # Остаток: маркер ищется здесь **по вхождению** («услон» в
    # «Верхнеуслонского»), а в пути «наш район» — по началу слова. Свести к
    # одному способу нельзя без смены смысла маркера: по вхождению «Камское
    # море» назвало бы kamsko_ustinsky (P269).
    if group_description:
        desc_norm = norm_text(group_description)
        markers = markers_by_region if markers_by_region is not None else _index_markers(index)
        named = [
            int(r["region_id"])
            for r in regs
            if any(marker in desc_norm for marker in markers.get(int(r["region_id"]), []))
        ]
        if len(named) == 1:
            keep_id = named[0]
            code = next(
                (str(r.get("region_code", "")) for r in regs if int(r["region_id"]) == keep_id), ""
            )
            return {
                "action": "keep_region",
                "keep_region_ids": [keep_id],
                "drop_row_ids": [int(r["row_id"]) for r in regs if int(r["region_id"]) != keep_id],
                "reason": "в описании группы назван наш район: %s" % code,
                "confidence": "high",
            }

    # 4. в названии — НП ровно одного из наших регионов
    if len(mentioned_here) == 1:
        keep_id = next(iter(mentioned_here))
        return {
            "action": "keep_region",
            "keep_region_ids": [keep_id],
            "drop_row_ids": [int(r["row_id"]) for r in regs if int(r["region_id"]) != keep_id],
            "reason": "в названии группы — наш НП: %s" % ", ".join(mentions.get(keep_id, [])[:2]),
            "confidence": "high",
        }

    # 5. одно название, а наши НП с таким названием — в нескольких районах
    if len(mentioned_here) > 1:
        return {
            "action": "keep_all",
            "keep_region_ids": ids,
            "drop_row_ids": [],
            "reason": "в названии — одно место (%s), а такие места у нас в нескольких районах"
            % ", ".join(sorted(distinct_labels)),
            "confidence": "low",
        }

    # 5. локалитет из описания (район не назван, но место упомянуто)
    if group_description and index:
        desc_mentions = index.regions_mentioned(group_description)
        desc_here = [rid for rid in desc_mentions if rid in ids]
        if len(desc_here) == 1:
            keep_id = desc_here[0]
            return {
                "action": "keep_region",
                "keep_region_ids": [keep_id],
                "drop_row_ids": [int(r["row_id"]) for r in regs if int(r["region_id"]) != keep_id],
                "reason": "в описании группы — наш НП: %s"
                % ", ".join(desc_mentions.get(keep_id, [])[:2]),
                "confidence": "medium",
            }

    # 6. история
    ranked = sorted(
        regs,
        key=lambda r: (
            -int(r.get("posts_count") or 0),
            -int(r.get("publications") or 0),
            str(r.get("created_at") or ""),
        ),
    )
    top = ranked[0]
    second = ranked[1] if len(ranked) > 1 else None
    if second is not None:
        gap = int(top.get("posts_count") or 0) - int(second.get("posts_count") or 0)
        if gap >= 2 or (
            gap == 0 and int(top.get("publications") or 0) > int(second.get("publications") or 0)
        ):
            keep_id = int(top["region_id"])
            return {
                "action": "keep_region",
                "keep_region_ids": [keep_id],
                "drop_row_ids": [int(r["row_id"]) for r in regs if int(r["region_id"]) != keep_id],
                "reason": "история: в регионе %s у группы %d постов против %d"
                % (
                    top.get("region_code", ""),
                    int(top.get("posts_count") or 0),
                    int(second.get("posts_count") or 0),
                ),
                "confidence": "medium",
            }

    return {
        "action": "decide",
        "keep_region_ids": [],
        "drop_row_ids": [],
        "reason": "ни город, ни наши НП в названии не указали — нужно решение человека",
        "confidence": "low",
    }


def recommend_donor(
    donor: Dict[str, Any],
    *,
    index: Optional[LocalityIndex] = None,
) -> Dict[str, Any]:
    """Что делать с донором, который молчит (тема без слота).

    Правила:

    1. **Донор помечен ``dormant``** (замер релевантности не прошёл) → выключить:
       он и раньше молчал, а слот в ленте занимает.
    2. **В названии — наш НП** → донор местный: перевести в тему со слотом
       (``novost``), AI-подсказку оставить в ``suggested_category`` — решение
       не теряется, а откладывается на место, где тема есть.
    3. **Ничего не нашли** → решение за человеком: группа может быть и нашей
       (название не содержит НП), и чужой (областной канал).
    """
    if str(donor.get("health") or "") == "dormant":
        return {
            "action": "disable",
            "theme": None,
            "reason": "донор помечен dormant — молчал и до правки",
            "confidence": "high",
        }

    region_id = int(donor.get("region_id") or 0)
    label = "%s %s" % (
        str(donor.get("name") or ""),
        str(donor.get("description") or ""),
    )
    mentions = index.regions_mentioned(label) if index else {}
    if region_id and region_id in mentions:
        return {
            "action": "set_theme",
            "theme": DEFAULT_SILENT_THEME,
            "reason": "в названии — наш НП (%s) → переносим в тему со слотом"
            % ", ".join(mentions.get(region_id, [])[:2]),
            "confidence": "medium",
        }

    return {
        "action": "decide",
        "theme": None,
        "reason": "в названии нет наших НП — то ли не наша группа, то ли без места",
        "confidence": "low",
    }
