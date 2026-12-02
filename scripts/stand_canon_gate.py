#!/usr/bin/env python3
"""Гейт живого контура: в памятках выкатки не должно остаться команд удалённого VPS.

**Зачем.** После переезда (26.11) боевой контур — локальная Windows-машина
владельца, а боевого VPS больше нет: бокс удалён 30.11, его технический домен
не резолвится. Канон при этом продолжал описывать выкатку на тот бокс
(``systemctl`` по SSH-алиасу, корень ``~/SETKA``), и это стоило ходов: агент,
выполняющий релиз по памятке, упирался в несуществующий сервер, а читатель
канона принимал несуществующий прод за факт.

**Что делает.** Сканирует **живые памятки, по которым выкатку выполняют
прямо сейчас**, и ищет следы удалённого контура:

* ``systemctl`` — юнитов systemd на этой машине нет, есть задачи планировщика;
* ``~/SETKA`` (и ``/home/valstan/SETKA``) — корень деплоя на VPS;
* ``ssh … sarafan`` — выкатка по SSH на удалённый бокс;
* ``git pull`` в той же строке, что и ``ssh`` — код тянется с VPS, а не с origin.

Плюс **проверка полноты**: в памятках обязаны остаться факты живого контура
(порты 5433 / 6379 / 8000, логи в ``logs/``, скрипты ``infra/windows/``,
команды выкатки по шагам). Чёрный список без белого ловит только «остатки
старого», но не ловит и обратный откат — «вычеркнули живой контур, оставив
пустоту».

**Чего гейт НЕ трогает (и почему).**

* ``docs/REMOTE_ACCESS.md`` и раздел «Прод-доступ — только SSH» в
  ``AGENTS.md`` — это правило для **будущего** прода (SSH-доступ к боевому
  серверу). Правило остаётся в силе, и его текст не переписывается; гейт
  про него молчит намеренно.
* Исторические записи (``docs/pending/``, ``docs/adr/``, ``mailbox/``,
  ``docs/SESSION_HANDOFF.md``) — они описывают то, что было.
* Остальные файлы репозитория — список ниже не про «всё про прод», а про
  конкретные памятки выкатки. Прочие мемочки с остатками старого контура
  перечислены в теле записи P252.

Запуск:

    python scripts/stand_canon_gate.py             # молча, exit 0 — расхождений нет
    python scripts/stand_canon_gate.py --verbose   # печатает счёт даже когда всё цело
    python scripts/stand_canon_gate.py --files docs/OPERATIONS.md   # ад-hoc проверка

Коды возврата: 0 — расхождений нет; 1 — расхождение (гейт сработал);
2 — не смог посмотреть (файла нет, каталог не читается). «Не смог посмотреть»
≠ «сошлось» — молчаливый exit 0 там, где проверки не было, означал бы
«канон чист», а это неправда.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Iterable, List, NamedTuple, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]

#: Живые памятки, по которым выкатку выполняют прямо сейчас.
#:
#: ``start.md`` и ``check.md`` добавлены 03.12: обе памятки вели probe прод-бокса
#: по SSH-алиасу ``sarafan`` и systemctl, то есть вели в никуда — бокс удалён
#: 30.11. Стартовая процедура — первое, что читает агент, и «прод не отвечает»
#: из неё читалось как «прод сломан», а не «прод описан неверно».
DEFAULT_SCOPE: Tuple[str, ...] = (
    ".claude/commands/reliz.md",
    ".claude/commands/close_session.md",
    ".claude/commands/start.md",
    ".claude/commands/check.md",
    "docs/OPERATIONS.md",
    "docs/START_HERE.md",
)

#: Файлы, которые гейт осознанно НЕ проверяет, и причина каждого.
EXEMPT: Tuple[Tuple[str, str], ...] = (
    (
        "docs/REMOTE_ACCESS.md",
        "правило «прод только по SSH» — для будущего прода; текст не переписывается",
    ),
    (
        "AGENTS.md",
        "раздел «Прод-доступ — только SSH» живёт там же и по той же причине",
    ),
    (
        "docs/pending/, docs/adr/, mailbox/, docs/SESSION_HANDOFF.md",
        "исторические записи — они описывают то, что было",
    ),
)


class Rule(NamedTuple):
    """Одно запрещённое правило: как искать и что это значит."""

    name: str
    pattern: str
    why: str

    def compiled(self) -> "re.Pattern[str]":
        return re.compile(self.pattern)


#: Следы удалённого контура в живой памятке.
FORBIDDEN: Tuple[Rule, ...] = (
    Rule(
        "systemd-unit",
        r"\bsystemctl\b",
        "юнитов systemd на этой машине нет: задачи планировщика Windows "
        "(infra/windows/register-scheduled-tasks.ps1)",
    ),
    Rule(
        "vps-deploy-root",
        r"(?:~|/home/valstan)/SETKA\b",
        "корень деплоя на VPS; боевой корень здесь — рабочая копия репозитория",
    ),
    Rule(
        "ssh-to-vps",
        r"\bssh\s+(?:-[^\s]+\s+)*sarafan\b",
        "выкатка по SSH на удалённый бокс; бокс удалён 30.11",
    ),
    Rule(
        "git-pull-over-ssh",
        r"\bgit\s+pull\b[^\n]*\bssh\b|\bssh\b[^\n]*\bgit\s+pull\b",
        "код тянется с удалённого бокса, а не из origin в рабочую копию",
    ),
)

#: Обязательные следы живого контура. Пустой файл или вырезанный раздел
#: проходят чёрный список — белый список это ловит.
REQUIRED: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    (
        ".claude/commands/reliz.md",
        (
            "git pull",
            "applied_migrations",
            "stop-unit.ps1",
            "127.0.0.1:8000/api/health/full",
            "local_status.py",
            "minimax_renew_check.py",
        ),
    ),
    (
        "docs/OPERATIONS.md",
        ("5433", "6379", "8000", "logs/", "infra/windows", "Get-ScheduledTask"),
    ),
    (
        "docs/START_HERE.md",
        ("5433", "6379", "8000", "infra/windows"),
    ),
    (
        ".claude/commands/start.md",
        (
            "127.0.0.1:8000",
            "Get-ScheduledTask",
            "local-stand.env",
            "scripts/local_status.py",
        ),
    ),
    (
        ".claude/commands/check.md",
        (
            "127.0.0.1:8000",
            "Get-ScheduledTask",
            "local-stand.env",
            "scripts/local_status.py",
        ),
    ),
)

#: Порядок шагов выкатки: код → миграции → перезапуск → health → замер.
#: Проверяется по первому вхождению маркера в файле: порядок в релизной
#: памятке — часть контракта, а не оформление.
STEP_ORDER: Tuple[Tuple[str, str], ...] = (
    ("код (git pull)", "git pull"),
    ("миграции (applied_migrations)", "applied_migrations"),
    ("перезапуск (stop-unit.ps1)", "stop-unit.ps1"),
    ("health (/api/health/full)", "/api/health/full"),
    ("замер (local_status.py)", "local_status.py"),
)

#: Файлы, где порядок шагов — контракт. В остальных документах разделы идут
#: по своему смыслу, и требовать от них того же порядка — не гейт, а придирка.
STEP_ORDER_FILES = (".claude/commands/reliz.md",)


def scan_text(rel: str, text: str) -> List[str]:
    """Нарушения в одном файле: список строк «строка N: правило — почему»."""
    problems: List[str] = []
    for rule in FORBIDDEN:
        for match in rule.compiled().finditer(text):
            line_no = text.count("\n", 0, match.start()) + 1
            excerpt = text.splitlines()[line_no - 1].strip()
            if len(excerpt) > 90:
                excerpt = excerpt[:87] + "…"
            problems.append(f"{rel}:{line_no}: {rule.name} — {rule.why}\n    {excerpt}")
    return problems


def check_required(rel: str, text: str) -> List[str]:
    """Отсутствующие обязательные следы живого контура."""
    problems: List[str] = []
    # Разделитель пути на Windows — обратный слэш, и в памятках он смешан с
    # прямым: «infra/windows/stop-unit.ps1» и «infra\windows\stop-unit.ps1» —
    # один и тот же файл. Сравниваем по нормализованному виду.
    normalized = text.replace("\\", "/")
    for needle in dict(REQUIRED).get(rel, ()):
        if needle.replace("\\", "/") not in normalized:
            problems.append(
                f"{rel}: нет обязательного следа живого контура: «{needle}» — "
                "памятка описывает не тот контур (или вырезана)"
            )
    return problems


def check_step_order(rel: str, text: str) -> List[str]:
    """Порядок шагов выкатки: код → миграции → перезапуск → health → замер.

    Проверяется только для **релизной памятки**: там порядок — контракт
    (сначала код, потом миграции, потом перезапуск, потом health, потом замер).
    В общих документах разделы идут по своему смыслу, и требовать от них
    того же порядка — не гейт, а придирка.
    """
    if rel not in STEP_ORDER_FILES:
        return []
    positions: List[Tuple[str, int]] = []
    for label, needle in STEP_ORDER:
        idx = text.find(needle)
        if idx < 0:
            continue
        positions.append((label, idx))
    problems: List[str] = []
    for (label_a, pos_a), (label_b, pos_b) in zip(positions, positions[1:]):
        if pos_a > pos_b:
            problems.append(f"{rel}: порядок шагов нарушен — «{label_a}» идёт после «{label_b}»")
    return problems


def check_files(paths: Iterable[Path], labels: Sequence[str]) -> List[str]:
    """Проверить файлы: запрещённые строки, обязательные следы, порядок шагов."""
    problems: List[str] = []
    for path, label in zip(paths, labels):
        if not path.is_file():
            problems.append(f"{label}: файла нет — проверить нечего")
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        problems.extend(scan_text(label, text))
        problems.extend(check_required(label, text))
        problems.extend(check_step_order(label, text))
    return problems


def resolve_scope(root: Path, files: Sequence[str]) -> List[Tuple[Path, str]]:
    """Пары (путь, относительное имя) для проверки."""
    out: List[Tuple[Path, str]] = []
    for rel in files:
        out.append((root / rel, rel))
    return out


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="гейт живого контура (P252)")
    parser.add_argument(
        "--root",
        default=str(ROOT),
        help="корень репозитория (по умолчанию — репозиторий этого скрипта)",
    )
    parser.add_argument(
        "--files",
        nargs="*",
        default=None,
        help="свой список файлов вместо боевого (для ад-hoc проверки)",
    )
    parser.add_argument("--verbose", action="store_true", help="печатает счёт даже когда всё цело")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"stand-canon-gate: не нашёл корень {root}", file=sys.stderr)
        return 2

    labels = list(args.files) if args.files else list(DEFAULT_SCOPE)
    scope = resolve_scope(root, labels)

    missing = [rel for path, rel in scope if not path.is_file()]
    if missing:
        print(
            "stand-canon-gate: не нашёл файлы проверки: " + ", ".join(missing),
            file=sys.stderr,
        )
        return 2

    problems = check_files([path for path, _ in scope], labels)

    if problems:
        print(
            "stand-canon-gate: в памятках выкатки остались следы удалённого контура",
            file=sys.stderr,
        )
        for line in problems:
            print(f"  - {line}", file=sys.stderr)
        print(
            "\nБоевой контур — локальная машина владельца: задачи планировщика "
            "(infra/windows/), порты 5433 / 6379 / 8000, логи в logs/.",
            file=sys.stderr,
        )
        return 1

    if args.verbose:
        print(
            f"stand-canon-gate: файлов {len(scope)}, запрещённых правил {len(FORBIDDEN)}, "
            "следы живого контура на месте, порядок шагов соблюдён"
        )
    return 0


if __name__ == "__main__":
    # Гейт обязан падать громко: молчаливый exit 0 здесь означал бы «сошлось»
    # там, где на деле не удалось посмотреть.
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(
            f"stand-canon-gate: не смог отработать ({type(exc).__name__}: {exc})", file=sys.stderr
        )
        sys.exit(2)
