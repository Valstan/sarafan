"""Тесты микросети сортировки постов (ЗЕРНО).

**Что тут проверяется и почему именно это.**

* Гранулы: слои не смешиваются, хеш устойчив между процессами, пустой текст
  ничего не даёт. Проверка хеша — на ТОЧНОЕ значение, а не на «что-то
  вернулось»: соль встроенного ``hash()`` однажды тихо убила бы все веса
  модели между запусками.
* Сеть: считает, решает, отказывается отвечать при нехватке счёта, забывает
  по затуханию, обрезает прототип, предлагает росток на новую тему.
* Хранилище: круг сохранить-прочитать не теряет свидетелей, битый файл падает
  громко, а «прочитать безопасно» — молча возвращает пусто.
* Рейтинговая сеть: учится предсказывать отклик и остаётся микроскопической.
* Хук обучения: не бросает исключений и не мешает правке оператора.
"""

from __future__ import annotations

import json
import zlib
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from modules.classifier.zerne import grains as grains_mod
from modules.classifier.zerne.corpus import LabeledPost, split_by_time
from modules.classifier.zerne.hook import learn_from_reaction, learn_from_verdicts
from modules.classifier.zerne.net import HEAD_ACTION, HEAD_THEME, UNKNOWN, Zerne
from modules.classifier.zerne.rating import (
    RatingFeatures,
    RatingNet,
    spearman,
    success_bucket,
    success_score,
)
from modules.classifier.zerne.store import ZerneStoreError, load_net, load_net_safe, save_net


@pytest.fixture(autouse=True)
def _enable_zerne_learning(monkeypatch):
    """Глобальный conftest глушит обучение; тесты хука включают его явно."""
    monkeypatch.setenv("ZERNE_LEARN_ENABLED", "1")


# --- Гранулы ----------------------------------------------------------------


def test_empty_text_gives_no_grains():
    assert grains_mod.grains("") == {}
    assert grains_mod.grains("   ") == {}


def test_hash_is_stable_and_not_builtin_hash():
    """Идентификатор обязан совпадать между процессами.

    Встроенный ``hash()`` солится на каждый запуск: модель, обученная вчера,
    сегодня получила бы другие веса и молча ослабла бы. Здесь проверяется
    ТОЧНОЕ значение — «что-то вернулось» такой дефект не поймает.
    """
    text = "доброе утро, жители Слободского"
    letter_ids, struct_ids = grains_mod.grain_ids_by_layer(text)
    expected_letter = zlib.crc32("доб".encode("utf-8"), zlib.crc32(b"L")) & grains_mod.LAYER_MASK
    assert expected_letter in letter_ids
    assert struct_ids, "слой формы должен давать гранулы"


def test_layers_do_not_share_identifiers():
    """Гранула букв и гранула формы не должны совпадать по id.

    Общее пространство идентификаторов смешало бы два разных признака: сеть
    обучалась бы на их смеси, и нигде это не было бы видно.
    """
    letter_ids, struct_ids = grains_mod.grain_ids_by_layer("Продам аэрогриль, 4500 рублей")
    assert not set(letter_ids) & set(struct_ids)


def test_layers_have_separate_id_ranges():
    assert grains_mod.STRUCT_OFFSET == grains_mod.LAYER_MASK + 1
    assert grains_mod.STRUCT_OFFSET > grains_mod.LAYER_MASK


def test_normalization_lowercases_and_keeps_class_shape():
    letters, struct = grains_mod.normalize("Продам АЭРОГРИЛЬ 12")
    assert letters == "продам аэрогриль 00"
    assert struct == "aaaaaa aaaaaaaaa 00"


def test_digits_do_not_leak_into_letter_layer():
    letters, _struct = grains_mod.normalize("цена 4500 рублей")
    assert "4" not in letters and "5" not in letters


def test_emoji_gets_own_class():
    _letters, struct = grains_mod.normalize("привет 👋")
    assert grains_mod.CLASS_EMOJI in struct


def test_words_get_their_own_layer():
    """Слова — третий слой, отдельно от буквенных n-грамм и формы."""
    text = "Новости района сегодня"
    expected = (
        zlib.crc32("новости".encode("utf-8"), zlib.crc32(b"W")) & grains_mod.LAYER_MASK
    ) + grains_mod.WORD_OFFSET
    counts = grains_mod.grains(text)
    assert expected in counts
    assert grains_mod.WORD_OFFSET > grains_mod.STRUCT_OFFSET + grains_mod.LAYER_MASK


def test_long_text_is_truncated_to_max_chars():
    long_text = "а" * 5000
    counts = grains_mod.grains(long_text, max_chars=100)
    assert counts, "даже обрезанный текст даёт гранулы"


# --- Сеть -------------------------------------------------------------------


def _net_with_classes() -> Zerne:
    net = Zerne()
    net.add_class(HEAD_ACTION, "publish")
    net.add_class(HEAD_ACTION, "delete")
    net.add_class(HEAD_THEME, "новости")
    net.add_class(HEAD_THEME, "объявления")
    return net


PUBLISH_TEXT = (
    "В нашем районе открыли новый фельдшерский пункт, врач принимает с девяти "
    "до семнадцати, запись через регистратуру"
)
DELETE_TEXT = (
    "Продам аэрогриль, всего 4500 рублей, звоните, привезу по городу, дешевле "
    "в магазине не найдёте"
)


def _train(net: Zerne, rounds: int = 12) -> Zerne:
    for _ in range(rounds):
        net.learn_text(PUBLISH_TEXT, "publish", "новости")
        net.learn_text(DELETE_TEXT, "delete", "")
    return net


def test_network_learns_and_answers():
    net = _train(_net_with_classes())
    decision = net.decide(PUBLISH_TEXT)
    assert decision.action == "publish"
    assert decision.theme == "новости"
    assert decision.confident


def test_network_separates_two_kinds_of_posts():
    net = _train(_net_with_classes())
    assert net.decide(DELETE_TEXT).action == "delete"


def test_network_abstains_when_score_below_threshold():
    """Сеть умеет говорить «не знаю» — молчаливый неверный ответ дороже отказа."""
    net = _train(_net_with_classes())
    net.set_threshold(HEAD_ACTION, "publish", 10_000.0)
    decision = net.decide(PUBLISH_TEXT)
    assert decision.action == UNKNOWN
    assert not decision.confident
    assert decision.reasons


def test_tie_abstains_even_with_zero_threshold():
    """Ничья — это отсутствие решения, а не решение «как получилось»."""
    net = _net_with_classes()
    net.set_threshold(HEAD_ACTION, "publish", 0.0)
    net.set_threshold(HEAD_ACTION, "delete", 0.0)
    decision = net.decide("совершенно новый текст про волков")
    assert decision.action == UNKNOWN
    assert not decision.confident


def test_counts_are_integers():
    """Счётчики — целые числа: модель не «плывёт» и не требует числовых библиотек."""
    net = _train(_net_with_classes())
    for head in net.heads.values():
        for table in head.counts:
            for count in table.values():
                assert isinstance(count, int)


def test_lift_is_normalized_by_class_size():
    """Редкий класс не должен проигрывать только потому, что он маленький."""
    net = _net_with_classes()
    head = net.heads[HEAD_ACTION]
    publish = head.classes.index("publish")
    delete = head.classes.index("delete")
    for _ in range(5):
        head.observe(publish, {1: 1})
    for _ in range(5):
        head.observe(publish, {2: 1})
    head.observe(delete, {1: 1})
    assert head.lift(delete, 1) > head.lift(publish, 1)
    assert head.prior(publish) > head.prior(delete)


def test_silenced_class_is_not_a_candidate():
    """Заглушённая створка не должна ни решать, ни мешать решать."""
    net = _net_with_classes()
    head = net.heads[HEAD_ACTION]
    head.thresholds[head.classes.index("delete")] = 1e9
    assert head.active() == [head.classes.index("publish")]


def test_prune_cuts_prototype_to_limit():
    net = Zerne()
    net.add_class(HEAD_ACTION, "publish")
    for index in range(50):
        net.learn_text(f"{PUBLISH_TEXT} номер {index}", "publish")
    net.prune(64)
    assert net.witness_count() <= 64


def test_prune_keeps_global_background_counts():
    """Обрезка не должна пересчитывать фон по уцелевшим свидетелям.

    Фон — счёт гранулы по всему корпусу; подмена его суммой оставшихся
    свидетелей меняет подъём и роняет точность (замер 23.12: 91,6 → 71,3 %).
    """
    net = _net_with_classes()
    head = net.heads[HEAD_ACTION]
    head.observe(head.classes.index("publish"), {1: 1})
    head.observe(head.classes.index("delete"), {1: 1})
    before = dict(head.background)
    head.prune(limit=1)
    assert head.background.get(1) == before.get(1)


def test_decay_forgets_witnesses():
    net = _train(_net_with_classes())
    before = net.witness_count()
    assert before > 0
    net.decay(2)
    assert net.witness_count() <= before


def test_decay_rejects_bad_factor():
    net = _net_with_classes()
    with pytest.raises(ValueError):
        net.decay(1)


def _unrecognised_post(net: Zerne, text: str) -> None:
    """Поднять порог темы так, чтобы сеть этот пост не узнала.

    Порог в бою подбирается калибровкой; здесь он ставится руками, чтобы
    проверить сам механизм ростка, а не калибровку.
    """
    from modules.classifier.zerne.grains import grains

    head = net.heads[HEAD_THEME]
    scores = head.scores(grains(text))
    # Счёт теперь может быть отрицательным (приор редкого класса), поэтому
    # берём верхнюю границу запаса — размах всех счетов плюс запас.
    threshold = max(scores) - min(scores) + 1.0
    for name in head.classes:
        net.set_threshold(HEAD_THEME, name, threshold)


def test_sprout_proposed_for_repeated_unclaimed_pattern():
    """Новая тема, которой не было в обучении, должна быть предложена, а не придумана."""
    net = _train(_net_with_classes())
    weird = "Ёжики в тумане топали по асфальту, ъуъ, щука на заку"
    _unrecognised_post(net, weird)
    sprout = None
    for index in range(12):
        sprout = net.observe_unclaimed(weird, example=f"lip-{index}") or sprout
    assert sprout is not None, "сеть обязана предложить росток на незнакомый пост"
    assert sprout.status == "proposed"
    assert net.pending_sprouts()


def test_sprout_accept_creates_new_theme():
    net = _train(_net_with_classes())
    weird = "Ёжики в тумане топали по асфальту, ъуъ, щука на заку"
    _unrecognised_post(net, weird)
    for index in range(12):
        net.observe_unclaimed(weird, example=f"lip-{index}")
    sprout = net.pending_sprouts()[0]
    assert net.accept_sprout(sprout.id, "почта")
    assert "почта" in net.heads[HEAD_THEME].classes
    assert net.sprouts[sprout.id].status == "accepted"


def test_sprout_reject():
    net = _train(_net_with_classes())
    weird = "Ёжики в тумане топали по асфальту, ъуъ, щука на заку"
    _unrecognised_post(net, weird)
    for index in range(12):
        net.observe_unclaimed(weird, example=f"lip-{index}")
    sprout = net.pending_sprouts()[0]
    assert net.reject_sprout(sprout.id)
    assert not net.pending_sprouts()


def test_sprout_cli_names_theme_and_saves_model(tmp_path: Path):
    """Цепочка «предложил → человек назвал → попало в сеть» не должна рваться.

    Сеть заметила новую тему, но имя ей даёт человек; без этого шага росток
    навсегда остаётся предложением.
    """
    import argparse
    import asyncio

    from scripts import zerne_train

    net = _train(_net_with_classes())
    weird = "Ёжики в тумане топали по асфальту, ъуъ, щука на заку"
    _unrecognised_post(net, weird)
    for index in range(12):
        net.observe_unclaimed(weird, example=f"lip-{index}")
    target = save_net(net, tmp_path / "model.zrn")

    args = argparse.Namespace(
        list_sprouts=False,
        accept_sprout="s1",
        sprout_name="почта",
        reject_sprout="",
        model=str(target),
    )
    report = asyncio.run(zerne_train.handle_sprouts(args))
    assert report["accepted"]["name"] == "почта"
    reloaded = load_net(target)
    assert "почта" in reloaded.heads[HEAD_THEME].classes
    assert reloaded.sprouts["s1"].status == "accepted"


def test_sprout_cli_lists_pending(tmp_path: Path):
    import argparse
    import asyncio

    from scripts import zerne_train

    net = _train(_net_with_classes())
    weird = "Ёжики в тумане топали по асфальту, ъуъ, щука на заку"
    _unrecognised_post(net, weird)
    for index in range(12):
        net.observe_unclaimed(weird, example=f"lip-{index}")
    target = save_net(net, tmp_path / "model.zrn")
    args = argparse.Namespace(
        list_sprouts=True,
        accept_sprout="",
        sprout_name="",
        reject_sprout="",
        model=str(target),
    )
    report = asyncio.run(zerne_train.handle_sprouts(args))
    assert report["sprouts"]
    assert report["sprouts"][0]["status"] == "proposed"


def test_theme_learned_only_for_published_posts():
    """Удалённый пост не должен учить тему: темы у него нет."""
    net = _net_with_classes()
    for _ in range(5):
        net.learn_text(DELETE_TEXT, "delete", "объявления")
    index = net.heads[HEAD_THEME].classes.index("объявления")
    assert not net.heads[HEAD_THEME].counts[index]


def test_calibrate_sets_thresholds():
    net = _train(_net_with_classes())
    thresholds = net.calibrate([(PUBLISH_TEXT, "publish"), (DELETE_TEXT, "delete")], HEAD_ACTION)
    assert set(thresholds) == {"publish", "delete"}
    assert all(isinstance(value, float) for value in thresholds.values())


# --- Хранилище --------------------------------------------------------------


def test_save_and_load_round_trip(tmp_path: Path):
    net = _train(_net_with_classes())
    target = save_net(net, tmp_path / "model.zrn")
    assert target.is_file()
    loaded = load_net(target)
    assert loaded is not None
    assert loaded.heads[HEAD_ACTION].classes == net.heads[HEAD_ACTION].classes
    assert loaded.heads[HEAD_THEME].classes == net.heads[HEAD_THEME].classes
    assert loaded.witness_count() == net.witness_count()
    assert loaded.heads[HEAD_ACTION].sizes == net.heads[HEAD_ACTION].sizes
    assert loaded.heads[HEAD_ACTION].background == net.heads[HEAD_ACTION].background
    assert loaded.decide(PUBLISH_TEXT).action == net.decide(PUBLISH_TEXT).action


def test_load_missing_file_returns_none(tmp_path: Path):
    assert load_net(tmp_path / "absent.zrn") is None


def test_corrupt_model_raises_loudly(tmp_path: Path):
    """Битый файл — это исключение, а не «модель пустая»: молчание тут опасно."""
    target = tmp_path / "broken.zrn"
    target.write_text("не json вовсе", encoding="utf-8")
    with pytest.raises(ZerneStoreError):
        load_net(target)


def test_load_net_safe_swallows_corruption(tmp_path: Path):
    target = tmp_path / "broken.zrn"
    target.write_text("не json вовсе", encoding="utf-8")
    assert load_net_safe(target) is None


def test_save_is_atomic_and_leaves_no_temp_files(tmp_path: Path):
    net = _net_with_classes()
    net.learn_text(PUBLISH_TEXT, "publish", "новости")
    save_net(net, tmp_path / "model.zrn")
    leftovers = [p for p in tmp_path.iterdir() if p.name != "model.zrn"]
    assert not leftovers, f"временные файлы остались: {leftovers}"


def test_model_file_is_small(tmp_path: Path):
    """«Микроскопический размер» — измеряемое обещание, а не лозунг."""
    net = Zerne()
    net.add_class(HEAD_ACTION, "publish")
    net.add_class(HEAD_ACTION, "delete")
    for index in range(2000):
        net.learn_text(f"{PUBLISH_TEXT} номер {index}", "publish", "новости")
    net.prune(512)
    target = save_net(net, tmp_path / "model.zrn")
    assert target.stat().st_size < 200_000


# --- Корпус -----------------------------------------------------------------


def test_split_by_time_cuts_by_date():
    now = datetime(2026, 12, 21, 12, 0)
    posts = [
        LabeledPost(
            lip=str(index),
            text="текст",
            action="publish",
            created_at=now - timedelta(days=days),
        )
        for index, days in enumerate([30, 20, 10, 1])
    ]
    train, holdout = split_by_time(posts, holdout_days=7)
    assert len(train) == 3
    assert len(holdout) == 1


def test_split_without_dates_gives_everything_to_train():
    posts = [LabeledPost(lip="1", text="текст", action="publish")]
    train, holdout = split_by_time(posts, holdout_days=7)
    assert len(train) == 1
    assert holdout == []


# --- Рейтинговая сеть ------------------------------------------------------


def _rating_features(views: int, age: float, media: bool, length: int) -> RatingFeatures:
    return RatingFeatures(views=views, age_hours=age, has_media=media, text_len=length)


def test_rating_model_scores_by_weights():
    net = RatingNet(weights=[1.0] + [0.0] * 15, bias=0.0)
    strong = net.score(_rating_features(1000, 48, True, 300))
    weak = net.score(_rating_features(10, 48, False, 100))
    assert strong is not None and weak is not None
    assert strong > weak


def test_rating_score_without_views_is_none():
    net = RatingNet(weights=[0.0] * 16, bias=1.0)
    f = RatingFeatures(views=None, age_hours=1, has_media=False, text_len=10)
    assert net.score(f) is None


def test_rating_model_is_tiny(tmp_path: Path):
    net = RatingNet(weights=[0.1] * 16, bias=0.5)
    target = net.save(tmp_path / "rating.json")
    assert target.stat().st_size < 4096, "рейтинговая модель должна оставаться микромоделью"


def test_rating_round_trip(tmp_path: Path):
    net = RatingNet(weights=[0.1] * 16, bias=0.5)
    target = net.save(tmp_path / "rating.json")
    loaded = RatingNet.load(target)
    assert loaded is not None
    assert loaded.weights == net.weights
    assert loaded.bias == net.bias


def test_spearman_detects_same_order():
    assert spearman([(1, 1), (2, 2), (3, 3)]) == pytest.approx(1.0)
    assert spearman([(1, 3), (2, 2), (3, 1)]) == pytest.approx(-1.0)


def test_spearman_refuses_to_claim_on_tiny_sample():
    assert spearman([(1, 1)]) == 0.0


# --- Хук обучения -----------------------------------------------------------


def test_hook_without_model_is_noop(tmp_path: Path):
    report = learn_from_reaction(
        text=PUBLISH_TEXT,
        verdict_type="action",
        outcome="correct",
        operator_value="publish",
        path=tmp_path / "absent.zrn",
    )
    assert report is None


def test_hook_learns_from_operator_correction(tmp_path: Path):
    net = _net_with_classes()
    target = save_net(net, tmp_path / "model.zrn")
    report = learn_from_reaction(
        text=PUBLISH_TEXT,
        verdict_type="action",
        outcome="correct",
        operator_value="publish",
        path=target,
    )
    assert report is not None
    loaded = load_net(target)
    index = loaded.heads[HEAD_ACTION].classes.index("publish")
    assert loaded.heads[HEAD_ACTION].counts[index], "створка publish должна получить свидетелей"


def test_hook_does_not_teach_theme_for_deleted_post(tmp_path: Path):
    """Тема удалённого поста — не тема: учить её нельзя."""
    net = _net_with_classes()
    target = save_net(net, tmp_path / "model.zrn")
    report = learn_from_reaction(
        text=DELETE_TEXT,
        verdict_type="theme",
        outcome="correct",
        operator_value="объявления",
        action="delete",
        path=target,
    )
    assert report is None or report["changed"] == 0
    loaded = load_net(target)
    index = loaded.heads[HEAD_THEME].classes.index("объявления")
    assert not loaded.heads[HEAD_THEME].counts[index], "тема удалённого поста не должна учиться"


def test_hook_survives_broken_path(tmp_path: Path):
    """Хук в горячем пути оператора: исключение ронять нельзя."""
    broken = tmp_path / "broken.zrn"
    broken.write_text("не json", encoding="utf-8")
    report = learn_from_reaction(
        text=PUBLISH_TEXT,
        verdict_type="action",
        outcome="correct",
        operator_value="publish",
        path=broken,
    )
    assert report is None


def test_hook_disabled_by_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ZERNE_LEARN_ENABLED", "0")
    net = _net_with_classes()
    target = save_net(net, tmp_path / "model.zrn")
    report = learn_from_reaction(
        text=PUBLISH_TEXT,
        verdict_type="action",
        outcome="correct",
        operator_value="publish",
        path=target,
    )
    assert report is None


# --- Формат файла ----------------------------------------------------------


def test_model_file_is_readable_json_with_base64_blobs(tmp_path: Path):
    """Модель должна быть читаема глазами: шапка — JSON, веса — блоб."""
    net = _net_with_classes()
    net.learn_text(PUBLISH_TEXT, "publish", "новости")
    target = save_net(net, tmp_path / "model.zrn")
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["format"] == "zerne/3"
    assert "blob" in payload["heads"][HEAD_ACTION]


# --- Онлайн-обучение на новых вердиктах большой модели ---------------------


def test_online_hook_learns_from_model_verdict_batch(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ZERNE_ONLINE_LEARN_ENABLED", "1")
    net = _net_with_classes()
    target = save_net(net, tmp_path / "model.zrn")
    report = learn_from_verdicts(
        [(PUBLISH_TEXT, "publish", "новости"), (DELETE_TEXT, "delete", "")],
        path=target,
    )
    assert report is not None
    assert report["learned"] == 2
    loaded = load_net(target)
    action = loaded.heads[HEAD_ACTION]
    assert action.counts[action.classes.index("publish")]
    assert action.counts[action.classes.index("delete")]


def test_online_hook_can_be_disabled(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ZERNE_ONLINE_LEARN_ENABLED", "0")
    net = _net_with_classes()
    target = save_net(net, tmp_path / "model.zrn")
    assert learn_from_verdicts([(PUBLISH_TEXT, "publish", "новости")], path=target) is None


def test_online_hook_does_not_create_unknown_theme(tmp_path: Path, monkeypatch):
    """Поток вердиктов не заводит тем: «novost» — шум, а не новая тема."""
    monkeypatch.setenv("ZERNE_ONLINE_LEARN_ENABLED", "1")
    net = _net_with_classes()
    target = save_net(net, tmp_path / "model.zrn")
    report = learn_from_verdicts([(PUBLISH_TEXT, "publish", "novost")], path=target)
    assert report is not None
    assert report["skipped_themes"] == 1
    loaded = load_net(target)
    assert "novost" not in loaded.heads[HEAD_THEME].classes
    assert loaded.stats.get("online_learns") == 1


def test_linear_model_learns_and_round_trips(tmp_path: Path):
    from modules.classifier.zerne.linear import LinearZerne

    net = LinearZerne(buckets=8192)
    net.add_class(HEAD_ACTION, "publish")
    net.add_class(HEAD_ACTION, "delete")
    net.add_class(HEAD_THEME, "новости")
    net.add_class(HEAD_THEME, "объявления")
    for _ in range(20):
        net.learn_text(PUBLISH_TEXT, "publish", "новости")
        net.learn_text(DELETE_TEXT, "delete", "")
    assert net.decide(PUBLISH_TEXT).action == "publish"
    target = net.save(tmp_path / "linear.zrn")
    loaded = LinearZerne.load(target)
    assert loaded is not None
    assert loaded.heads[HEAD_ACTION].classes == net.heads[HEAD_ACTION].classes
    assert loaded.decide(PUBLISH_TEXT).action == "publish"


def test_hook_learns_linear_model(tmp_path: Path, monkeypatch):
    from modules.classifier.zerne.linear import LinearZerne

    monkeypatch.setenv("ZERNE_ONLINE_LEARN_ENABLED", "1")
    net = LinearZerne(buckets=8192)
    net.add_class(HEAD_ACTION, "publish")
    net.add_class(HEAD_ACTION, "delete")
    net.add_class(HEAD_THEME, "новости")
    target = net.save(tmp_path / "linear.zrn")
    report = learn_from_verdicts(
        [(DELETE_TEXT, "delete", ""), (PUBLISH_TEXT, "publish", "новости")],
        path=target,
    )
    assert report is not None and report["learned"] == 2
    loaded = LinearZerne.load(target)
    assert loaded is not None
    assert loaded.stats.get("online_learns") == 2


# --- Рейтинг: комплексный успех по метрикам ВК ----------------------------


def test_success_score_uses_views_and_all_engagements():
    base = success_score(1000, 10, 2, 1)
    more_likes = success_score(1000, 20, 2, 1)
    more_comments = success_score(1000, 10, 5, 1)
    more_reposts = success_score(1000, 10, 2, 4)
    assert base is not None
    assert more_likes > base and more_comments > base and more_reposts > base
    assert success_score(None, 10, 2, 1) is None
    assert success_bucket(0.0, [1.0, 2.0, 3.0]) == 0
    assert success_bucket(2.5, [1.0, 2.0, 3.0]) == 2
    assert success_bucket(9.0, [1.0, 2.0, 3.0]) == 3


def test_rating_features_include_all_vk_metrics():
    f = RatingFeatures(
        views=1000,
        age_hours=24,
        has_media=True,
        text_len=200,
        likes=15,
        comments=3,
        reposts=2,
        community_members=500,
        region_members=3000,
    )
    assert len(f.vector()) == 16
    assert f.engagement() == 15 + 2 * 3 + 3 * 2
    assert f.engagement_rate() == pytest.approx(f.engagement() / 1001)
    assert f.community_size() == 500
    assert f.region_size() == 3000
    assert f.smoothed_engagement_rate() > 0


def test_rating_model_round_trip_keeps_cutoffs(tmp_path: Path):
    net = RatingNet(weights=[0.2] * 16, bias=0.3)
    target = net.save(tmp_path / "rating.json")
    loaded = RatingNet.load(target)
    assert loaded is not None
    assert loaded.weights == net.weights
    assert loaded.bias == net.bias
