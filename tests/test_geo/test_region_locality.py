"""Тесты правила «свой район или не его» (``modules/region_locality.py``).

**Что здесь проверяется.** Разбор Промта КАРМАНА #229: группа «Стрельский сельский
Дом Культуры» стояла в пуле Опаринского района, а её город по VK — «Стрелка»,
**Вадский район, Нижегородская область**. Значит «свой / не его» должно
определяться по **городу** (по точному ``city_id``), а не по названию группы:
«Стрельский» ≠ «Стрельская», а «Речной» есть и в Опаринском, и в Кумёнском.

Проверяются чистые функции модуля; VK подменён фальшивым ``api_call``, БД не нужна.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from modules.region_locality import (
    VERDICT_FOREIGN,
    VERDICT_OWN,
    VERDICT_UNKNOWN,
    VKPlace,
    area_marker_index,
    classify_group,
    district_marker_index,
    mark_foreign_source,
    mentions_district_marker,
    place_key,
    region_district,
    reset_cache,
    resolve_place,
)


@pytest.fixture(autouse=True)
def _clean_place_cache():
    """Кэш мест живёт в процессе — тесты не должны видеть чужие ответы VK."""
    reset_cache()
    yield
    reset_cache()


#: Наш район: Опаринский (как его отдаёт VK по городу главной группы).
OPARINO = region_district(
    "oparino",
    "ОПАРИНО - ИНФО",
    raion="Опаринский район",
    oblast="Кировская область",
    localities=["Опарино", "Маромица", "Заря", "Стрельская", "Вазюк"],
)

#: Регионы-эталоны: id → название (для маркеров и сверки названий).
REGIONS = {
    50: SimpleNamespace(code="oparino", name="ОПАРИНО - ИНФО", kind="raion"),
    1: SimpleNamespace(code="mi", name="МАЛМЫЖ - ИНФО", kind="raion"),
    5: SimpleNamespace(code="ur", name="УРЖУМ - ИНФО", kind="raion"),
    21: SimpleNamespace(code="kirov_obl", name="КИРОВСКАЯ ОБЛАСТЬ - ИНФО", kind="oblast"),
}
REGION_IDS_BY_CODE = {r.code: rid for rid, r in REGIONS.items()}


def _fake_api(cities):
    """Подмена VK: ``database.getCities`` отдаёт заранее заданный список."""

    def api_call(method, params):
        assert method == "database.getCities"
        return list(cities)

    return api_call


def _index_with_ur():
    """Индекс локалитетей, где известны и наш район, и соседний (Уржум)."""
    from modules.donor_triage import LocalityIndex

    index = LocalityIndex()
    index.add_region(50, "ОПАРИНО - ИНФО")
    index.add_region(5, "УРЖУМ - ИНФО")
    return index


#: Список населённых пунктов, как его отдаёт VK: несколько одноимённых «Калинино»
#: в разных районах — ровно тот случай, где сверка по названию дала бы неверный
#: район (Малмыжский вместо Кунгурского).
CITY_LIST = [
    {
        "id": 1132567,
        "title": "Стрельская",
        "area": "Опаринский район",
        "region": "Кировская область",
    },
    {"id": 1139453, "title": "Стрелка", "area": "Вадский район", "region": "Нижегородская область"},
    {"id": 1042118, "title": "Стрелка", "area": "Темрюкский район", "region": "Краснодарский край"},
    {"id": 10684, "title": "Опарино", "area": "Опаринский район", "region": "Кировская область"},
    {"id": 1132130, "title": "Калинино", "area": "Малмыжский район", "region": "Кировская область"},
    {"id": 999111, "title": "Калинино", "area": "Кунгурский район", "region": "Пермский край"},
]


def test_resolve_place_matches_exact_city_id():
    """Место определяется по точному ``city_id``, а не по названию.

    «Стрелка» встречается в списке дважды (Вадский район и Темрюкский) — берётся
    именно та строка, чей id совпал с городом сообщества.
    """
    api = _fake_api(CITY_LIST)
    place = resolve_place(api, 1139453, "Стрелка")
    assert place.resolved is True
    assert place.raion == "Вадский район"
    assert place.oblast == "Нижегородская область"

    other = resolve_place(api, 1042118, "Стрелка")
    assert other.raion == "Темрюкский район"


def test_resolve_place_unknown_city_is_not_resolved():
    """Город, которого нет в списке VK → «неизвестно», а не «наш район»."""
    place = resolve_place(_fake_api(CITY_LIST), 777, "НигдеSuch")
    assert place.resolved is False
    assert place.known is False


def test_resolve_place_without_city_id():
    """Нет city_id → неизвестное место (без вызова VK)."""
    place = resolve_place(_fake_api(CITY_LIST), 0, "")
    assert place.known is False


def test_resolve_place_vk_error_is_not_fatal():
    """Отказ VK → «неизвестно», а не исключение (fail-open в сторону «не знаю»)."""

    def boom(method, params):
        raise RuntimeError("VK down")

    place = resolve_place(boom, 1139453, "Стрелка")
    assert place.known is False


def test_classify_own_by_city():
    """Город группы в нашем районе → свой."""
    place = VKPlace(
        city_id=10684,
        title="Опарино",
        raion="Опаринский район",
        oblast="Кировская область",
        resolved=True,
    )
    verdict = classify_group(place, own=OPARINO, own_region_id=50)
    assert verdict.verdict == VERDICT_OWN
    assert verdict.evidence == "city"


def test_classify_foreign_by_city_names_true_district():
    """Город группы в чужом районе → «не его» с названием настоящего района.

    Это ровно случай Промта #229: «Стрельский сельский Дом Культуры», город
    «Стрелка» — Вадский район, Нижегородская область.
    """
    place = VKPlace(
        city_id=1139453,
        title="Стрелка",
        raion="Вадский район",
        oblast="Нижегородская область",
        resolved=True,
    )
    verdict = classify_group(place, own=OPARINO, own_region_id=50)
    assert verdict.verdict == VERDICT_FOREIGN
    assert "Вадский район" in verdict.district
    assert "Вадский район" in verdict.reason


def test_same_oblast_name_but_other_region_is_foreign():
    """Район другой — значит чужой, даже если область та же."""
    place = VKPlace(
        city_id=1132130,
        title="Калинино",
        raion="Малмыжский район",
        oblast="Кировская область",
        resolved=True,
    )
    malmyzh = region_district(
        "mi", "МАЛМЫЖ - ИНФО", raion="Малмыжский район", oblast="Кировская область"
    )
    verdict = classify_group(place, own=malmyzh, own_region_id=1)
    assert verdict.verdict == VERDICT_OWN

    oparino_verdict = classify_group(place, own=OPARINO, own_region_id=50)
    assert oparino_verdict.verdict == VERDICT_FOREIGN
    assert "Малмыжский район" in oparino_verdict.district


def test_unknown_city_without_name_is_unknown_not_own():
    """Город неизвестен и название ничего не называет → «не знаю», не «свой»."""
    verdict = classify_group(
        VKPlace(),
        own=OPARINO,
        own_region_id=50,
        region_ids_by_code=REGION_IDS_BY_CODE,
    )
    assert verdict.verdict == VERDICT_UNKNOWN
    assert verdict.is_unknown is True


def test_unknown_city_but_our_locality_in_name_is_own():
    """Город неизвестен, но название называет наш НП → свой."""
    from modules.donor_triage import LocalityIndex

    index = LocalityIndex()
    index.add_region(50, "ОПАРИНО - ИНФО")
    for locality in OPARINO.localities:
        index.add_locality(50, locality)

    verdict = classify_group(
        VKPlace(),
        own=OPARINO,
        own_region_id=50,
        region_ids_by_code=REGION_IDS_BY_CODE,
        locality_index=index,
        group_name="поселок Заря Опаринского муниципального округа",
    )
    assert verdict.verdict == VERDICT_OWN


def test_shared_village_name_is_not_foreign():
    """Одноимённая деревня чужого района не делает группу чужой.

    «Константиновский сельский дом культуры» — в Малмыжском районе это наш, а в
    других районах области есть одноимённые деревни. Совпадение по названию
    деревни не доказывает «чужой» → вердикт «не знаю», а не «не его».
    """
    from modules.donor_triage import LocalityIndex

    index = LocalityIndex()
    index.add_region(50, "ОПАРИНО - ИНФО")
    index.add_locality(50, "Опарино")

    verdict = classify_group(
        VKPlace(),
        own=OPARINO,
        own_region_id=50,
        region_ids_by_code=REGION_IDS_BY_CODE,
        locality_index=index,
        group_name="Константиновский сельский дом культуры филиал",
        district_markers=district_marker_index(REGIONS),
    )
    assert verdict.verdict == VERDICT_UNKNOWN


def test_foreign_by_district_marker_in_name():
    """Название с маркером чужого района → «не его» (маркер, а не деревня)."""
    from modules.donor_triage import LocalityIndex

    index = LocalityIndex()
    index.add_region(50, "ОПАРИНО - ИНФО")

    verdict = classify_group(
        VKPlace(),
        own=OPARINO,
        own_region_id=50,
        region_ids_by_code=REGION_IDS_BY_CODE,
        locality_index=index,
        group_name="Уржумская епархия",
        district_markers=district_marker_index(REGIONS),
    )
    assert verdict.verdict == VERDICT_FOREIGN
    assert "ur" in verdict.district


def test_area_wide_group_is_not_foreign():
    """Группа на всю область — не «чужой район»: материал не районный вовсе."""
    from modules.donor_triage import LocalityIndex

    index = LocalityIndex()
    index.add_region(50, "ОПАРИНО - ИНФО")

    verdict = classify_group(
        VKPlace(),
        own=OPARINO,
        own_region_id=50,
        region_ids_by_code=REGION_IDS_BY_CODE,
        locality_index=index,
        group_name="Где только люди не живут Кировская область",
        district_markers=district_marker_index(REGIONS),
        area_markers=area_marker_index(REGIONS),
    )
    assert verdict.verdict == VERDICT_UNKNOWN


def test_description_can_only_promote_to_own():
    """Описание умеет только повысить вердикт до «свой», но не объявить «чужой»."""
    from modules.donor_triage import LocalityIndex

    index = LocalityIndex()
    index.add_region(50, "ОПАРИНО - ИНФО")

    promoted = classify_group(
        VKPlace(),
        own=OPARINO,
        own_region_id=50,
        region_ids_by_code=REGION_IDS_BY_CODE,
        locality_index=index,
        group_name="Какая-то группа",
        group_description="Официальный адрес: Опаринский район",
    )
    assert promoted.verdict == VERDICT_OWN
    assert promoted.evidence == "description"

    not_promoted = classify_group(
        VKPlace(),
        own=OPARINO,
        own_region_id=50,
        region_ids_by_code=REGION_IDS_BY_CODE,
        locality_index=_index_with_ur(),
        group_name="Какая-то группа",
        group_description="В состав администрации входят: Уржум, Опарино",
    )
    assert not_promoted.verdict == VERDICT_UNKNOWN


def test_multi_district_group_is_not_foreign():
    """Группа, называющая несколько районов, — многорайонная, а не «чужая».

    «Все свои. Луза + Подосиновец + Опарино.» стоит в нескольких районах по
    праву (правило P236): её город указывает на один из них, но вердикт «не его»
    по одному городу ничего о ней не значит.
    """
    regions = dict(REGIONS)
    regions[48] = SimpleNamespace(code="luza", name="ЛУЗА - ИНФО", kind="raion")
    regions[49] = SimpleNamespace(code="podosinovets", name="ПОДОСИНОВЕЦ - ИНФО", kind="raion")
    ids_by_code = {r.code: rid for rid, r in regions.items()}

    place = VKPlace(
        city_id=14188,
        title="Подосиновец",
        raion="Подосиновский район",
        oblast="Кировская область",
        resolved=True,
    )
    verdict = classify_group(
        place,
        own=OPARINO,
        own_region_id=50,
        region_ids_by_code=ids_by_code,
        group_name="Все свои. Луза + Подосиновец + Опарино.",
        district_markers=district_marker_index(regions),
    )
    assert verdict.verdict == VERDICT_UNKNOWN
    assert "многорайонная" in verdict.reason


def test_district_marker_index_skips_oblast_and_strana():
    """Маркеры районов — только у ``kind='raion'``: область не «чужой район»."""
    markers = district_marker_index(REGIONS)
    assert 50 in markers
    assert 21 not in markers
    assert "опари" in markers[50]


def test_area_marker_index_collects_oblast():
    areas = area_marker_index(REGIONS)
    assert 21 in areas
    assert 50 not in areas


def test_mentions_district_marker():
    markers = district_marker_index(REGIONS)
    assert mentions_district_marker("Уржумская епархия", markers) == [5]
    assert mentions_district_marker("Стрельский сельский Дом Культуры", markers) == []
    assert mentions_district_marker("", markers) == []


# ---------------------------------------------------------------------------
# Район с дефисом в названии (P269)
# ---------------------------------------------------------------------------

#: Сеть с районами, у которых в названии есть дефис, и с соседями, которые
#: носят те же ключи: «Кирово» (область и tuzha), «Чепецкий» (falenki),
#: «Камские Поляны» (nizhnekamsk), «Устиново» (rybnaya_sloboda).
HYPHEN_REGIONS = {
    38: SimpleNamespace(code="chepetsk", name="КИРОВО-ЧЕПЕЦК - ИНФО", kind="raion"),
    70: SimpleNamespace(code="kamsko_ustinsky", name="КАМСКО-УСТИНСКИЙ - ИНФО", kind="raion"),
    63: SimpleNamespace(code="laishevo", name="ЛАИШЕВО - ИНФО", kind="raion"),
    39: SimpleNamespace(code="falenki", name="ФАЛЁНКИ - ИНФО", kind="raion"),
    66: SimpleNamespace(code="nizhnekamsk", name="НИЖНЕКАМСК - ИНФО", kind="raion"),
    59: SimpleNamespace(code="rybnaya_sloboda", name="РЫБНАЯ СЛОБОДА - ИНФО", kind="raion"),
    5: SimpleNamespace(code="ur", name="УРЖУМ - ИНФО", kind="raion"),
    19: SimpleNamespace(code="tuzha", name="Тужа, Кировская область", kind="raion"),
    21: SimpleNamespace(code="kirov_obl", name="КИРОВСКАЯ ОБЛАСТЬ - ИНФО", kind="oblast"),
}


def _hyphen_index():
    """Индекс локалитетов сети — как в бою (``build_locality_index``)."""
    from modules.donor_triage import LocalityIndex

    index = LocalityIndex()
    for rid, region in HYPHEN_REGIONS.items():
        index.add_region(rid, region.name)
    index.add_locality(39, "Чепецкий")
    index.add_locality(66, "Камские Поляны")
    index.add_locality(59, "Устиново")
    index.add_locality(5, "Русский Турек")
    return index


def test_hyphenated_district_gets_its_own_marker():
    """Район с дефисом получает маркер, который называет **его** район.

    «Кирово-Чепецк» разбирается по последнему « - » → «КИРОВО-ЧЕПЕЦК», но
    «Кирово» носят ещё tuzha с kirov_obl, а «Чепецк» — «Чепецкий» в
    falenki: слово-маркером тут быть не может. Остаётся составной маркер —
    он называет район целиком.
    """
    markers = district_marker_index(HYPHEN_REGIONS, _hyphen_index())
    assert markers[38] == ["киров чепец"]
    assert markers[70] == ["камск устин"]
    # Район без дефиса — маркер прежний.
    assert markers[63] == ["лаише"]
    assert markers[66] == ["нижне"]


def test_shared_marker_does_not_make_a_group_foreign():
    """Неуникальный маркер не роняет вердикт в «чужой».

    «Камское море» — озеро в Лайшевском районе. Старый маркер «камск» ловил
    его как «чужой район kamsko_ustinsky», хотя «Камск» носят ещё «Камский»
    (pestretsy) и «Камские Поляны» (nizhnekamsk). Теперь маркер выключен —
    и вердикт остаётся «не знаю», а не «чужой» по ошибке.
    """
    laishevo = region_district("laishevo", "ЛАИШЕВО - ИНФО")
    ids_by_code = {r.code: rid for rid, r in HYPHEN_REGIONS.items()}
    index = _hyphen_index()

    verdict = classify_group(
        VKPlace(),
        own=laishevo,
        own_region_id=63,
        region_ids_by_code=ids_by_code,
        locality_index=index,
        group_name="Камское море",
        district_markers=district_marker_index(HYPHEN_REGIONS, index),
        area_markers=area_marker_index(HYPHEN_REGIONS),
    )
    assert verdict.verdict == VERDICT_UNKNOWN


def test_compound_marker_names_the_district_and_not_the_ambiguous_word():
    """Составной маркер ловит «Мари-Турек», но не «Русский Турек».

    «Турек» делит ключ с «Русский Турек» (ur) — словом-маркером он быть не
    может. Составной маркер «мари турек» требует **все** свои слова подряд,
    поэтому чужая деревня «Русский Турек» за наш район не проходит.
    """
    regions = dict(HYPHEN_REGIONS)
    regions[900] = SimpleNamespace(code="mari_tureksky", name="МАРИ-ТУРЕКСКИЙ - ИНФО", kind="raion")
    index = _hyphen_index()
    index.add_region(900, "МАРИ-ТУРЕКСКИЙ - ИНФО")
    index.add_locality(900, "Мари-Турек")

    markers = district_marker_index(regions, index)
    assert markers[900] == ["мари турек"]
    assert mentions_district_marker("Мари-Турек", markers) == [900]
    assert mentions_district_marker("Мари-Турекский район", markers) == [900]
    assert mentions_district_marker("Русский Турек", markers) == []
    assert mentions_district_marker("Турек", markers) == []


def test_multi_district_rule_sees_our_marker():
    """Правило многорайонного донора (P236) видит и наш маркер.

    «Мари-Турек» + «Уржум» — группа честно многорайонная: вердикт «не знаю»,
    решение за человеком. Раньше наш маркер не виден был вовсе, и такая
    группа считалась однородной.
    """
    regions = dict(HYPHEN_REGIONS)
    regions[900] = SimpleNamespace(code="mari_tureksky", name="МАРИ-ТУРЕКСКИЙ - ИНФО", kind="raion")
    index = _hyphen_index()
    index.add_region(900, "МАРИ-ТУРЕКСКИЙ - ИНФО")
    index.add_locality(900, "Мари-Турек")
    markers = district_marker_index(regions, index)
    ids_by_code = {r.code: rid for rid, r in regions.items()}

    own = region_district(
        "mari_tureksky",
        "МАРИ-ТУРЕКСКИЙ - ИНФО",
        raion="Мари-Турекский район",
        oblast="Республика Марий Эл",
    )
    place = VKPlace(
        city_id=14188,
        title="Подосиновец",
        raion="Подосиновский район",
        oblast="Кировская область",
        resolved=True,
    )
    verdict = classify_group(
        place,
        own=own,
        own_region_id=900,
        region_ids_by_code=ids_by_code,
        locality_index=index,
        group_name="Мари-Турек и Уржум",
        district_markers=markers,
    )
    assert verdict.verdict == VERDICT_UNKNOWN
    assert "многорайонная" in verdict.reason


def test_place_key_survives_case_and_padeg():
    assert place_key("Опаринский район") == place_key("Опарино")
    assert place_key("ОПАРИНО") == place_key("Опарино")
    assert place_key("") == ""


def test_mark_foreign_source_appends_note():
    """Пометка идёт в ту же строку: отдельная строка съела бы следующий пункт."""
    assert (
        mark_foreign_source(
            "Стрельский сельский Дом Культуры", "не из нашего района (Вадский район)"
        )
        == "Стрельский сельский Дом Культуры — не из нашего района (Вадский район)"
    )
    assert mark_foreign_source("Свой клуб", "") == "Свой клуб"
    assert mark_foreign_source("", "не из нашего района") == ""


# ---------------------------------------------------------------------------
# Новый регион без главной группы: сверка по области (P270)
# ---------------------------------------------------------------------------

#: Новый район Марий Эла: главной группы ещё нет, значит нет и «нашего района»
#: (``raion`` пуст), но область известна — по иерархии регионов.
MARI_TUREKSKY = region_district(
    "mari_tureksky",
    "МАРИ-ТУРЕКСКИЙ - ИНФО",
    oblast="МАРИЙ ЭЛ",
    localities=[
        "Мари-Турек",
        "Большой Карлыган",
        "Косолапово",
        "Мари-Билямор",
        "Мариец",
        "Хлебниково",
        "Энгербал",
        "Сардаял",
        "Сысоево",
        "Нартас",
    ],
)

MORKINSKY = region_district(
    "morkinsky",
    "МОРКИНСКИЙ - ИНФО",
    oblast="МАРИЙ ЭЛ",
    localities=[
        "Морки",
        "Зеленогорск",
        "Коркатово",
        "Красный Стекловар",
        "Себеусад",
        "Семисола",
        "Шиньша",
        "Шоруньжа",
        "Алмаметьево",
        "Азъял",
    ],
)

#: Регионы сети для этой части тестов: два новых района Марий Эла + соседи.
MARI_REGIONS = {
    150: SimpleNamespace(code="mari_tureksky", name="МАРИ-ТУРЕКСКИЙ - ИНФО", kind="raion"),
    151: SimpleNamespace(code="morkinsky", name="МОРКИНСКИЙ - ИНФО", kind="raion"),
    5: SimpleNamespace(code="ur", name="УРЖУМ - ИНФО", kind="raion"),
    21: SimpleNamespace(code="kirov_obl", name="КИРОВСКАЯ ОБЛАСТЬ - ИНФО", kind="oblast"),
}


def _mari_index():
    """Индекс локалитетей сети — как в бою (``build_locality_index``)."""
    from modules.donor_triage import LocalityIndex

    index = LocalityIndex()
    for rid, region in MARI_REGIONS.items():
        index.add_region(rid, region.name)
    for locality in MARI_TUREKSKY.localities:
        index.add_locality(150, locality)
    for locality in MORKINSKY.localities:
        index.add_locality(151, locality)
    return index


def test_new_region_foreign_city_by_oblast_is_not_own():
    """У региона без главной группы город из чужой области ⇒ «не его».

    Ровно случай P270: «Зеленогорск» — город Красноярского края, а в списке
    локалитетов Моркинского есть посёлок Зеленогорск. Без сверки по области
    вердикт решался по названию, и группа проходила в пул как «свой».
    """
    place = VKPlace(
        city_id=165754220,
        title="Зеленогорск",
        raion="",
        oblast="Красноярский край",
        resolved=True,
    )
    verdict = classify_group(
        place,
        own=MORKINSKY,
        own_region_id=151,
        region_ids_by_code={r.code: rid for rid, r in MARI_REGIONS.items()},
        locality_index=_mari_index(),
        group_name="Зеленогорск",
    )
    assert verdict.verdict == VERDICT_FOREIGN
    assert verdict.evidence == "city"
    assert "Красноярский край" in verdict.district


def test_new_region_oblast_from_hierarchy_is_not_own():
    """Область нового региона приходит из иерархии — и сверка работает.

    В бою у нового региона главной группы ещё нет, значит область из VK тоже
    пуста: область приходит из ``regions.parent_region_id`` (собирает
    ``load_region_districts``). Здесь это проверено напрямую.
    """
    own = region_district(
        "morkinsky",
        "МОРКИНСКИЙ - ИНФО",
        oblast_declared="МАРИЙ ЭЛ",
        localities=MORKINSKY.localities,
    )
    place = VKPlace(
        city_id=165754220,
        title="Зеленогорск",
        raion="",
        oblast="Красноярский край",
        resolved=True,
    )
    verdict = classify_group(
        place,
        own=own,
        own_region_id=151,
        region_ids_by_code={r.code: rid for rid, r in MARI_REGIONS.items()},
        locality_index=_mari_index(),
        group_name="Зеленогорск",
    )
    assert verdict.verdict == VERDICT_FOREIGN


def test_new_region_foreign_city_without_raion_is_not_own():
    """Город чужой области без района (город-областной центр) — тоже «не его».

    «Дмитров» и «Курган» в VK не имеют района (``area`` пуст), но область
    названа — и она чужая.
    """
    place = VKPlace(
        city_id=138126508,
        title="Дмитров",
        raion="Дмитровский городской округ",
        oblast="Московская область",
        resolved=True,
    )
    verdict = classify_group(
        place,
        own=MARI_TUREKSKY,
        own_region_id=150,
        region_ids_by_code={r.code: rid for rid, r in MARI_REGIONS.items()},
        locality_index=_mari_index(),
        group_name="Садовый центр КОСОЛАПОВО || Дмитров",
    )
    assert verdict.verdict == VERDICT_FOREIGN
    assert "Московская область" in verdict.district


def test_new_region_unknown_city_stays_as_before():
    """Город неизвестен — вердикт по названию, как раньше (функция не сужена)."""
    verdict = classify_group(
        VKPlace(),
        own=MORKINSKY,
        own_region_id=151,
        region_ids_by_code={r.code: rid for rid, r in MARI_REGIONS.items()},
        locality_index=_mari_index(),
        group_name="Зеленогорск Он-лайн",
    )
    assert verdict.verdict == VERDICT_OWN
    assert verdict.evidence == "name"


def test_new_region_own_city_stays_own():
    """Город в нашей области — «свой», как раньше (сверка не сужает пул)."""
    place = VKPlace(
        city_id=194953360,
        title="Косолапово",
        raion="Мари-Турекский район",
        oblast="Республика Марий Эл",
        resolved=True,
    )
    verdict = classify_group(
        place,
        own=MARI_TUREKSKY,
        own_region_id=150,
        region_ids_by_code={r.code: rid for rid, r in MARI_REGIONS.items()},
        locality_index=_mari_index(),
        group_name="МКУК Косолаповская сельская библиотека",
    )
    assert verdict.verdict == VERDICT_OWN


def test_new_region_city_without_oblast_stays_as_before():
    """Область города неизвестна (Москва без ``region``) — правило молчит.

    «Не знаю» остаётся «не знаю»: город без области не доказывает чужесть.
    """
    place = VKPlace(
        city_id=198268419,
        title="Москва",
        raion="",
        oblast="",
        resolved=True,
    )
    verdict = classify_group(
        place,
        own=MARI_TUREKSKY,
        own_region_id=150,
        region_ids_by_code={r.code: rid for rid, r in MARI_REGIONS.items()},
        locality_index=_mari_index(),
        group_name="Православие в Хлебниково и Шереметьевском",
    )
    assert verdict.verdict == VERDICT_OWN
    assert verdict.evidence == "name"


def test_new_region_without_known_oblast_stays_as_before():
    """У региона нет и главной группы, и области — вердикт по названию, как раньше."""
    from modules.donor_triage import LocalityIndex

    index = LocalityIndex()
    index.add_region(15, "Тест-Инфо")
    index.add_locality(15, "Хлебниково")

    own = region_district("test", "Тест-Инфо", localities=["Хлебниково"])
    verdict = classify_group(
        VKPlace(city_id=139586244, title="Долгопрудный", raion="", oblast="Московская область"),
        own=own,
        own_region_id=15,
        region_ids_by_code={"test": 15},
        locality_index=index,
        group_name="Барахолка Новые Водники Хлебниково Долгопрудный",
    )
    assert verdict.verdict == VERDICT_OWN


def test_new_region_multi_district_group_is_not_foreign():
    """Многорайонная группа у нового региона — «не знаю», а не «чужая» (P236).

    Правило многорайонного донора не снимается: «Мари-Турек и Уржум» честно
    охватывает два района, и вердикт по одному городу ничего о ней не значит.
    """
    place = VKPlace(
        city_id=14188,
        title="Подосиновец",
        raion="Подосиновский район",
        oblast="Кировская область",
        resolved=True,
    )
    verdict = classify_group(
        place,
        own=MARI_TUREKSKY,
        own_region_id=150,
        region_ids_by_code={r.code: rid for rid, r in MARI_REGIONS.items()},
        locality_index=_mari_index(),
        group_name="Мари-Турек и Уржум",
        district_markers=district_marker_index(MARI_REGIONS, _mari_index()),
    )
    assert verdict.verdict == VERDICT_UNKNOWN
    assert "многорайонная" in verdict.reason


def test_region_with_main_group_keeps_city_verdict():
    """У региона с главной группой сверка по городу работает как раньше."""
    foreign = VKPlace(
        city_id=1139453,
        title="Стрелка",
        raion="Вадский район",
        oblast="Нижегородская область",
        resolved=True,
    )
    verdict = classify_group(foreign, own=OPARINO, own_region_id=50)
    assert verdict.verdict == VERDICT_FOREIGN
    assert verdict.evidence == "city"

    own_place = VKPlace(
        city_id=10684,
        title="Опарино",
        raion="Опаринский район",
        oblast="Кировская область",
        resolved=True,
    )
    assert classify_group(own_place, own=OPARINO, own_region_id=50).verdict == VERDICT_OWN


# ---------------------------------------------------------------------------
# Общий ключ локалитета: «Турек» уезжает в «свой» в чужом районе (P271)
# ---------------------------------------------------------------------------

#: Сеть порции Марий Эл: «Турек» делит ключ `туре` с «Русский Турек» (``ur``),
#: а «Мари-Турек» и «Мариец» — наши места, названы целиком.
P271_REGIONS = {
    150: SimpleNamespace(code="mari_tureksky", name="МАРИ-ТУРЕКСКИЙ - ИНФО", kind="raion"),
    5: SimpleNamespace(code="ur", name="УРЖУМ - ИНФО", kind="raion"),
    148: SimpleNamespace(code="mari_el_obl", name="МАРИЙ ЭЛ - ИНФО", kind="oblast"),
}


def _p271_index():
    """Индекс сети, где «Турек» — общий ключ (миграция 120 + Уржум).

    Тип региона («район»/«область») передаётся, когда индекс его умеет: на
    старой ревизии тест должен падать **по сути** (вердикт «свой» вместо
    «не знаю»), а не из-за сигнатуры.
    """
    from modules.donor_triage import LocalityIndex

    index = LocalityIndex()
    for rid, region in P271_REGIONS.items():
        try:
            index.add_region(rid, region.name, region.kind)
        except TypeError:
            index.add_region(rid, region.name)
    for locality in MARI_TUREKSKY.localities:
        index.add_locality(150, locality)
    index.add_locality(5, "Русский Турек")
    return index


def _p271_verdict(group_name: str):
    """Вердикт группы в пуле mari_tureksky (город группы неизвестен)."""
    index = _p271_index()
    return classify_group(
        VKPlace(),
        own=MARI_TUREKSKY,
        own_region_id=150,
        region_ids_by_code={r.code: rid for rid, r in P271_REGIONS.items()},
        locality_index=index,
        group_name=group_name,
        district_markers=district_marker_index(P271_REGIONS, index),
    )


def test_shared_key_turek_is_not_own():
    """«Турек» — общий ключ: не «свой», а «не знаю» (P271).

    «Турек» не называет ни одного из двух мест целиком: наше — «Мари-Турек»,
    чужое — «Русский Турек» (``ur``). Раньше путь по локалитетам отдавал «свой»
    по одному лишь совпадению ключа `туре`.
    """
    verdict = _p271_verdict("Турек")
    assert verdict.verdict == VERDICT_UNKNOWN
    assert verdict.is_own is False


def test_shared_key_russian_turek_is_not_own():
    """«Русский Турек» в пуле mari_tureksky — тоже «не знаю» (P271)."""
    verdict = _p271_verdict("Русский Турек")
    assert verdict.verdict == VERDICT_UNKNOWN
    assert verdict.is_own is False


def test_our_own_place_named_wholly_stays_own():
    """«Мари-Турек» — наше место целиком: вердикт «свой» остаётся."""
    verdict = _p271_verdict("Мари-Турек")
    assert verdict.verdict == VERDICT_OWN
    assert verdict.evidence == "name"


def test_our_own_locality_stays_own():
    """«Мариец» — наш НП: вердикт «свой» остаётся.

    Ключ `мари` общий с областью «Марий Эл» (``mari_el_obl``), но область —
    не «чужой район»: место «Мариец» называет только наш район.
    """
    verdict = _p271_verdict("Мариец")
    assert verdict.verdict == VERDICT_OWN
    assert verdict.evidence == "name"


def test_unknown_locality_stays_unknown():
    """Локалитет неизвестен — поведение прежнее: «не знаю», функция не сужена."""
    verdict = _p271_verdict("Какая-то группа без места")
    assert verdict.verdict == VERDICT_UNKNOWN
    assert verdict.is_unknown is True


def test_oblast_same_survives_naming_variants():
    from modules.region_locality import oblast_same

    assert oblast_same("Республика Марий Эл", "МАРИЙ ЭЛ") is True
    assert oblast_same("Республика Татарстан", "ТАТАРСТАН") is True
    assert oblast_same("Кировская область", "КИРОВСКАЯ ОБЛАСТЬ") is True
    assert oblast_same("Курганская область", "МАРИЙ ЭЛ") is False
    assert oblast_same("Московская область", "Республика Марий Эл") is False
    assert oblast_same("", "МАРИЙ ЭЛ") is False
    assert oblast_same("МАРИЙ ЭЛ", "") is False


def test_declared_oblast_taken_from_region_hierarchy():
    """Область региона — по иерархии (``parent_region_id`` → область).

    У нового региона главной группы нет, а область в базе уже есть: это
    единственный источник «нашей области», который работает до создания
    группы.
    """
    from modules.region_locality import _declared_oblast

    regions = {
        148: SimpleNamespace(
            code="mari_el_obl", name="МАРИЙ ЭЛ - ИНФО", kind="oblast", parent_region_id=None
        ),
        150: SimpleNamespace(
            code="mari_tureksky",
            name="МАРИ-ТУРЕКСКИЙ - ИНФО",
            kind="raion",
            parent_region_id=148,
        ),
        21: SimpleNamespace(
            code="kirov_obl", name="КИРОВСКАЯ ОБЛАСТЬ - ИНФО", kind="oblast", parent_region_id=None
        ),
        1: SimpleNamespace(code="mi", name="МАЛМЫЖ - ИНФО", kind="raion", parent_region_id=21),
        15: SimpleNamespace(code="test", name="Тест-Инфо", kind="raion", parent_region_id=None),
    }
    assert _declared_oblast(regions, regions[150]) == "МАРИЙ ЭЛ"
    assert _declared_oblast(regions, regions[1]) == "КИРОВСКАЯ ОБЛАСТЬ"
    # Область — сама себе родитель.
    assert _declared_oblast(regions, regions[148]) == "МАРИЙ ЭЛ"
    # Родителя нет → область неизвестна, и правило молчит.
    assert _declared_oblast(regions, regions[15]) == ""


# ---------------------------------------------------------------------------
# П272: город без района, но с известной областью (промт КАРМАНА #417)
# ---------------------------------------------------------------------------

#: Регион с главной группой: «наш район» известен, и наша область известна.
#: Ровно случай P272 — у региона с главной группой сверка по области тоже
#: должна работать, а не только у региона без главной группы (починка P270).
KUKMOR = region_district(
    "kukmor",
    "КУКМОР - ИНФО",
    raion="Кукморский район",
    oblast="Республика Татарстан",
    localities=["Кукмор"],
)

#: Соседи по сети — нужны, чтобы «наш район назван ровно один» отличалось от
#: «назван наш и чужой» (многорайонная группа, P236).
P272_REGIONS = {
    60: SimpleNamespace(code="kukmor", name="КУКМОР - ИНФО", kind="raion"),
    5: SimpleNamespace(code="ur", name="УРЖУМ - ИНФО", kind="raion"),
    21: SimpleNamespace(code="kirov_obl", name="КИРОВСКАЯ ОБЛАСТЬ - ИНФО", kind="oblast"),
}
P272_IDS_BY_CODE = {r.code: rid for rid, r in P272_REGIONS.items()}


def _p272_index():
    """Индекс локалитетов: наш район известен, и есть чужой сосед."""
    from modules.donor_triage import LocalityIndex

    index = LocalityIndex()
    index.add_region(60, "КУКМОР - ИНФО")
    index.add_region(5, "УРЖУМ - ИНФО")
    index.add_locality(60, "Кукмор")
    return index


def test_city_without_raion_from_foreign_oblast_is_not_own():
    """Город без района, но из чужой области ⇒ не «свой» (P272).

    Ровно случай из записи P272: «ПОЗИТИВНЫЕ ПОЛЯНЫ Вятские Поляны Кукмор» в
    пуле ``kukmor». Город — Вятские Поляны (Кировская область), а наш район —
    Кукморский район (Республика Татарстан). Раньше блок сверки пропускался
    целиком (``VKPlace.known`` = «resolved and raion», а района у Вятских Полян
    нет), и вердикт решал **название** группы: «свой».
    """
    place = VKPlace(
        city_id=165754220,
        title="Вятские Поляны",
        raion="",
        oblast="Кировская область",
        resolved=True,
    )
    verdict = classify_group(
        place,
        own=KUKMOR,
        own_region_id=60,
        region_ids_by_code=P272_IDS_BY_CODE,
        locality_index=_p272_index(),
        group_name="ПОЗИТИВНЫЕ ПОЛЯНЫ Вятские Поляны Кукмор",
        district_markers=district_marker_index(P272_REGIONS, _p272_index()),
    )
    assert verdict.verdict == VERDICT_FOREIGN
    assert verdict.evidence == "city"
    assert "Кировская область" in verdict.district


def test_oblast_check_works_for_region_with_main_group():
    """Сверка по области работает и у региона с главной группой (P272).

    «Наш район» у ``kukmor`` известен (Кукморский район) — значит, старая
    ветка P270 («нашего района нет») сюда не доходила вовсе. Теперь доходит.
    """
    place = VKPlace(
        city_id=165754220,
        title="Казань",
        raion="",
        oblast="Республика Татарстан",
        resolved=True,
    )
    verdict = classify_group(
        place,
        own=KUKMOR,
        own_region_id=60,
        region_ids_by_code=P272_IDS_BY_CODE,
        locality_index=_p272_index(),
        group_name="Чужое название",
    )
    # Город в нашей области ⇒ сверка молчит, дальше решает имя.
    assert verdict.verdict == VERDICT_UNKNOWN


def test_city_in_our_oblast_stays_as_before():
    """Город в нашей области ⇒ как раньше: вердикт по названию.

    Сверка по области — не отказ: область совпала, значит, дальше решает
    название группы (функция не сужена).
    """
    place = VKPlace(
        city_id=165754220,
        title="Казань",
        raion="",
        oblast="Республика Татарстан",
        resolved=True,
    )
    verdict = classify_group(
        place,
        own=KUKMOR,
        own_region_id=60,
        region_ids_by_code=P272_IDS_BY_CODE,
        locality_index=_p272_index(),
        group_name="Кукмор",
    )
    assert verdict.verdict == VERDICT_OWN
    assert verdict.evidence == "name"


def test_city_with_our_raion_stays_own():
    """Город с нашим районом ⇒ «свой», как раньше (порядок правил прежний).

    Сверка по области — шаг ПОСЛЕ сверки по району: наш район совпал ⇒ «свой».
    """
    place = VKPlace(
        city_id=165754220,
        title="Кукмор",
        raion="Кукморский район",
        oblast="Республика Татарстан",
        resolved=True,
    )
    verdict = classify_group(
        place,
        own=KUKMOR,
        own_region_id=60,
        region_ids_by_code=P272_IDS_BY_CODE,
        locality_index=_p272_index(),
        group_name="Кукмор - Инфо",
    )
    assert verdict.verdict == VERDICT_OWN
    assert verdict.evidence == "city"


def test_unknown_city_stays_as_before_for_region_with_main_group():
    """Город неизвестен ⇒ как раньше: «свой» по названию (функция не сужена)."""
    verdict = classify_group(
        VKPlace(),
        own=KUKMOR,
        own_region_id=60,
        region_ids_by_code=P272_IDS_BY_CODE,
        locality_index=_p272_index(),
        group_name="Кукмор",
    )
    assert verdict.verdict == VERDICT_OWN
    assert verdict.evidence == "name"


def test_city_without_oblast_stays_as_before():
    """Область города неизвестна (Москва без ``region``) ⇒ правило молчит.

    «Не знаю» остаётся «не знаю»: город без области не доказывает чужесть.
    """
    place = VKPlace(
        city_id=198268419,
        title="Москва",
        raion="",
        oblast="",
        resolved=True,
    )
    verdict = classify_group(
        place,
        own=KUKMOR,
        own_region_id=60,
        region_ids_by_code=P272_IDS_BY_CODE,
        locality_index=_p272_index(),
        group_name="Кукмор",
    )
    assert verdict.verdict == VERDICT_OWN
    assert verdict.evidence == "name"


def test_multi_district_group_with_foreign_city_is_not_foreign():
    """Многорайонная группа ⇒ «не знаю», а не «чужая» (P236 не снят).

    Название называет и наш район, и чужой; вердикт по одному городу ничего
    о такой группе не значит — решение за человеком.
    """
    place = VKPlace(
        city_id=165754220,
        title="Казань",
        raion="",
        oblast="Республика Башкортостан",
        resolved=True,
    )
    verdict = classify_group(
        place,
        own=KUKMOR,
        own_region_id=60,
        region_ids_by_code=P272_IDS_BY_CODE,
        locality_index=_p272_index(),
        group_name="Все свои. Кукмор + Уржум",
        district_markers=district_marker_index(P272_REGIONS, _p272_index()),
    )
    assert verdict.verdict == VERDICT_UNKNOWN
    assert "многорайонная" in verdict.reason


def test_place_known_and_known_are_different():
    """«Место известно» и «район известно» — разные вещи (P272).

    У города-областного центра район в VK не привязан: ``known`` ложно, хотя
    место (и область) известно. Если бы это свойство означало и «место
    известно», блок сверки пропускался бы целиком — и дыра была бы на месте.
    """
    place = VKPlace(
        city_id=165754220,
        title="Казань",
        raion="",
        oblast="Республика Татарстан",
        resolved=True,
    )
    assert place.known is False
    assert place.place_known is True

    with_raion = VKPlace(
        city_id=165754220,
        title="Кукмор",
        raion="Кукморский район",
        oblast="Республика Татарстан",
        resolved=True,
    )
    assert with_raion.known is True
    assert with_raion.place_known is True

    unknown = VKPlace()
    assert unknown.known is False
    assert unknown.place_known is False
