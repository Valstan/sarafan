"""«Свой район или не его» — проверка донора по городу сообщества (P229).

**Что чинит.** Жалоба владельца 28.11: в ленте Опаринского района и в «Малмыж-Инфо»
выходят новости из других районов, и материал выглядит как местный. Разбор показал,
что виновник — **сообщество, заведённое в пуле не того района**: группа
«Стрельский сельский Дом Культуры» (VK 205258796) стоит в пуле ``oparino``, а её
город по VK — «Стрелка», **Вадский район, Нижегородская область** (настоящая
Стрельская — это ``city_id=1132567``, Опаринский район). Название группы совпало с
населённым пунктом нашего района, и проверка по названию её пропустила.

**Почему город, а не название.** Название — не география: «Стрельский» ≠
«Стрельская», а «Речной» есть и в Опаринском, и в Кумёнском районе. Город
сообщества (``groups.getById fields=city``) — это и есть адрес группы; через
``database.getCities`` он превращается в пару «район + область», которую можно
сравнить с нашими районами. Сравнение по названию остаётся **запасным** путём:
когда город неизвестен (деревня без VK-города, личная страница) — и тогда
«не знаю» это «не знаю», а не «свой» (правило из
``scripts/dedupe_shared_communities.py``).

**Главная оговорка про точность.** ``database.getCities`` отдаёт список **населённых
пунктов с названиями**, одинаковыми в разных районах («Калинино» есть и в
Малмыжском районе, и в Кунгурском). Поэтому место определяется **по точному
``city_id``**, а не по названию: ``groups.getById`` отдаёт ``city.id``, и только
тот элемент списка, у которого id совпал, считается ответом. Сверка по названию
дала бы неверный район («Калинино» → Кунгурский район вместо Малмыжского) — такая
ошибка выключила бы чужой, но правильный донор.

**У нового региона нет главной группы (P270).** «Наш район» берётся из города
главной группы, а у нового региона главной группы ещё нет — значит, нет и
«нашего района». Сверять город группы тогда было не с чем, и вердикт решался
**по названию группы**: «Зеленогорск» (Красноярский край) проходил в пул
Марий Эла, потому что в списке локалитетов Моркинского есть посёлок
Зеленогорск. Теперь область региона известна и без VK — по **иерархии регионов**
(``regions.parent_region_id`` → область), — и город группы сверяется с ней:
город указывает на чужую область ⇒ «свой» по имени объявлять нельзя.
Сверка по списку локалитетов для этого не годится: у малых деревень список
неполон, и правило «город не в списке ⇒ чужой» выкидывало бы настоящих
доноров (взвешено замером — см. P270).

**Сверка по области — общая, а не только для региона без главной группы
(P272).** «Наш район» может быть известен, а **район группы** — нет:
город-областной центр (Казань, Челябинск, Москва, Советск Калининградской
области) в VK к району не привязан, ``area`` приходит пустым, и
``VKPlace.known`` (``resolved and raion``) ложно — хотя **область известна**.
Раньше одно это свойство закрывало и сверку по области, и блок пропускался
целиком: вердикт решал **название** группы, и «ПОЗИТИВНЫЕ ПОЛЯНЫ Вятские Поляны
Кукмор» в пуле ``kukmor`` объявлялся нашим, хотя город указывает на другую
область. Теперь «место известно» (``VKPlace.place_known``) и «район известно»
(``VKPlace.known``) — разные вещи, и сверка по области работает для всех
регионов: город без района, но с чужой областью ⇒ «не его».

**Что делает модуль.** Только считает и советует: возвращает вердикт
(``own`` / ``foreign`` / ``unknown``) с названием настоящего района. Запись в БД —
дело человека (или ``scripts/donor_triage.py --apply``).

**Чего не делает.** Не пишет в БД, не ходит в сеть сам (VK-вызовы приходят
готовым клиентом) и не решает за человека спорные случаи: «не знаю» остаётся
«не знаю» и уходит владельцу отдельным списком.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from utils.post_utils import FOREIGN_SOURCE_NOTE

logger = logging.getLogger(__name__)

#: Вердикты разбора.
VERDICT_OWN = "own"
VERDICT_FOREIGN = "foreign"
VERDICT_UNKNOWN = "unknown"

#: Сколько живёт resolved-место в памяти процесса. Город и район меняются редко,
#: а ``database.getCities`` стоит вызова — суточный кэш хватает запасом.
PLACE_CACHE_TTL_SECONDS = 24 * 3600

#: Сколько брать населённых пунктов за один поиск. Список «важных городов страны»
#: длинный; нужны все одноимёнцы, иначе настоящий район может не попасть в выдачу.
CITY_SEARCH_COUNT = 200


@dataclass(frozen=True)
class VKPlace:
    """Где находится сообщество — по данным VK.

    ``raion`` — район (``database.getCities`` → ``area``), ``oblast`` — область
    (``region``). Пустые строки означают «не определено», а не «наш район».
    """

    city_id: int = 0
    title: str = ""
    raion: str = ""
    oblast: str = ""
    resolved: bool = False

    @property
    def known(self) -> bool:
        """Район известен: место определено и указывает на конкретный район.

        **Не то же, что «место известно».** У города-областного центра (Казань,
        Челябинск, Москва, Советск Калининградской области) в VK к району не
        привязан: ``area`` приходит пустым, ``known`` ложно — хотя **область
        известна**. Раньше одно это свойство закрывало и сверку по области, и
        дыра проходила мимо (P272); теперь «место известно» и «район известно»
        — разные вещи (свойство ``place_known``).
        """
        return bool(self.resolved and self.raion)

    @property
    def place_known(self) -> bool:
        """Место известно: город определён (район при этом может быть неизвестен)."""
        return bool(self.resolved)

    def label(self) -> str:
        """Человекочитаемая подпись места: «Вадский район, Нижегородская область»."""
        parts = [p for p in (self.raion, self.oblast) if p]
        return ", ".join(parts)


@dataclass(frozen=True)
class GroupVerdict:
    """Вердикт по одному дону: свой район / не его / не знаю."""

    verdict: str
    district: str = ""
    reason: str = ""
    place: VKPlace = field(default_factory=VKPlace)
    evidence: str = ""

    @property
    def is_own(self) -> bool:
        return self.verdict == VERDICT_OWN

    @property
    def is_foreign(self) -> bool:
        return self.verdict == VERDICT_FOREIGN

    @property
    def is_unknown(self) -> bool:
        return self.verdict == VERDICT_UNKNOWN


def norm_place(value: Optional[str]) -> str:
    """Привести название места к сравнимому виду.

    «Опаринский район», «Опаринского района» и «Опарино» — разные строки, но
    одно место. Сравнение идёт по **основе** слова (первые четыре буквы), как в
    ``modules/donor_triage.py``: падеж не должен ломать совпадение.
    """
    import re

    text = (value or "").strip().lower().replace("ё", "е")
    text = re.sub(r"[^0-9a-zа-я]+", " ", text)
    return " ".join(text.split())


def place_key(value: Optional[str]) -> str:
    """Ключ места для сравнения: основы значимых слов.

    «Опаринский район» → «опари», «Малмыжский район» → «малмы»,
    «Опарино» → «опари». Район и область сравниваются отдельно: место — это
    пара (район, область), а не одна строка.
    """
    words = [
        w for w in norm_place(value).split() if w not in ("район", "города", "округ", "область")
    ]
    if not words:
        return ""
    return "".join(sorted(w[:4] for w in words))


def district_keys(value: Optional[str]) -> Tuple[str, str]:
    """Ключи (район, область) из строки места.

    Вход может быть одной строкой «Вадский район, Нижегородская область» или
    отдельными полями — результат один.
    """
    text = norm_place(value)
    if not text:
        return ("", "")
    parts = [p for p in text.replace(" ", ",").split(",") if p]
    if len(parts) == 1:
        return (place_key(parts[0]), "")
    return (place_key(parts[0]), place_key(parts[1]))


#: Слова, которые называют ТИП субъекта, а не сам субъект. «Республика Марий Эл»
#: и «МАРИЙ ЭЛ» — одна область, и сверять их надо как одну.
_OBLAST_TYPE_WORDS = (
    "область",
    "области",
    "областью",
    "областях",
    "областей",
    "республика",
    "республике",
    "республики",
    "республику",
    "республик",
    "респ",
    "край",
    "края",
    "краю",
    "крае",
    "округ",
    "округа",
    "округе",
    "округов",
    "автономный",
    "автономная",
    "автономное",
    "автономного",
    "автономной",
    "ао",
    "аок",
)

#: Минимальное совпадение в названии области (в буквах). Четыре — по тем же
#: основам, что и у места: падеж и порядок слов не должны ломать сверку.
_OBLAST_MIN_MATCH = 4


def oblast_key(value: Optional[str]) -> str:
    """Нормализованное название области: «Республика Марий Эл» → «марий эл».

    Слова-типы (область, республика, край, автономный округ) убираются: они
    называют **тип** субъекта, а не сам субъект.
    """
    words = [w for w in norm_place(value).split() if w not in _OBLAST_TYPE_WORDS]
    return " ".join(words)


def oblast_same(left: Optional[str], right: Optional[str]) -> bool:
    """Одна ли это область, по двум названиям.

    **Почему не точное равенство.** Один и тот же субъект в разных источниках
    называется по-разному: VK отдаёт «Республика Татарстан», в базе регион
    называется «ТАТАРСТАН», а «Удмуртская Республика» — это всё та же
    «УДМУРТИЯ». Поэтому сверка идёт по **общему началу** нормализованного
    названия (не короче четырёх букв): «удмуртская» и «удмуртия» — одно.

    Ложное «это разные области» здесь опаснее пропущенного «чужая»: облыгать
    субъект — значит выкинуть настоящего донора. Общая длина в четыре буквы
    для наших областей (Кировская, Татарстан, Марий Эл) чужих не задевает.
    """
    a = oblast_key(left)
    b = oblast_key(right)
    if not a or not b:
        return False
    common = 0
    for x, y in zip(a, b):
        if x != y:
            break
        common += 1
    return common >= _OBLAST_MIN_MATCH


# ---------------------------------------------------------------------------
# Резолв места по VK
# ---------------------------------------------------------------------------

_PLACE_CACHE: Dict[int, Tuple[float, VKPlace]] = {}
_PLACE_LOCK = threading.Lock()


def reset_cache() -> None:
    """Сбросить кэш мест (тесты и ручная диагностика)."""
    with _PLACE_LOCK:
        _PLACE_CACHE.clear()


def _cache_get(city_id: int, now: float) -> Optional[VKPlace]:
    with _PLACE_LOCK:
        item = _PLACE_CACHE.get(int(city_id))
    if not item:
        return None
    saved_at, place = item
    if now - saved_at > PLACE_CACHE_TTL_SECONDS:
        return None
    return place


def _cache_put(city_id: int, place: VKPlace, now: float) -> None:
    with _PLACE_LOCK:
        _PLACE_CACHE[int(city_id)] = (now, place)


def _payload(response: Any) -> Any:
    """Достать полезную часть ответа VK.

    ``VKClient.api_call`` отдаёт **разобранный** ответ: для ``groups.getById`` и
    ``database.getCities`` это список, а не словарь с ключом ``response``. Но
    вызывающий может передать и голый ``requests``-ответ — тогда полезная часть
    лежит в ``response``. Обе формы принимаются, чтобы модуль не зависел от
    одного клиента.
    """
    if isinstance(response, dict):
        inner = response.get("response")
        if inner is not None:
            return inner
        return response
    return response


def _payload_rows(response: Any) -> List[Dict[str, Any]]:
    """Список словарей из ответа VK (пустой список вместо ошибки разбора)."""
    payload = _payload(response)
    if isinstance(payload, dict):
        payload = payload.get("items") or []
    if not isinstance(payload, list):
        return []
    return [row for row in payload if isinstance(row, dict)]


def resolve_place(
    api_call: Callable[[str, Dict[str, Any]], Dict[str, Any]],
    city_id: int,
    city_title: str = "",
    *,
    now: Optional[float] = None,
) -> VKPlace:
    """Определить район и область по ``city_id`` сообщества.

    **Почему по id, а не по названию.** ``database.getCities`` отдаёт список
    одноимённых населённых пунктов («Калинино» — и Малмыжский, и Кунгурский
    район). Настоящий ответ — только элемент с тем же ``id``, что и у города
    сообщества.

    Отказ VK или отсутствие города — не ошибка: возвращается «неизвестное место»,
    и решение уходит человеку (fail-open в сторону «не знаю»).
    """
    now = time.time() if now is None else now
    city_id = int(city_id or 0)
    title = " ".join((city_title or "").split())
    if not city_id:
        return VKPlace(city_id=0, title=title)

    cached = _cache_get(city_id, now)
    if cached is not None:
        return cached

    place = VKPlace(city_id=city_id, title=title)
    if not title:
        _cache_put(city_id, place, now)
        return place

    try:
        response = api_call(
            "database.getCities",
            {"country_id": "1", "q": title, "count": CITY_SEARCH_COUNT},
        )
    except Exception as exc:  # noqa: BLE001 — без VK решение не принимаем
        logger.warning("database.getCities не удался для %r: %s", title, exc)
        _cache_put(city_id, place, now)
        return place

    rows = _payload_rows(response)
    for row in rows:
        try:
            row_id = int(row.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if row_id != city_id:
            continue
        place = VKPlace(
            city_id=city_id,
            title=str(row.get("title") or title),
            raion=str(row.get("area") or ""),
            oblast=str(row.get("region") or ""),
            resolved=True,
        )
        break
    _cache_put(city_id, place, now)
    return place


def group_place(
    api_call: Callable[[str, Dict[str, Any]], Dict[str, Any]],
    group_info: Dict[str, Any],
    *,
    now: Optional[float] = None,
) -> VKPlace:
    """Место сообщества по данным ``groups.getById`` (``fields=city``)."""
    city = (group_info or {}).get("city") or {}
    try:
        city_id = int(city.get("id") or 0)
    except (TypeError, ValueError):
        city_id = 0
    return resolve_place(
        api_call,
        city_id,
        str(city.get("title") or ""),
        now=now,
    )


# ---------------------------------------------------------------------------
# Вердикт
# ---------------------------------------------------------------------------


@dataclass
class RegionDistrict:
    """Наш район: как он называется в VK и какие у него населённые пункты.

    **Две области, а не одна.** ``oblast`` — область, которую назвал VK (город
    главной группы); ``oblast_declared`` — область региона по **иерархии
    регионов** (``regions.parent_region_id`` → область). Вторая нужна там, где
    первой ещё нет: у нового региона главной группы ещё не создано, значит нет
    и города, а без области сверять город не с чем (P270).
    """

    code: str
    name: str
    raion: str = ""
    oblast: str = ""
    oblast_declared: str = ""
    localities: List[str] = field(default_factory=list)

    @property
    def raion_key(self) -> str:
        return place_key(self.raion)

    @property
    def oblast_names(self) -> List[str]:
        """Наши области — обе: по VK и по иерархии.

        Пустой список означает «область неизвестна»: сверять город с областью
        не с чем, и правило молчит (а не решает по названию группы).
        """
        return [value for value in (self.oblast, self.oblast_declared) if value]


def region_district(
    code: str,
    name: str,
    *,
    raion: str = "",
    oblast: str = "",
    oblast_declared: str = "",
    localities: Optional[Iterable[str]] = None,
) -> RegionDistrict:
    """Собрать описание нашего района для сравнения."""
    return RegionDistrict(
        code=code,
        name=name,
        raion=raion,
        oblast=oblast,
        oblast_declared=oblast_declared,
        localities=[str(x) for x in (localities or [])],
    )


def _mentions_region(text: str, index: Any) -> List[int]:
    """Какие регионы упомянуты в тексте (по локалитетам и названиям регионов).

    Переиспользует ``modules.donor_triage.LocalityIndex`` — одна копия правила
    сопоставления на проект, а не две.
    """
    if index is None:
        return []
    try:
        mentioned = index.regions_mentioned(text)
    except Exception:  # noqa: BLE001 — разбор не должен ронять разбор
        logger.debug("regions_mentioned не удался", exc_info=True)
        return []
    return sorted(int(rid) for rid in mentioned)


def _locality_claim(text: str, index: Any, own_region_id: int) -> Tuple[bool, str]:
    """Называет ли текст наш район однозначно (место целиком, без помех).

    Правило живёт в ``LocalityIndex`` (``locality_claim``) — одна копия на
    проект. Здесь только защита от «индекса нет» и от сбоя разбора: сбой
    разбора не должен объявлять группу нашей.
    """
    if index is None:
        return False, "индекс локалитетов недоступен"
    try:
        claimed, why = index.locality_claim(text, int(own_region_id))
    except Exception:  # noqa: BLE001 — разбор не должен ронять разбор
        logger.debug("locality_claim не удался", exc_info=True)
        return False, "разбор названия не удался"
    return bool(claimed), str(why)


def district_marker_index(
    regions: Dict[int, Any],
    locality_index: Any = None,
) -> Dict[int, List[str]]:
    """Маркеры района по его названию: region_id → список маркеров.

    Маркер — начало названия района: «ОПАРИНО - ИНФО» → «опари»,
    «МАЛМЫЖ - ИНФО» → «малмы», «УРЖУМ - ИНФО» → «уржум». Правило — то же, что в
    ``modules.donor_triage.district_markers``: общий префикс переживает падеж
    («Опаринского района» → «опари»).

    **Название с дефисом.** «КИРОВО-ЧЕПЕЦК - ИНФО» разбирается по последнему
    « - » → районная часть «КИРОВО-ЧЕПЕЦК», а маркеры проверяются на
    **уникальность по сети**: «Кирово» носит ещё и tuzha с kirov_obl,
    «Чепецк» — «Чепецкий» в falenki, и маркер, который носят двое, ничего не
    различает. Если ни одно слово не уникально, берётся составной маркер
    («киров чепец») — он называет район целиком (P269).

    **Зачем маркеры, а не все локалитеты.** Названия деревень совпадают в разных
    районах («Константиновка» есть и в Малмыжском, и в Альметьевском, и в
    Мамадышском). Совпадение по названию деревни **не доказывает**, что группа
    чужая: это может быть одноимённая деревня. Маркер района такого риска не
    несёт — «Арский» в названии группы означает Арский район.

    **Только районы (``kind='raion'``).** Область и страна — не «чужой район»:
    группа «…Кировская область» — материал на всю область, и объявлять её
    чужой другому району области нельзя.
    """
    from modules.donor_triage import unique_district_markers

    markers = unique_district_markers(regions, locality_index)
    out: Dict[int, List[str]] = {}
    for region_id, region in regions.items():
        kind = str(getattr(region, "kind", "") or "raion")
        if kind != "raion":
            continue
        out[int(region_id)] = list(markers.get(int(region_id), []))
    return out


def area_marker_index(regions: Dict[int, Any]) -> Dict[int, List[str]]:
    """Маркеры областей и стран: region_id → список маркеров.

    Нужны, чтобы отличить «материал на весь регион/область» от «чужого района»:
    название «…Кировская область» содержит маркер «Киров», и без этой проверки
    областная группа выглядела бы «группой чужого района».
    """
    from modules.donor_triage import district_markers

    out: Dict[int, List[str]] = {}
    for region_id, region in regions.items():
        kind = str(getattr(region, "kind", "") or "raion")
        if kind not in ("oblast", "strana"):
            continue
        out[int(region_id)] = list(district_markers(str(getattr(region, "name", "") or "")))
    return out


def mentions_district_marker(
    text: str,
    markers_by_region: Dict[int, List[str]],
) -> List[int]:
    """Какие районы названы в тексте **по маркеру района**.

    Маркер бывает двух видов: слово («услон») и составной («мари турек»).
    Слово сверяется по началу (5 букв), составной — по всем своим словам
    подряд.

    Счётчик маркеров живёт в ``modules.donor_triage`` — один на проект: тем
    же считает и путь «район назван в описании» (``recommend_shared``), иначе
    у двух путей были бы разные меры строгости (P271).
    """
    from modules.donor_triage import mentions_district_marker as _impl

    return _impl(text, markers_by_region)


def mark_foreign_source(name: str, note: str) -> str:
    """Дописать пометку «не из нашего района» к имени источника.

    Имя источника — это то, что попадёт в подпись «Рассказали в <название>».
    Пометка идёт **в ту же строку**: разборщик фактчека берёт название до
    конца строки, и отдельная строка-пометка стала бы пересказом следующего
    пункта сборника.

    Пустое имя — пустая строка: подписи «Рассказали в» без названия читать
    хуже, чем отсутствие подписи.
    """
    label = " ".join((name or "").split())
    tail = " ".join((note or "").split())
    if not label or not tail:
        return label
    return "%s — %s" % (label, tail)


def classify_group(
    place: VKPlace,
    *,
    own: RegionDistrict,
    own_region_id: int,
    region_ids_by_code: Optional[Dict[str, int]] = None,
    locality_index: Any = None,
    group_name: str = "",
    group_description: str = "",
    district_markers: Optional[Dict[int, List[str]]] = None,
    area_markers: Optional[Dict[int, List[str]]] = None,
) -> GroupVerdict:
    """Вердикт по одному донору: свой район / не его / не знаю.

    Порядок правил (по убыванию уверенности):

    1. **Город известен и район совпал с нашим** → ``own``.
    2. **Город известен, а район другой** → ``foreign``: называем настоящий
       район. Область сверяется отдельно: «Малмыжский район» в Кировской
       области и «Малмыжский район» в Татарстане — разные места.
    3. **Город известен, но район группы неизвестен (город-областной центр),
       и область города чужая нашей** → ``foreign``: по имени «свой»
       объявлять нельзя (P272). Сверка по области — общая: и для региона без
       главной группы (P270), и для региона с главной группой.
    4. **Город неизвестен** → сверка по **названию** группы: назван ровно
       один наш район → ``own``; назван ровно один чужой → ``foreign``; названо
       несколько или ни одного → ``unknown`` («не знаю» ≠ «свой»).

    **Почему по названию, а не по описанию.** Описание VK-сообщества часто
    перечисляет состав района целиком («…в состав администрации входят: …»), и
    там встречаются чужие районы. Такое описание объявляло бы группу «чужой» по
    одному упоминанию — то есть выключали бы правильных доноров. Поэтому
    описание умеет только **односторонне повышать** вердикт: если в описании
    назван ровно один район и это наш — вердикт ``own``. Обратного хода
    («описание назвало чужой район → выключить») нет: цена ошибки здесь выше
    цены недосмотра.
    """
    region_ids_by_code = region_ids_by_code or {}

    # Группа, название которой называет маркеры **нескольких** районов (в том
    # числе нашего), — честно многорайонная («Объявления Свеча, Лебяжье,
    # Даровской»): вердикт по одному городу ничего о ней не значит, и решение —
    # за человеком. Правило из P236: общий донор должен стоять в нескольких
    # районах, иначе он выглядел бы «чужим» в каждом из них.
    marker_hits_all = mentions_district_marker(group_name, district_markers or {})
    multi_district = (
        bool(marker_hits_all) and own_region_id in marker_hits_all and len(marker_hits_all) > 1
    )

    # Наши области: по VK (город главной группы) и по иерархии регионов.
    our_oblasts = own.oblast_names

    if place.known:
        raion_key = place_key(place.raion)
        own_key = own.raion_key
        if own_key and raion_key == own_key:
            same_oblast = (
                not our_oblasts
                or not oblast_key(place.oblast)
                or any(oblast_same(place.oblast, name) for name in our_oblasts)
            )
            if same_oblast:
                return GroupVerdict(
                    verdict=VERDICT_OWN,
                    district=place.raion,
                    reason="город группы — %s (%s)" % (place.title, place.raion),
                    place=place,
                    evidence="city",
                )
            return GroupVerdict(
                verdict=VERDICT_FOREIGN,
                district="%s, %s" % (place.raion, place.oblast),
                reason="город группы — %s (%s), а наш район — %s (%s)"
                % (place.title, place.raion, own.raion or own.name, own.oblast),
                place=place,
                evidence="city",
            )
        if own_key:
            if multi_district:
                others_codes = sorted(
                    code
                    for code, rid in region_ids_by_code.items()
                    if rid in marker_hits_all and rid != own_region_id
                )
                return GroupVerdict(
                    verdict=VERDICT_UNKNOWN,
                    district=", ".join(others_codes),
                    reason=(
                        "название называет несколько районов (%s) — группа многорайонная, "
                        "решение за человеком" % ", ".join(others_codes)
                    ),
                    place=place,
                    evidence="name",
                )
            return GroupVerdict(
                verdict=VERDICT_FOREIGN,
                district=place.label(),
                reason="город группы — %s (%s); наш район — %s"
                % (place.title, place.raion, own.raion or own.name),
                place=place,
                evidence="city",
            )

    # --- сверка по ОБЛАСТИ, когда по РАЙОНУ решить нельзя ---------------------
    # У нового региона главной группы ещё нет, значит нет и города, а значит
    # «наш район» неизвестен. Раньше на этом месте сверка по городу просто
    # пропускалась, и вердикт решался ПО НАЗВАНИЮ группы: «Зеленогорск»
    # (Красноярский край) проходил в пул Марий Эла, потому что в списке
    # локалитетов Моркинского есть посёлок Зеленогорск.
    #
    # Теперь область региона известна (по иерархии регионов), и город группы
    # сверяется с ней: город указывает на ЧУЖУЮ область ⇒ «свой» по имени
    # объявлять нельзя, вердикт «не его».
    #
    # Область нужна, а не список локалитетов: список у малых деревень неполон,
    # и правило «город не в списке ⇒ чужой» выкидывало бы настоящих доноров.
    # Область же — это адрес, и ошибиться в ней трудно.
    #
    # Сверка по области — ОБЩАЯ, а не только для регионов без главной группы
    # (P272). У региона с главной группой «наш район» известен, но «район
    # ГРУППЫ» может быть неизвестен: город-областной центр (Казань, Челябинск,
    # Москва, Советск Калининградской области) в VK к району не привязан —
    # ``area`` приходит пустым, ``VKPlace.known`` ложно, хотя ОБЛАСТЬ известна.
    # Раньше блок сверки пропускался целиком, и вердикт решал название группы:
    # «ПОЗИТИВНЫЕ ПОЛЯНЫ Вятские Поляны Кукмор» в пуле ``kukmor`` объявлялся
    # нашим, хотя город указывает на другую область.
    #
    # Порядок прежний: сначала сверка по РАЙОНУ (если он известен у обоих),
    # потом — по области. Сверка по области молчит, если область города
    # неизвестна (Москва без ``region``) или область региона неизвестна: «не
    # знаю» остаётся «не знаю». Область, совпавшая с нашей, — не отказ:
    # дальше решает название (как раньше).
    if place.place_known and place.oblast and our_oblasts:
        if not any(oblast_same(place.oblast, name) for name in our_oblasts):
            if multi_district:
                # Многорайонная группа (P236) — вердикт по одному городу ничего
                # о ней не значит: решение за человеком. Как и в ветке выше.
                others_codes = sorted(
                    code
                    for code, rid in region_ids_by_code.items()
                    if rid in marker_hits_all and rid != own_region_id
                )
                return GroupVerdict(
                    verdict=VERDICT_UNKNOWN,
                    district=", ".join(others_codes),
                    reason=(
                        "название называет несколько районов (%s) — группа многорайонная, "
                        "решение за человеком" % ", ".join(others_codes)
                    ),
                    place=place,
                    evidence="name",
                )
            return GroupVerdict(
                verdict=VERDICT_FOREIGN,
                district=place.label(),
                reason="город группы — %s (%s), а наша область — %s"
                % (place.title, place.oblast, ", ".join(our_oblasts)),
                place=place,
                evidence="city",
            )

    # --- город неизвестен: сверка по НАЗВАНИЮ группы ------------------------
    # «Свой» объявляется только если название называет наше место целиком и
    # не называет место другого района (P271): «Турек» — общий ключ с
    # «Русский Турек» (``ur``) — нашим местом не является.
    mentioned = _mentions_region(group_name, locality_index)
    name_reason = ""
    if own_region_id in mentioned:
        claimed, why = _locality_claim(group_name, locality_index, own_region_id)
        if claimed:
            return GroupVerdict(
                verdict=VERDICT_OWN,
                district=own.raion or own.name,
                reason="название группы называет наш район (%s); город группы неизвестен" % why,
                place=place,
                evidence="name",
            )
        # Название называет наше место не целиком или называет чужое место не
        # хуже: «свой» объявлять нельзя. И «чужой» тоже нельзя — решение за
        # человеком (группа остаётся в пуле).
        name_reason = why
    # «Чужой» по названию — только маркер района, и только один.
    # Группа, называющая область целиком («…Кировская область»), — материал на
    # всю область, а не «чужой район»: маркер «Киров» нашёлся бы в названии
    # области, и вердикт «чужой» был бы неверным.
    area_hits = mentions_district_marker(group_name, area_markers or {})
    marker_hits = [rid for rid in marker_hits_all if rid != own_region_id]
    if marker_hits and not area_hits and own_region_id not in mentioned:
        others_codes = sorted(
            code for code, rid in region_ids_by_code.items() if rid in marker_hits
        )
        return GroupVerdict(
            verdict=VERDICT_FOREIGN,
            district=", ".join(others_codes),
            reason="название группы называет маркер чужого района (%s); город группы неизвестен"
            % ", ".join(others_codes),
            place=place,
            evidence="name",
        )

    # --- описание умеет только повысить вердикт до «свой» -------------------
    desc_mentioned = _mentions_region(group_description, locality_index)
    desc_others = [rid for rid in desc_mentioned if rid != own_region_id]
    if own_region_id in desc_mentioned and not desc_others:
        claimed, why = _locality_claim(group_description, locality_index, own_region_id)
        if claimed:
            return GroupVerdict(
                verdict=VERDICT_OWN,
                district=own.raion or own.name,
                reason="описание группы называет ровно наш район (%s); город группы неизвестен"
                % why,
                place=place,
                evidence="description",
            )
        name_reason = name_reason or why

    return GroupVerdict(
        verdict=VERDICT_UNKNOWN,
        district="",
        reason=name_reason
        or (
            "город группы неизвестен, а название не называет ровно один район — "
            "решение за человеком"
        ),
        place=place,
        evidence="name",
    )


__all__ = [
    "VERDICT_OWN",
    "VERDICT_FOREIGN",
    "VERDICT_UNKNOWN",
    "VKPlace",
    "GroupVerdict",
    "RegionDistrict",
    "region_district",
    "resolve_place",
    "group_place",
    "classify_group",
    "place_key",
    "norm_place",
    "district_keys",
    "oblast_key",
    "oblast_same",
    "reset_cache",
    "load_region_districts",
    "audit_region_donors",
]


# ---------------------------------------------------------------------------
# Сервисная часть: работа с БД и VK
# ---------------------------------------------------------------------------


def _declared_oblast(regions_by_id: Dict[int, Any], region: Any) -> str:
    """Область региона по **иерархии регионов** — без VK и без миграций.

    **Откуда.** У каждого района есть родитель (``regions.parent_region_id``) —
    это область: «МАРИ-ТУРЕКСКИЙ - ИНФО» → «МАРИЙ ЭЛ - ИНФО». У области
    (``kind='oblast'``) родителя нет, и область — она сама.

    **Зачем.** У нового региона главной группы ещё нет, значит нет и города,
    а город — это и есть адрес региона в терминах VK. Без иерархии сверять
    город группы не с чем, и вердикт решался по названию группы (P270).
    Иерархия уже есть в базе и заполняется при создании региона — в отличие
    от поля ``oblast`` в ``region_configs``, которого там нет вовсе.

    Пустая строка — область неизвестна (регион без родителя). Тогда правило
    молчит, а не решает по названию: «не знаю» остаётся «не знаю».
    """
    from modules.donor_triage import district_part

    kind = str(getattr(region, "kind", "") or "raion")
    if kind == "oblast":
        return district_part(str(getattr(region, "name", "") or ""))
    parent = regions_by_id.get(int(getattr(region, "parent_region_id", 0) or 0))
    if parent is None:
        return ""
    if str(getattr(parent, "kind", "") or "raion") != "oblast":
        # Родитель — не область (например, страна): область неизвестна.
        return ""
    return district_part(str(getattr(parent, "name", "") or ""))


async def load_region_districts(
    session: Any,
    api_call: Callable[[str, Dict[str, Any]], Dict[str, Any]],
) -> Dict[str, RegionDistrict]:
    """Наши районы и их «район + область» по VK — из городов главных групп.

    Город главной группы региона — это адрес самого региона, а значит и его
    района в терминах VK. Отсюда берётся эталон «наш район = …»: без него
    сравнивать не с чем, а таблица районов в проекте хранит коды (``oparino``),
    а не названия районов.

    Район без главной группы или с неизвестным городом остаётся с пустым
    ``raion``: «нашего района» тогда неизвестно, и сверка идёт по **области**
    (``oblast_declared`` — по иерархии регионов). Если и область неизвестна,
    регион сравнивается только по названию группы.
    """
    from sqlalchemy import select

    from database.models import Region
    from database.models_extended import RegionConfig

    regions = list((await session.execute(select(Region))).scalars().all())
    regions_by_id = {int(r.id): r for r in regions}
    configs = {
        str(c.region_code): c for c in (await session.execute(select(RegionConfig))).scalars().all()
    }

    main_ids = sorted({abs(int(r.vk_group_id)) for r in regions if r.vk_group_id})
    city_by_group: Dict[int, Tuple[int, str]] = {}
    if main_ids and api_call is not None:
        try:
            infos = await asyncio.to_thread(
                api_call,
                "groups.getById",
                {"group_ids": ",".join(str(i) for i in main_ids), "fields": "city"},
            )
            rows = _payload_rows(infos)
            for row in rows:
                city = row.get("city") or {}
                try:
                    gid = abs(int(row.get("id") or 0))
                    cid = int(city.get("id") or 0)
                except (TypeError, ValueError):
                    continue
                if gid:
                    city_by_group[gid] = (cid, str(city.get("title") or ""))
        except Exception as exc:  # noqa: BLE001 — без VK сравнение будет по названию
            logger.warning("groups.getById (города регионов) не удался: %s", exc)

    out: Dict[str, RegionDistrict] = {}
    for region in regions:
        code = str(region.code)
        localities = list(getattr(configs.get(code), "localities", None) or [])
        raion = ""
        oblast = ""
        if region.vk_group_id:
            gid = abs(int(region.vk_group_id))
            cid, title = city_by_group.get(gid, (0, ""))
            if cid:
                place = await asyncio.to_thread(resolve_place, api_call, cid, title)
                raion = place.raion
                oblast = place.oblast
        out[code] = region_district(
            code,
            str(region.name or ""),
            raion=raion,
            oblast=oblast,
            oblast_declared=_declared_oblast(regions_by_id, region),
            localities=localities,
        )
    return out


async def audit_region_donors(
    session: Any,
    api_call: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]],
    region_codes: Sequence[str],
    *,
    only_active: bool = True,
) -> Dict[str, Any]:
    """Разбор доноров указанных районов: вердикт по каждому.

    Возвращает ``{"regions": {code: {...}}, "errors": [...]}``. Модуль **ничего не
    пишет**: решение по выключению принимает человек (или
    ``scripts/donor_triage.py --apply``).
    """
    from sqlalchemy import select

    from database.models import Community, Region
    from modules.donor_triage import build_locality_index

    regions = {int(r.id): r for r in (await session.execute(select(Region))).scalars().all()}
    by_code = {str(r.code): r for r in regions.values()}
    region_ids_by_code = {code: int(r.id) for code, r in by_code.items()}

    stmt = select(Community)
    if only_active:
        stmt = stmt.where(Community.is_active.is_(True))
    rows = list((await session.execute(stmt)).scalars().all())

    districts = await load_region_districts(session, api_call)
    locality_index = build_locality_index(regions, await _region_configs(session))
    markers = district_marker_index(regions, locality_index)
    area_markers = area_marker_index(regions)

    # VK-данные групп: city + description одним батчем на все регионы разом.
    wanted = sorted(
        {
            abs(int(c.vk_id or 0))
            for c in rows
            if int(c.region_id) in {region_ids_by_code.get(code, -1) for code in region_codes}
        }
    )
    group_infos: Dict[int, Dict[str, Any]] = {}
    if wanted and api_call is not None:
        for start in range(0, len(wanted), 150):
            chunk = wanted[start : start + 150]
            try:
                response = await asyncio.to_thread(
                    api_call,
                    "groups.getById",
                    {"group_ids": ",".join(str(i) for i in chunk), "fields": "city,description"},
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("groups.getById не удался: %s", exc)
                continue
            items = _payload_rows(response)
            for item in items:
                try:
                    gid = abs(int(item.get("id") or 0))
                except (TypeError, ValueError):
                    continue
                if gid:
                    group_infos[gid] = item

    out: Dict[str, Any] = {"regions": {}, "errors": []}
    for code in region_codes:
        region = by_code.get(code)
        if region is None:
            out["errors"].append("регион %r не найден" % code)
            continue
        own = districts.get(code) or region_district(code, str(region.name or ""))
        entries: List[Dict[str, Any]] = []
        for row in rows:
            if int(row.region_id) != int(region.id):
                continue
            gid = abs(int(row.vk_id or 0))
            info = group_infos.get(gid, {})
            # Имя — ОФИЦИАЛЬНОЕ, из VK. Публикация подписывает источник именно
            # им (ADR-0011), и судить его надо тем же: имя в базе стареет
            # (группа переименовалась), и по старому имени чужак выглядит
            # своим. Ровно этим объяснялось слепое место перепроверки: группа
            # «ОБЪЯВЛЕНИЯ г МАЛМЫЖ» в базе — на самом деле «ОБЪЯВЛЕНИЯ НОЛИНСК
            # КИР ОБЛ», и пул объявлял её «своей».
            official_name = " ".join(str(info.get("name") or "").split())
            db_name = str(row.name or "")
            place = await asyncio.to_thread(group_place, api_call, info) if info else VKPlace()
            verdict = classify_group(
                place,
                own=own,
                own_region_id=int(region.id),
                region_ids_by_code=region_ids_by_code,
                locality_index=locality_index,
                group_name=official_name or db_name,
                group_description=str(info.get("description") or ""),
                district_markers=markers,
                area_markers=area_markers,
            )
            entries.append(
                {
                    "row_id": int(row.id),
                    "vk_id": gid,
                    "name": db_name,
                    "official_name": official_name,
                    "category": str(row.category or ""),
                    "is_active": bool(row.is_active),
                    "verdict": verdict.verdict,
                    "district": verdict.district,
                    "reason": verdict.reason,
                    "evidence": verdict.evidence,
                    "city": place.title,
                    "city_raion": place.raion,
                    "city_oblast": place.oblast,
                    "is_own_main": abs(int(region.vk_group_id or 0)) == gid,
                }
            )
        entries.sort(key=lambda e: (e["category"], e["row_id"]))
        out["regions"][code] = {
            "region_name": str(region.name or ""),
            "own_raion": own.raion,
            "own_oblast": own.oblast,
            "own_oblast_declared": own.oblast_declared,
            "localities": own.localities,
            "entries": entries,
            "counts": {
                "own": sum(1 for e in entries if e["verdict"] == VERDICT_OWN),
                "foreign": sum(1 for e in entries if e["verdict"] == VERDICT_FOREIGN),
                "unknown": sum(1 for e in entries if e["verdict"] == VERDICT_UNKNOWN),
            },
        }
    return out


async def classify_candidates(
    session: Any,
    api_call: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]],
    region_code: str,
    candidates: Sequence[Dict[str, Any]],
) -> Dict[int, GroupVerdict]:
    """Вердикт по кандидатам в засев (ещё не заведённым в пул).

    ``candidates`` — список ``{"vk_id": int, "name": str}``. Возвращает словарь
    ``{abs(vk_id): GroupVerdict}``. Кандидат, которого нет в ответе VK, в словаре
    не появляется: его нечем судить (значит — «не знаю», и засев не должен его
    молча пропустить).
    """
    from sqlalchemy import select

    from database.models import Region
    from modules.donor_triage import build_locality_index

    region = (
        (await session.execute(select(Region).where(Region.code == region_code))).scalars().first()
    )
    if region is None:
        return {}

    regions = {int(r.id): r for r in (await session.execute(select(Region))).scalars().all()}
    region_ids_by_code = {str(r.code): int(r.id) for r in regions.values()}
    districts = await load_region_districts(session, api_call)
    locality_index = build_locality_index(regions, await _region_configs(session))
    markers = district_marker_index(regions, locality_index)
    area_markers = area_marker_index(regions)
    own = districts.get(region_code) or region_district(region_code, str(region.name or ""))

    wanted = sorted({abs(int(c.get("vk_id") or 0)) for c in candidates if c.get("vk_id")})
    group_infos: Dict[int, Dict[str, Any]] = {}
    if wanted and api_call is not None:
        for start in range(0, len(wanted), 150):
            chunk = wanted[start : start + 150]
            try:
                response = await asyncio.to_thread(
                    api_call,
                    "groups.getById",
                    {"group_ids": ",".join(str(i) for i in chunk), "fields": "city,description"},
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("groups.getById не удался: %s", exc)
                continue
            for item in _payload_rows(response):
                try:
                    gid = abs(int(item.get("id") or 0))
                except (TypeError, ValueError):
                    continue
                if gid:
                    group_infos[gid] = item

    names = {abs(int(c.get("vk_id") or 0)): str(c.get("name") or "") for c in candidates}

    out: Dict[int, GroupVerdict] = {}
    for gid, info in group_infos.items():
        place = await asyncio.to_thread(group_place, api_call, info)
        out[gid] = classify_group(
            place,
            own=own,
            own_region_id=int(region.id),
            region_ids_by_code=region_ids_by_code,
            locality_index=locality_index,
            group_name=names.get(gid, "") or str(info.get("name") or ""),
            group_description=str(info.get("description") or ""),
            district_markers=markers,
            area_markers=area_markers,
        )
    return out


async def _region_configs(session: Any) -> Dict[str, Any]:
    from sqlalchemy import select

    from database.models_extended import RegionConfig

    return {
        str(c.region_code): c for c in (await session.execute(select(RegionConfig))).scalars().all()
    }


# ---------------------------------------------------------------------------
# Разбор источников публикации: чужой район — не публикуем (P292)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SourceDecision:
    """Решение по одному источнику: публикуем или выбрасываем.

    ``verdict`` — разбор места источника (``own`` / ``foreign`` / ``unknown``).
    ``publishable`` — можно ли публиковать его посты в этом регионе.
    ``note`` — пометка «не из нашего района (…)» для источника, который остаётся.

    **Якорь — наш собственный пул.** Источник, который стоит в пуле этого
    региона, своим по определению: в пул его завёл человек. Ошибка в городе
    VK у такого источника (а такие есть: «Мелетский сельский дом культуры» с
    городом Казань, «Памятные даты военной истории» с городом Москва) — это
    ошибка данных, а не повод молча выкинуть местный материал. Решать её
    должен человек — через перепроверку пула.

    **Вне пула — только наш.** Такой источник попал в регион не сам: его принёс
    репост нашего донора, и разборщик развернул репост к оригиналу
    (``utils/post_utils.clear_copy_history``), из-за чего владельцем поста стал
    чужой автор («СВОи СТИХИ», Коломна). Таких авторов нет ни в одном пуле,
    поэтому проверка пуля их не видит вовсе — и «свой» по названию их не
    спасает: автор из другого района.

    **«Не знаю» — не «чужая».** Район неизвестен ⇒ публикуем: пометка
    «не из нашего района» была бы враньём читателю (ADR-0011, поправка
    29.11), а молчаливое выбрасывание отняло бы у района его материал.
    """

    owner_key: str
    verdict: str
    publishable: bool
    district: str = ""
    reason: str = ""
    evidence: str = ""
    from_pool: bool = False
    in_pool_region: str = ""
    official_name: str = ""
    note: str = ""


async def decide_sources(
    session: Any,
    api_call: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]],
    region_code: str,
    owner_ids: Sequence[int],
    names: Optional[Dict[str, str]] = None,
) -> Dict[str, SourceDecision]:
    """Разобрать источники публикации региона: кому можно публиковаться.

    Возвращает ``{ключ источника: SourceDecision}``. Ключи те же, что у
    ``group_names`` в волне (``str(abs(owner_id))``).

    **Название берётся официальное, из VK.** Публикация подписывает источник
    официальным именем (ADR-0011), и судить его надо тем же: в базе имя
    стареет (группа переименовалась), и по старому имени чужой источник
    выглядит своим. Отсюда и слепое место перепроверки пула: она судила по
    ``communities.name`` и потому объявила нолинскую группу «своей».
    """
    names = names or {}
    if api_call is None:
        return {}

    from sqlalchemy import select

    from database.models import Community, Region
    from modules.donor_triage import build_locality_index

    region = (
        (await session.execute(select(Region).where(Region.code == region_code))).scalars().first()
    )
    if region is None:
        return {}

    regions = {int(r.id): r for r in (await session.execute(select(Region))).scalars().all()}
    region_ids_by_code = {str(r.code): int(r.id) for r in regions.values()}
    districts = await load_region_districts(session, api_call)
    locality_index = build_locality_index(regions, await _region_configs(session))
    markers = district_marker_index(regions, locality_index)
    area_markers = area_marker_index(regions)
    own = districts.get(region_code) or region_district(region_code, str(region.name or ""))

    wanted = sorted({abs(int(gid)) for gid in owner_ids if gid})
    if not wanted:
        return {}

    # Официальные имена из VK: судить источник надо тем же именем, каким его
    # подписывает публикация.
    infos: Dict[int, Dict[str, Any]] = {}
    vk_names: Dict[int, str] = {}
    for start in range(0, len(wanted), 150):
        chunk = wanted[start : start + 150]
        try:
            response = await asyncio.to_thread(
                api_call,
                "groups.getById",
                {
                    "group_ids": ",".join(str(i) for i in chunk),
                    "fields": "city,description",
                },
            )
        except Exception as exc:  # noqa: BLE001 — без VK разбора не будет
            logger.warning("groups.getById (разбор источников) не удался: %s", exc)
            continue
        for item in _payload_rows(response):
            try:
                gid = abs(int(item.get("id") or 0))
            except (TypeError, ValueError):
                continue
            if not gid:
                continue
            infos[gid] = item
            official = " ".join(str(item.get("name") or "").split())
            if official:
                vk_names[gid] = official

    # Наш пул: в каких регионах группа стоит активным донором. Группа может
    # стоять в нескольких регионах сразу (P236) — поэтому множество, а не один.
    pool_rows = (
        await session.execute(
            select(Community.vk_id, Community.region_id).where(Community.is_active.is_(True))
        )
    ).all()
    pool_regions_of: Dict[int, Set[int]] = {}
    for vk_id, region_id in pool_rows:
        try:
            pool_regions_of.setdefault(abs(int(vk_id)), set()).add(int(region_id))
        except (TypeError, ValueError):
            continue

    out: Dict[str, SourceDecision] = {}
    for gid, info in infos.items():
        place = await asyncio.to_thread(group_place, api_call, info)
        official_name = vk_names.get(gid, "")
        group_name = official_name or names.get(str(gid)) or str(info.get("name") or "")
        verdict = classify_group(
            place,
            own=own,
            own_region_id=int(region.id),
            region_ids_by_code=region_ids_by_code,
            locality_index=locality_index,
            group_name=group_name,
            group_description=str(info.get("description") or ""),
            district_markers=markers,
            area_markers=area_markers,
        )
        pool_regions = pool_regions_of.get(gid, set())
        from_pool = int(region.id) in pool_regions
        in_pool_region = ",".join(
            sorted(code for code, rid in region_ids_by_code.items() if rid in pool_regions)
        )

        # Чужой район выбрасываем, только если источник НЕ наш активный донор:
        # свой донор — решение человека, и ошибка в городе VK у него не должна
        # молча отнять у района материал.
        publishable = not (verdict.verdict == VERDICT_FOREIGN and not from_pool)
        note = ""
        if verdict.verdict == VERDICT_FOREIGN and publishable:
            note = FOREIGN_SOURCE_NOTE
            if verdict.district:
                note = "%s (%s)" % (note, verdict.district)
        out[str(gid)] = SourceDecision(
            owner_key=str(gid),
            verdict=verdict.verdict,
            publishable=publishable,
            district=verdict.district,
            reason=verdict.reason,
            evidence=verdict.evidence,
            from_pool=from_pool,
            in_pool_region=in_pool_region,
            official_name=official_name,
            note=note,
        )
    return out


def foreign_owner_keys(decisions: Dict[str, SourceDecision]) -> Set[str]:
    """Ключи источников, которым публиковаться нельзя."""
    return {key for key, d in decisions.items() if not d.publishable}


def filter_posts_by_decisions(
    posts: Sequence[Dict[str, Any]],
    decisions: Dict[str, SourceDecision],
) -> List[Dict[str, Any]]:
    """Оставить посты, чьи источники публиковаться могут.

    Ключ источника — ``str(abs(owner_id))``, как в ``decide_sources`` и в
    ``group_names`` волны. Пост без владельца (личная страница) остаётся:
    его нечем судить, и выбрасывать неизвестное — не значит выбрасывать
    половину ленты.

    Отсев идёт **до** отбора постов: иначе чужой пост занял бы место, а наш
    материал отбора не получил бы.
    """
    banned = foreign_owner_keys(decisions)
    out: List[Dict[str, Any]] = []
    for post in posts or []:
        raw = post.get("owner_id", post.get("from_id", 0)) or 0
        try:
            key = str(abs(int(raw)))
        except (TypeError, ValueError):
            key = ""
        if key and key in banned:
            continue
        out.append(post)
    return out
