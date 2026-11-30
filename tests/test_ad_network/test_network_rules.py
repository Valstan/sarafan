"""Тесты файла правил разбора сети (rules/ad_network.md + выученный слой)."""

from __future__ import annotations

from pathlib import Path

from modules.ad_network import rules as rules_mod


def test_base_rules_file_exists_and_declares_outcomes():
    """Базовые правила лежат в репозитории и называют все исходы."""
    base = rules_mod.load_base_rules()
    assert base, "rules/ad_network.md пуст или не читается"
    for outcome in ("ad_request", "trash", "regular", "hold"):
        assert outcome in base, f"исход {outcome} не описан в файле правил"


def test_base_rules_mention_network_threshold_and_ban():
    """Порог сети и правило бана записаны явно, а не подразумеваются."""
    base = rules_mod.load_base_rules()
    assert "Порог сети" in base
    assert "животн" in base.lower()
    assert "мебел" in base.lower() or "диван" in base.lower()
    assert "неделю" in base.lower() or "неделя" in base.lower()
    assert "сообщество" in base.lower()


def test_parse_learned_rules_reads_status_and_id():
    text = (
        "# Заголовок\n"
        "1. [proposed] (id=7) Первое правило\n"
        "2. [approved] (id=8) Второе правило\n"
        "3. [rejected] (id=9) Третье правило\n"
        "просто строка без маркера\n"
    )
    parsed = rules_mod.parse_learned_rules(text)
    assert [p["status"] for p in parsed] == ["proposed", "approved", "rejected"]
    assert parsed[0]["rule_id"] == 7
    assert parsed[1]["text"] == "Второе правило"


def test_only_approved_learned_rules_go_to_prompt():
    """Предложенное правило в промпт не идёт (машина предлагает, человек решает)."""
    learned = rules_mod.parse_learned_rules(
        "1. [proposed] (id=1) Черновик\n2. [approved] (id=2) Утверждённое\n"
    )
    rendered = rules_mod.render_approved_learned(learned)
    assert "Утверждённое" in rendered
    assert "Черновик" not in rendered


def test_effective_rules_are_capped():
    """Потолок склейки тот же, что у конвейера: файл правил не раздувает промпт."""
    assert rules_mod.MAX_RULES_CHARS == 8000
    base = "а" * 9000
    effective = rules_mod.render_effective_rules(base=base, learned=[])
    assert len(effective) <= rules_mod.MAX_RULES_CHARS


def test_append_and_set_learned_status(tmp_path: Path):
    """Правило попадает в файл со статусом [proposed] и переводится в [approved]."""
    path = tmp_path / "learned.md"
    idx = rules_mod.append_learned_rule("Правило про кошек", rule_id=42, path=path)
    assert idx == 1
    body = path.read_text(encoding="utf-8")
    assert "[proposed]" in body
    assert "Правило про кошек" in body

    assert rules_mod.set_learned_status(42, rules_mod.STATUS_APPROVED, path=path) is True
    body = path.read_text(encoding="utf-8")
    assert "[approved]" in body
    assert "[proposed]" not in body

    parsed = rules_mod.parse_learned_rules(body)
    assert parsed[0]["status"] == "approved"
    assert parsed[0]["rule_id"] == 42


def test_set_learned_status_unknown_id_is_noop(tmp_path: Path):
    path = tmp_path / "learned.md"
    rules_mod.append_learned_rule("Правило", rule_id=1, path=path)
    before = path.read_text(encoding="utf-8")
    assert rules_mod.set_learned_status(999, rules_mod.STATUS_APPROVED, path=path) is False
    assert path.read_text(encoding="utf-8") == before


def test_learned_rules_state_counts_by_status(tmp_path: Path):
    path = tmp_path / "learned.md"
    rules_mod.append_learned_rule("А", rule_id=1, path=path)
    rules_mod.append_learned_rule("Б", rule_id=2, path=path)
    rules_mod.set_learned_status(1, rules_mod.STATUS_APPROVED, path=path)
    state = rules_mod.learned_rules_state(path)
    assert state["proposed"] == 1
    assert state["approved"] == 1


def test_rules_version_changes_with_base():
    """Отпечаток правил меняется, когда меняется файл: вердикт помнит контекст."""
    assert rules_mod.rules_version("а") != rules_mod.rules_version("б")
    assert rules_mod.rules_version("а") == rules_mod.rules_version("а")
