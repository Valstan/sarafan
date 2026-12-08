"""Правила ролей («грабли»): накопление, потолок, архив, подмешивание в промпт.

**Что проверяем.** Четыре свойства, на которых держится замысел:

1. **Дедуп по причине.** Один и тот же отказ не плодит строки — он повышает
   счётчик «встреч». Без этого 11 000 отказов одного вида дали бы 11 000 правил
   и забили бы промпт.
2. **Потолок активных правил.** Лишние правила **вытесняются в архив** с
   пометкой даты, а не пропадают молча и не висят в промпте вечно.
3. **Архив читаем и возвращаем.** Старое правило не «сгорает»: оно лежит в
   архиве, его можно вернуть в активные.
4. **Агент подхватывает правила.** Блок правил роли попадает в системный
   промпт ровно один раз (идемпотентно) и не трогает промпт роли без правил.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from modules import agent_rules  # noqa: E402


@pytest.fixture()
def learned_dir(tmp_path, monkeypatch):
    """Изолированный каталог выученного слоя (чтобы не трогать прод)."""
    target = tmp_path / "learned"
    monkeypatch.setenv("SARAFAN_AGENT_LEARNED_RULES_DIR", str(target))
    return target


# ───────────── накопление ─────────────


def test_record_failure_creates_entry(learned_dir):
    entry = agent_rules.record_failure("headless", "exec_failed", "boom")
    assert entry is not None
    assert entry["reason"] == "exec_failed"
    assert entry["hits"] == 1
    assert agent_rules.load_learned("headless")


def test_same_reason_bumps_counter_not_count(learned_dir):
    agent_rules.record_failure("headless", "exec_failed", "boom")
    entry = agent_rules.record_failure("headless", "exec_failed", "boom again")
    entries = agent_rules.load_learned("headless")
    assert len(entries) == 1, "один отказ — одно правило"
    assert entry["hits"] == 2
    assert "boom again" in entries[0]["detail"]


def test_different_reasons_are_separate_entries(learned_dir):
    agent_rules.record_failure("headless", "exec_failed", "a")
    agent_rules.record_failure("headless", "timeout", "b")
    assert len(agent_rules.load_learned("headless")) == 2


def test_entry_carries_advice(learned_dir):
    entry = agent_rules.record_failure("headless", "timeout", "took too long")
    assert "обход" in str(entry["detail"]), "правило говорит, что делать дальше"


# ───────────── потолок и архив ─────────────


def test_limit_evicts_oldest_to_archive(learned_dir):
    for i in range(agent_rules.MAX_ACTIVE_RULES + 3):
        agent_rules.record_failure("conveyor", "fail_%02d" % i, "d%d" % i)
    state = agent_rules.role_state("conveyor")
    assert state["active"] == agent_rules.MAX_ACTIVE_RULES
    assert state["archived"] >= 3, "вытесненное ушло в архив, а не пропало"


def test_archived_rule_is_readable(learned_dir):
    for i in range(agent_rules.MAX_ACTIVE_RULES + 2):
        agent_rules.record_failure("conveyor", "fail_%02d" % i, "d%d" % i)
    reasons = set()
    for path in agent_rules.archive_dir("conveyor").glob("*.md"):
        for entry in agent_rules.parse_entries(agent_rules.read_text(path)):
            reasons.add(entry["reason"])
    assert "fail_00" in reasons, "вытесненное правило лежит в архиве и читается"


def test_restore_from_archive_keeps_limit(learned_dir):
    for i in range(agent_rules.MAX_ACTIVE_RULES + 2):
        agent_rules.record_failure("conveyor", "fail_%02d" % i, "d%d" % i)
    assert agent_rules.restore_rule("conveyor", "fail_00") is True
    state = agent_rules.role_state("conveyor")
    assert state["active"] <= agent_rules.MAX_ACTIVE_RULES


def test_restore_unknown_reason_returns_false(learned_dir):
    assert agent_rules.restore_rule("conveyor", "нет-такого") is False


# ───────────── подмешивание в промпт ─────────────


def test_prompt_gets_role_rules(learned_dir):
    system = agent_rules.apply_to_prompt("БАЗА", "headless")
    assert "Правила роли" in system
    assert system.startswith("БАЗА")


def test_prompt_injection_is_idempotent(learned_dir):
    once = agent_rules.apply_to_prompt("БАЗА", "headless")
    twice = agent_rules.apply_to_prompt(once, "headless")
    assert once == twice, "правила подмешаны ровно один раз"


def test_prompt_untouched_for_role_without_rules(learned_dir):
    assert agent_rules.apply_to_prompt("БАЗА", "no_such_role") == "БАЗА"


def test_prompt_untouched_for_empty_role(learned_dir):
    assert agent_rules.apply_to_prompt("БАЗА", "") == "БАЗА"


def test_learned_rules_appear_in_prompt(learned_dir):
    agent_rules.record_failure("headless", "exec_failed", "упало вот так")
    block = agent_rules.render_for_prompt("headless")
    assert "уже падало" in block
    assert "упало вот так" in block


def test_prompt_respects_char_limit(learned_dir):
    long_role = "headless"
    agent_rules.record_failure(long_role, "exec_failed", "x" * 500)
    block = agent_rules.render_for_prompt(long_role, max_chars=200)
    assert len(block) <= 200


# ───────────── роли ─────────────


def test_all_roles_have_base_files():
    # Проверяем ВСЕ роли, включая разовые: имя файла — это нормализованная
    # роль ('parity-smoke' -> 'parity_smoke.md'). Ошибка в имени (файл
    # 'parity-smoke.md' вместо 'parity_smoke.md') молча оставляла роль без
    # канона — проверили на бою 08.12.2026.
    missing = [role for role in agent_rules.ALL_ROLES if not agent_rules.base_path(role).exists()]
    assert not missing, "у постоянных ролей есть свой файл правил: %s" % missing


def test_seven_permanent_roles():
    assert len(agent_rules.PERMANENT_ROLES) == 7
