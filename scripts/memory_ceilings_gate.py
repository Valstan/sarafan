#!/usr/bin/env python3
"""Гейт потолков служебных файлов памяти проекта (мандат brain 2026-11-30, D-265).

**Зачем.** Решение владельца от 30.11: «у нас в принципе пока безлимит по токенам,
можем тратить сколько угодно. И если примешь решение какое-то то и всем другим
проектам его разошли чтобы тоже приняли у себя такие изменения с размерами
служебных файлов памяти». Мозг прислал цифры и mandate: потолки поднять **и
держать сторожем**.

**Почему сторож, а не просто число в документе.** Потолок, который никто не
проверяет, — не потолок, а пожелание: файл растёт, пока кто-то не посмотрит.
Ровно так уже вышло с индексом PENDING (запись в индексе снова стала отчётом —
проверку на это ввели отдельным правилом `MAX_TITLE_BYTES` в
[`scripts/pending_gate.py`](pending_gate.py)).

**Что проверяет.**

| Файл | Потолок | Что это |
|---|---|---|
| `docs/SESSION_HANDOFF.md` | **16 КБ** | стикер: handoff — про нитку, а не журнал |
| `docs/SESSION_HANDOFF.md` | **64 КБ** | страховка «файл стал журналом» (цифра мозга) |
| `docs/pending/CLOSED.md` | **300 КБ** | журнал закрытого (наш аналог `COMPLETED.md`) |

Потолок **живого индекса** PENDING (100 КБ) держит **другой** сторож —
[`scripts/pending_gate.py`](pending_gate.py): у каждого файла свой хозяин, иначе
одно правило будет жить в двух местах с разными числами.

**Про границы гейта.**

* «Не смог посмотреть» ≠ «сошлось»: если файла нет — код 2 и сообщение, а не
  тихий ноль (G375 — сеть безопасности должна различать «нечего сказать» и
  «не смог сказать»).
* 16 КБ — не «бюджет», а граница формы: файл больше 16 КБ уже не стикер, и
  читатель начинает прокручивать его вместо чтения. Поэтому при переполнении
  сообщение говорит, **куда переносить** (PENDING, ADR, `git log`), а не
  «уменьшите файл».

Запуск:

    python scripts/memory_ceilings_gate.py             # молча, exit 0 — всё в потолке
    python scripts/memory_ceilings_gate.py --verbose   # печатает счёт даже когда цело
    python scripts/memory_ceilings_gate.py --root DIR  # ad-hoc проверка другого дерева

Коды возврата: 0 — в потолке; 1 — потолок превышен (гейт сработал); 2 — не смог
посмотреть (файла нет).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, NamedTuple, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]

#: Потолок стикера: handoff — про нитку, а не журнал.
HANDOFF_STICKER_MAX_BYTES = 16 * 1024

#: Страховка «файл стал журналом» — цифра мозга из мандата 30.11.
HANDOFF_HARD_MAX_BYTES = 64 * 1024

#: Журнал закрытого (аналог `COMPLETED.md` мозга) — растёт медленно, но растёт.
CLOSED_MAX_BYTES = 300 * 1024


class Limit(NamedTuple):
    """Один проверяемый файл: путь, потолок и что делать при переполнении."""

    rel: str
    max_bytes: int
    overflow_hint: str
    #: ``True`` — потолок формы (стикер), ``False`` — потолок-страховка.
    is_form_limit: bool = False


LIMITS: Tuple[Limit, ...] = (
    Limit(
        "docs/SESSION_HANDOFF.md",
        HANDOFF_STICKER_MAX_BYTES,
        "перенеси содержимое в docs/PENDING_FOLLOWUPS.md, docs/adr/ или git log — "
        "handoff остаётся стикером",
        is_form_limit=True,
    ),
    Limit(
        "docs/SESSION_HANDOFF.md",
        HANDOFF_HARD_MAX_BYTES,
        "файл стал журналом — перенеси в docs/PENDING_FOLLOWUPS.md и docs/adr/",
    ),
    Limit(
        "docs/pending/CLOSED.md",
        CLOSED_MAX_BYTES,
        "журнал закрытого вырос — часть записей переезжает в git log",
    ),
)


class Result(NamedTuple):
    """Итог проверки: превышения, непроверенные файлы и сводка по размерам."""

    problems: List[str]
    missing: List[str]
    summary: List[str]


def check_limits(root: Path) -> Result:
    """Проверить потолки.

    **Нарушение и «не смог посмотреть» — разные вещи.** Отсутствующий файл не
    нарушает потолок: про него нельзя сказать ничего, и это не «всё в потолке».
    Поэтому такие случаи возвращаются отдельно, и гейт на них отвечает кодом 2,
    а не «красным» кодом 1.
    """
    problems: List[str] = []
    missing: List[str] = []
    summary: List[str] = []
    for limit in LIMITS:
        path = root / limit.rel
        if not path.is_file():
            missing.append(
                f"{limit.rel}: файла нет — проверить потолок {limit.max_bytes} Б нечего"
            )
            continue
        size = path.stat().st_size
        summary.append(f"{limit.rel}: {size} Б из {limit.max_bytes} Б")
        if size > limit.max_bytes:
            kind = "стикер вырос" if limit.is_form_limit else "потолок превышен"
            problems.append(
                f"{limit.rel}: {kind} — {size} Б > {limit.max_bytes} Б; {limit.overflow_hint}"
            )
    return Result(problems, missing, summary)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="гейт потолков файлов памяти (D-265)")
    parser.add_argument(
        "--root",
        default=str(ROOT),
        help="корень репозитория (по умолчанию — репозиторий этого скрипта)",
    )
    parser.add_argument("--verbose", action="store_true", help="печатать счёт и при успехе")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"memory-ceilings-gate: не нашёл корень {root}", file=sys.stderr)
        return 2

    result = check_limits(root)

    if result.missing:
        print(
            "memory-ceilings-gate: часть файлов памяти не посмотрена — "
            "проверить их потолки нечем",
            file=sys.stderr,
        )
        for line in result.missing:
            print(f"  - {line}", file=sys.stderr)
        return 2

    if result.problems:
        print(
            "memory-ceilings-gate: служебные файлы памяти не в потолке",
            file=sys.stderr,
        )
        for line in result.problems:
            print(f"  - {line}", file=sys.stderr)
        print(
            "\nПотолки: handoff — стикер 16 КБ (страховка 64 КБ), "
            "закрытые записи — 300 КБ.",
            file=sys.stderr,
        )
        return 1

    if args.verbose:
        print(f"memory-ceilings-gate: потолков {len(LIMITS)}, всё в потолке")
        for line in result.summary:
            print(f"  {line}")
    return 0


if __name__ == "__main__":
    # Гейт обязан падать громко: молчаливый exit 0 здесь означал бы «сошлось» там,
    # где на деле не удалось посмотреть.
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(
            f"memory-ceilings-gate: не смог отработать ({type(exc).__name__}: {exc})",
            file=sys.stderr,
        )
        sys.exit(2)
