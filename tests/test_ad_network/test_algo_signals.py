"""Тесты сигналов алгоритмического разбора (modules/ad_network/algo_signals.py).

**Что здесь проверяется.** Сигналы живут в файле, а не в коде: редакционное
решение владельца не должно требовать выкатки. Отсюда три свойства, которые
держат работу живой при любом состоянии файла:

1. файла нет ⇒ сигналов нет (судья не выносит вердикт, предложка ждёт);
2. файл переехал ⇒ берётся репозиторный, а не «пустые правила»;
3. одна битая регулярка отключает **свой** шаблон, а не весь набор.
"""

from __future__ import annotations

import json

from modules.ad_network import algo_signals as signals_mod
from modules.ad_network import rules as rules_mod


def _write_signals(tmp_path, payload):
    path = tmp_path / signals_mod.SIGNALS_FILE
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_repository_signal_file_loads():
    """Файл сигналов в репозитории читается и даёт рабочий набор."""
    signal_set = signals_mod.load_signal_set()
    assert signal_set is not None
    assert signal_set.signals
    assert signal_set.version
    assert signal_set.thresholds.get("ad_request")


def test_missing_file_means_no_signals(tmp_path):
    """Нет файла — нет сигналов: судья без них не выносит вердикт вовсе."""
    assert signals_mod.load_signal_set(tmp_path / "нет-такого.json") is None


def test_broken_pattern_disables_only_itself(tmp_path):
    """Опечатка в одном шаблоне не обнуляет весь набор сигналов."""
    path = _write_signals(
        tmp_path,
        {
            "signals": [
                {
                    "id": "trash.broken",
                    "outcome": "trash",
                    "weight": 3,
                    "patterns": ["(незакрытая скобка"],
                },
                {
                    "id": "trash.working",
                    "outcome": "trash",
                    "weight": 3,
                    "patterns": ["привет"],
                },
            ]
        },
    )
    signal_set = signals_mod.load_signal_set(path)
    assert signal_set is not None
    broken = signal_set.by_id("trash.broken")
    working = signal_set.by_id("trash.working")
    assert broken is not None and broken.broken == 1
    assert working is not None and working.broken == 0
    assert working.compiled


def test_unreadable_override_falls_back_to_repository_file(tmp_path, monkeypatch):
    """Файл переехал — работа не встаёт: берётся репозиторный набор."""
    monkeypatch.setenv(signals_mod.ENV_SIGNALS_PATH, str(tmp_path / "переехал.json"))
    signal_set = signals_mod.load_signal_set()
    assert signal_set is not None
    assert signal_set.signals


def test_place_stem_ignores_ending():
    """«Кумёны» и «по Кумёну» — одно место."""
    assert signals_mod.place_stem("Кумёны") == signals_mod.place_stem("Кумёну")


def test_own_place_is_compared_by_stem():
    """Сравнение по основе: «Кумёны» и «Кумёну» — одно место."""
    own = ["Кумёны", "Слободской"]
    assert signals_mod.is_own_place("Кумёну", own) is True
    assert signals_mod.is_own_place("Слободской", own) is True
    assert signals_mod.is_own_place("Киров", ["Киров"]) is True
    # «Кирово-Чепецк» — не «Киров»: основа длиннее, совпадения быть не должно.
    assert signals_mod.is_own_place("Кирово-Чепецк", ["Киров"]) is False


def test_apply_overrides_changes_weight_and_version():
    """Выученное правило меняет вес сигнала — и отпечаток набора тоже."""
    signal_set = signals_mod.load_signal_set()
    assert signal_set is not None
    before = signal_set.version
    applied = signals_mod.apply_overrides(signal_set, [{"signal": "trash.greeting", "weight": 1}])
    changed = applied.by_id("trash.greeting")
    assert changed is not None
    assert changed.weight == 1
    assert applied.version != before


def test_apply_overrides_ignores_unknown_signal():
    """Правило про несуществующий сигнал не должно ломать набор."""
    signal_set = signals_mod.load_signal_set()
    assert signal_set is not None
    applied = signals_mod.apply_overrides(signal_set, [{"signal": "нет.такого", "weight": 0}])
    assert applied.version == signal_set.version


def test_apply_overrides_keeps_place_grounds():
    """⚠️ Регресс: основания названий мест должны пережить пересборку набора.

    Без них замолкает сопоставитель «наше место» — и пост о нашем районе
    молча уходит в мусор с первого же принятого правила веса.
    """
    signal_set = signals_mod.load_signal_set()
    assert signal_set is not None
    assert signal_set.address_stems

    applied = signals_mod.apply_overrides(signal_set, [{"signal": "trash.greeting", "weight": 1}])
    assert applied.address_stems == signal_set.address_stems
    own = {
        m.signal.id
        for m in signals_mod.match_signals("Поздравляем жителей Слободского района!", applied)
    }
    assert "regular.own_place" in own


def test_match_signals_finds_empty_text_and_foreign_place():
    """Спец-матчеры: «нет ни букв» и «объявление из чужого места»."""
    signal_set = signals_mod.load_signal_set()
    assert signal_set is not None
    only_emoji = {m.signal.id for m in signals_mod.match_signals("🔥🔥🔥", signal_set)}
    assert "trash.no_text" in only_emoji
    foreign = {
        m.signal.id for m in signals_mod.match_signals("Продам из Кирова резину", signal_set)
    }
    assert "trash.foreign_place" in foreign


def test_match_signals_finds_our_own_place():
    """Упоминание нашего места — признак обычного поста."""
    signal_set = signals_mod.load_signal_set()
    assert signal_set is not None
    own = {
        m.signal.id
        for m in signals_mod.match_signals("Поздравляем жителей Слободского района!", signal_set)
    }
    assert "regular.own_place" in own


def test_parse_algo_overrides_reads_only_approved_rules():
    """Машина предлагает, человек решает: черновик веса не меняет."""
    rules = [
        {"status": "proposed", "text": "[algo] signal=trash.greeting weight=1 reason=черновик"},
        {"status": "approved", "text": "[algo] signal=trash.greeting weight=2 reason=устал ловить"},
        {"status": "approved", "text": "обычное текстовое правило для нейросети"},
    ]
    overrides = rules_mod.parse_algo_overrides(rules)
    assert overrides == [{"signal": "trash.greeting", "weight": 2, "reason": "устал ловить"}]


def test_parse_algo_overrides_skips_broken_rules():
    """Опечатка в правиле не должна ронять разбор."""
    rules = [
        {"status": "approved", "text": "[algo] weight=2 reason=без сигнала"},
        {"status": "approved", "text": "[algo] signal=trash.greeting weight=много reason=не число"},
        {"status": "approved", "text": "[algo] signal=trash.greeting weight=1 reason=норма"},
    ]
    overrides = rules_mod.parse_algo_overrides(rules)
    assert overrides == [{"signal": "trash.greeting", "weight": 1, "reason": "норма"}]
