"""Тесты правила «донор — только свой район» (Первый Малмыжский, 01.01.2027)."""

from __future__ import annotations

from modules.classifier.zerne import engine
from modules.classifier.zerne.corpus import LabeledPost, apply_donor_local_rules
from modules.classifier.zerne.sortpost import FeatureSpace
from modules.donor_local_only import (
    extra_localities,
    filter_posts_by_donor_rule,
    is_local_post,
    rule_for_owner,
)

OWNER = "86517261"


def test_rule_exists_for_malmyzh_donor_only():
    rule = rule_for_owner(OWNER)
    assert rule is not None
    assert rule["region"] == "mi"
    assert rule["district"] == "Малмыжский район"
    assert rule_for_owner("-86517261") is rule
    assert rule_for_owner("12345") is None


def test_local_posts_pass():
    texts = [
        "В Малмыже открыли новый фельдшерский пункт",
        "19 декабря соревнования прошли в Калинино",
        "В селе Савали прошёл праздник",
        "В Тат-Верх-Гоньбе прошло занятие",
        "Село Аджим и деревня Арык стали призёрами конкурса",
        "В Малмыжском округе прошла стратегическая сессия",
    ]
    for text in texts:
        assert is_local_post(text, OWNER)[0], text


def test_nonlocal_posts_are_filtered():
    texts = [
        "Более миллиона россиян заболели гриппом",
        "В Кирове показали обновлённых матрёшек",
        "Кировская область получит дополнительные поставки топлива",
        "В селе Вонданка Даровского округа слепили снежных коз",
        "Село Лопьял: родина Васнецова",
    ]
    for text in texts:
        assert not is_local_post(text, OWNER)[0], text


def test_ordinary_words_and_other_places_do_not_count_as_local():
    """«тарифы», «в ходе», «гарантии», Марс-планета, Калининград — не топонимы района."""
    texts = [
        "Выгодные тарифы на электроэнергию для жителей",
        "В ходе рейдов составили протоколы",
        "Гарантии поддержки семей участников СВО",
        "Парад планет: Юпитер, Марс и Венера",
        "В Калининграде прошёл фестиваль",
        "На полный курс вакцинации хватит двух тысяч доз",
        "Косолапые медведи впали в спячку",
    ]
    for text in texts:
        assert not is_local_post(text, OWNER)[0], text


def test_local_institutions_are_local():
    texts = [
        "Сегодня в МКОУ СОШ №2 прошла информационная встреча",
        "В Старотушкинском доме культуры прошёл мастер-класс",
        "В центральной библиотеке прошла интерактивная игра",
        "Проживающие дома-интерната приняли участие в празднике",
        "Поздравляем выпускницу МКОУ СОШ им. В.Г. Асапова",
    ]
    for text in texts:
        assert is_local_post(text, OWNER)[0], text


def test_other_owner_is_not_restricted():
    assert is_local_post("В Кирове показали матрёшек", "999") == (True, [])


def test_empty_text_is_fail_open():
    assert is_local_post("   ", OWNER)[0] is True


def test_filter_posts_by_donor_rule():
    posts = [
        {"owner_id": -86517261, "id": 1, "text": "Более миллиона россиян заболели"},
        {"owner_id": -86517261, "id": 2, "text": "В Малмыже открыли новый пункт"},
        {"owner_id": -100, "id": 3, "text": "В Кирове новости"},
        {"owner_id": -86517261, "id": 4, "text": ""},
    ]
    kept, dropped = filter_posts_by_donor_rule(posts)
    assert dropped == ["86517261_1"]
    assert [p["id"] for p in kept] == [2, 3, 4]


def test_extra_localities_include_district_villages():
    localities = extra_localities("mi")
    assert "Савали" in localities
    assert "Удмурт Китяк" in localities
    assert "Тат-Верх-Гоньба" in localities
    # Неоднозначные слова не отдаём как топонимы признаков.
    assert "Марс" not in localities
    assert "Южный" not in localities


class _FakeNet:
    def assess(self, text, context=None):
        return {"action": "publish", "theme": "новости", "confidence": 0.9}


def test_engine_forces_delete_for_donor_nonlocal():
    run = engine.verdicts_from_net(
        [{"lip": f"{OWNER}_1", "text": "В Кирове показали матрёшек", "region_code": "mi"}],
        "mi",
        _FakeNet(),
    )
    verdict = run["verdicts"][0]
    assert verdict.normalized_action() == "delete"
    assert verdict.theme == "мусор"
    assert "правило донора" in verdict.reasoning


def test_engine_keeps_model_verdict_for_local_post():
    run = engine.verdicts_from_net(
        [{"lip": f"{OWNER}_2", "text": "В Малмыже открыли пункт", "region_code": "mi"}],
        "mi",
        _FakeNet(),
    )
    assert run["verdicts"][0].normalized_action() == "publish"


def test_training_labels_follow_rule():
    posts = [
        LabeledPost(
            lip=f"{OWNER}_1", text="В Кирове показали матрёшек", action="publish", theme="новости"
        ),
        LabeledPost(
            lip=f"{OWNER}_2", text="В Малмыже открыли пункт", action="publish", theme="новости"
        ),
    ]
    out = apply_donor_local_rules(posts)
    assert out[0].action == "delete"
    assert out[0].theme == "мусор"
    assert out[0].source == "rule"
    assert out[1].action == "publish"


def test_training_keeps_operator_correction():
    post = LabeledPost(
        lip=f"{OWNER}_1",
        text="В Кирове показали матрёшек",
        action="publish",
        theme="новости",
        source="operator",
    )
    out = apply_donor_local_rules([post])
    assert out[0].action == "publish"


def test_sortpost_features_see_rule_result():
    space = FeatureSpace(
        1 << 14,
        owners={OWNER: ["mi", "novost", "Первый Малмыжский"]},
        regions={"mi": {"name": "МАЛМЫЖ - ИНФО", "kind": "raion", "localities": ["Малмыж"]}},
    )
    local = space.features("В Малмыже открыли пункт", {"region": "mi", "owner": OWNER})
    nonlocal_ = space.features("В Кирове показали матрёшек", {"region": "mi", "owner": OWNER})
    assert local != nonlocal_
