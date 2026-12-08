#!/usr/bin/env python3
"""Файлы правил («грабли») по ролям: посмотреть, добавить, вернуть из архива.

**Что это.** У каждой роли движка свой файл правил: что с ней уже случалось и
как это обходить в следующий раз. Базовый слой (``rules/agents/<роль>.md``) —
tracked, его пишет человек. Выученный слой — untracked на проде, его пишет
движок сам, когда роль видит отказ.

**Схема накопления.** Правила копятся, но не раздуваются:

- дедуп по причине — та же причина повышает счётчик «встреч», а не плодит
  строки;
- потолок активных правил (``MAX_ACTIVE_RULES``) — лишние **вытесняются в
  архив** с пометкой даты, а не пропадают;
- потолок символов в промпте — блок правил обрезается, факт обрезки пишется
  в лог.

**Команды:**

    python scripts/agent_rules.py list                      # состояние по всем ролям
    python scripts/agent_rules.py show headless             # что агент увидит в промпте
    python scripts/agent_rules.py record headless --reason timeout --detail "..."
    python scripts/agent_rules.py restore headless --reason timeout
    python scripts/agent_rules.py archive headless          # что лежит в архиве

**Запуск на проде** (venv, из корня репозитория):

    .\\venv\\Scripts\\python.exe scripts\\agent_rules.py list
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from modules import agent_rules  # noqa: E402


def _cmd_list(args: argparse.Namespace) -> int:
    states = agent_rules.all_roles_state()
    if not states:
        print("ролей нет")
        return 0
    print("%-20s %-7s %-7s %-7s %s" % ("роль", "база", "актив", "архив", "причины"))
    for state in states:
        print(
            "%-20s %-7s %-7s %-7s %s"
            % (
                state["role"],
                "да" if state["base_exists"] else "нет",
                state["active"],
                state["archived"],
                ", ".join(state["reasons"])[:70],
            )
        )
    print("\nпотолок активных правил на роль: %s" % agent_rules.MAX_ACTIVE_RULES)
    print("потолок блока правил в промпте: %s символов" % agent_rules.MAX_RULES_CHARS)
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    role = agent_rules.normalize_role(args.role)
    text = agent_rules.render_for_prompt(role)
    if not text:
        print("у роли «%s» правил нет (файл: %s)" % (role, agent_rules.base_path(role)))
        return 1
    print(text)
    return 0


def _cmd_record(args: argparse.Namespace) -> int:
    role = agent_rules.normalize_role(args.role)
    entry = agent_rules.record_failure(role, args.reason, args.detail or "")
    if entry is None:
        print("нечего записывать")
        return 1
    print("записано в %s:" % agent_rules.learned_path(role))
    print("  %s" % agent_rules.render_entry(entry))
    return 0


def _cmd_restore(args: argparse.Namespace) -> int:
    role = agent_rules.normalize_role(args.role)
    if agent_rules.restore_rule(role, args.reason):
        print("правило «%s» возвращено в активные" % args.reason)
        return 0
    print("не найдено правило «%s» в архиве роли «%s»" % (args.reason, role))
    return 1


def _cmd_archive(args: argparse.Namespace) -> int:
    role = agent_rules.normalize_role(args.role)
    adir = agent_rules.archive_dir(role)
    if not adir.exists():
        print("архив роли «%s» пуст" % role)
        return 0
    for path in sorted(adir.glob("*.md")):
        print("== %s" % path.name)
        for entry in agent_rules.parse_entries(agent_rules.read_text(path)):
            print("   %s" % entry.get("text"))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Файлы правил («грабли») по ролям")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="состояние правил по всем ролям")
    p_list.set_defaults(func=_cmd_list)

    p_show = sub.add_parser("show", help="блок правил роли для промпта")
    p_show.add_argument("role")
    p_show.set_defaults(func=_cmd_show)

    p_rec = sub.add_parser("record", help="записать отказ в правила роли")
    p_rec.add_argument("role")
    p_rec.add_argument("--reason", required=True, help="причина отказа")
    p_rec.add_argument("--detail", default="", help="подробность отказа")
    p_rec.set_defaults(func=_cmd_record)

    p_res = sub.add_parser("restore", help="вернуть правило из архива")
    p_res.add_argument("role")
    p_res.add_argument("--reason", required=True)
    p_res.set_defaults(func=_cmd_restore)

    p_arc = sub.add_parser("archive", help="показать архив правил роли")
    p_arc.add_argument("role")
    p_arc.set_defaults(func=_cmd_archive)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
