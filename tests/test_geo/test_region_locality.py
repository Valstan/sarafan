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
