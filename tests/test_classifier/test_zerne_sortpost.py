"""Тесты Зерно-СортПост (ZernoSP): softmax, контекст, переучиваемая тема."""

from __future__ import annotations

from pathlib import Path

import pytest

from modules.classifier.zerne.net import HEAD_ACTION, HEAD_THEME
from modules.classifier.zerne.sortpost import FeatureSpace, ZernoSP

OWNERS = {
    "100": ["mi", "school", "Малмыжская школа №1"],
    "200": ["ur", "novost", "Уржум Информ"],
}
REGIONS = {
    "mi": {"name": "МАЛМЫЖ - ИНФО", "kind": "raion", "localities": ["Малмыж", "Калинино"]},
    "ur": {"name": "УРЖУМ - ИНФО", "kind": "raion", "localities": ["Уржум"]},
}

PUBLISH_TEXT = "В Малмыже открыли новый фельдшерский пункт, врач принимает с девяти до семнадцати"
DELETE_TEXT = "Продам аэрогриль, всего 4500 рублей, звоните, привезу по городу"
CONTEXT_MI = {"region": "mi", "owner": "100"}
CONTEXT_UR = {"region": "ur", "owner": "200"}


@pytest.fixture
def net() -> ZernoSP:
    model = ZernoSP(buckets=1 << 14, owners=OWNERS, regions=REGIONS)
    for name in ("publish", "delete", "hold"):
        model.add_class(HEAD_ACTION, name)
    for name in ("новости", "объявления"):
        model.add_class(HEAD_THEME, name)
    for _ in range(30):
        model.train_example(PUBLISH_TEXT, "publish", "новости", context=CONTEXT_MI)
        model.train_example(DELETE_TEXT, "delete", "", context=CONTEXT_UR)
    return model


def test_assess_agrees_with_decide(net: ZernoSP):
    """Подсказка для ленты повторяет решение и даёт уверенность."""
    decision = net.decide(PUBLISH_TEXT, CONTEXT_MI)
    suggestion = net.assess(PUBLISH_TEXT, CONTEXT_MI)
    assert suggestion["action"] == decision.action
    assert suggestion["theme"] == decision.theme
    assert 0.0 <= suggestion["confidence"] <= 1.0


def test_zerne_sort_key_puts_disagreement_first():
    from modules.classifier.service import _zerne_sort_key

    unsure = {"zerne": {"disagrees": True, "confidence": 0.2}}
    confident = {"zerne": {"disagrees": False, "confidence": 0.95}}
    missing = {}
    assert sorted([missing, confident, unsure], key=_zerne_sort_key) == [
        unsure,
        confident,
        missing,
    ]


def test_sortpost_learns_action_and_theme(net: ZernoSP):
    decision = net.decide(PUBLISH_TEXT, CONTEXT_MI)
    assert decision.action == "publish"
    assert decision.theme == "новости"
    assert decision.confident
    assert net.decide(DELETE_TEXT, CONTEXT_UR).action == "delete"


def test_context_changes_features(net: ZernoSP):
    own = net.feature_counts(PUBLISH_TEXT, CONTEXT_MI)
    other = net.feature_counts(PUBLISH_TEXT, CONTEXT_UR)
    assert own != other, "район и сообщество обязаны попадать в признаки"


def test_owner_metadata_is_used(net: ZernoSP):
    space = FeatureSpace(1 << 14, owners=OWNERS, regions=REGIONS)
    features = space.features(PUBLISH_TEXT, {"region": "mi", "owner": "100"})
    assert features, "пост с известным сообществом должен давать признаки"
    # Название сообщества («школа») и район должны давать отдельные признаки.
    assert space.features(PUBLISH_TEXT, {"region": "mi", "owner": "999"}) != features


def test_round_trip_keeps_metadata_and_decision(net: ZernoSP, tmp_path: Path):
    target = net.save(tmp_path / "zernosp.zrn")
    loaded = ZernoSP.load(target)
    assert loaded is not None
    assert loaded.space.owners == net.space.owners
    assert loaded.space.regions == net.space.regions
    assert loaded.decide(PUBLISH_TEXT, CONTEXT_MI).action == "publish"
    assert loaded.decide(DELETE_TEXT, CONTEXT_UR).action == "delete"


def test_theme_retrain_keeps_action_head(net: ZernoSP):
    before = [bytes(w) for w in net.heads[HEAD_ACTION].weights]
    samples = [
        (PUBLISH_TEXT, "новости", CONTEXT_MI),
        (DELETE_TEXT, "объявления", CONTEXT_UR),
    ]
    report = net.retrain_themes(samples, epochs=2, themes=["новости"])
    assert report["themes"] == ["новости"]
    assert "объявления" not in net.heads[HEAD_THEME].classes
    after = [bytes(w) for w in net.heads[HEAD_ACTION].weights]
    assert before == after, "переучивание тем не должно трогать голову действия"


def test_add_theme_learns_new_class(net: ZernoSP):
    text = "В Малмыже открылась новая модельная библиотека, ждём читателей"
    net.add_theme("культура", [(text, CONTEXT_MI)], epochs=20)
    assert "культура" in net.heads[HEAD_THEME].classes
    assert net.decide(text, CONTEXT_MI).theme == "культура"


def test_online_observe_on_float_model_uses_small_step(net: ZernoSP):
    """Онлайн-шаг на float-весах не должен масштабироваться на 1000 (int16)."""
    head = net.heads[HEAD_ACTION]
    features = net.feature_counts(PUBLISH_TEXT, CONTEXT_MI)
    bucket = next(iter(features))
    index = head.classes.index("publish")
    before = head.weights[index][bucket]
    head.observe(index, features, weight=1.0)
    after = head.weights[index][bucket]
    assert abs(after - before) < 10.0


def test_hook_learns_sortpost_with_context(net: ZernoSP, tmp_path: Path, monkeypatch):
    from modules.classifier.zerne.hook import learn_from_verdicts

    monkeypatch.setenv("ZERNE_LEARN_ENABLED", "1")
    monkeypatch.setenv("ZERNE_ONLINE_LEARN_ENABLED", "1")
    target = net.save(tmp_path / "zernosp.zrn")
    # Учимся на примере, где сеть ошибается: правильный ответ она не переучивает.
    report = learn_from_verdicts(
        [(DELETE_TEXT, "publish", "новости", CONTEXT_UR)],
        path=target,
    )
    assert report is not None and report["learned"] == 1
    loaded = ZernoSP.load(target)
    assert loaded is not None
    assert loaded.stats.get("online_learns") == 1


def test_hook_skips_correct_prediction(net: ZernoSP, tmp_path: Path, monkeypatch):
    """Линейная голова не переучивается на то, что уже угадала."""
    from modules.classifier.zerne.hook import learn_from_verdicts

    monkeypatch.setenv("ZERNE_LEARN_ENABLED", "1")
    monkeypatch.setenv("ZERNE_ONLINE_LEARN_ENABLED", "1")
    target = net.save(tmp_path / "zernosp.zrn")
    report = learn_from_verdicts(
        [(PUBLISH_TEXT, "publish", "новости", CONTEXT_MI)],
        path=target,
    )
    assert report is None
    loaded = ZernoSP.load(target)
    assert not loaded.stats.get("online_learns")


def test_online_learning_rate_is_small_and_configurable(monkeypatch):
    from modules.classifier.zerne import hook

    monkeypatch.delenv("ZERNE_ONLINE_LR", raising=False)
    assert hook._online_learning_rate() == hook.ONLINE_LEARNING_RATE
    assert hook.ONLINE_LEARNING_RATE <= 0.01
    monkeypatch.setenv("ZERNE_ONLINE_LR", "0.005")
    assert hook._online_learning_rate() == 0.005
    monkeypatch.setenv("ZERNE_ONLINE_LR", "abc")
    assert hook._online_learning_rate() == hook.ONLINE_LEARNING_RATE


def test_hook_reaction_accepts_context(net: ZernoSP, tmp_path: Path, monkeypatch):
    from modules.classifier.zerne.hook import learn_from_reaction

    monkeypatch.setenv("ZERNE_LEARN_ENABLED", "1")
    target = net.save(tmp_path / "zernosp.zrn")
    report = learn_from_reaction(
        text=DELETE_TEXT,
        verdict_type="action",
        outcome="correct",
        operator_value="publish",
        context=CONTEXT_UR,
        path=target,
    )
    assert report is not None


def test_evaluate_baseline_scores_old_model_on_same_holdout(net: ZernoSP, tmp_path: Path):
    from modules.classifier.zerne.corpus import LabeledPost
    from scripts.zerne_train import evaluate_baseline

    target = net.save(tmp_path / "base.zrn")
    posts = [
        LabeledPost(
            lip="100_1",
            text=PUBLISH_TEXT,
            action="publish",
            theme="новости",
            region_code="mi",
        ),
        LabeledPost(lip="200_1", text=DELETE_TEXT, action="delete", region_code="ur"),
    ]
    report = evaluate_baseline(target, posts)
    assert report["action"]["total"] == 2
    assert report["action"]["accuracy_all"] == 1.0
