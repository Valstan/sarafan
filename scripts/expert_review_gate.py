#!/usr/bin/env python3
"""Гейт «разбор обязателен»: правка, затрагивающая проект, обязана иметь разбор.

**Зачем.** Канон экспертов описан (`AGENTS.md` §«Система мозга проекта»,
`docs/EXPERTS.md`, `docs/INTAKE.md`): каждое задание разбирается, решение совета
и приёмка записываются в `docs/experts/<YYYY-MM-DD>-<слаг>.md`. Гейт
`scripts/brain_gate.py` проверял, что линза и реестр не разошлись с кодом, — но
**наличия самого разбора не проверял никто**.

Класс отказа отсюда — молчаливый: канон на месте, реестр на месте, всё в
pre-commit зелёное, а разборов нет с 30.11 (за 28–30.11 — пять файлов, за
01–03.12 — ни одного). Практика отстала от канона, и по факту этого не видит
никто: отсутствие разбора неотличимо от «задание ещё не начали».

**Что делает.** Смотрит изменённые файлы ветки относительно базы и, если среди
них есть хоть один, затрагивающий проект, требует разбор в `docs/experts/` —
и проверяет, что разбор действительно разбор (шапка, разделы шаблона, видимые
роли).

**Что считается разбором.** Правило — в `docs/EXPERTS.md` §8: какой файл, какие
метки ролей, какой минимум (разведчик → совет → приёмка). Гейт проверяет ровно
это правило, а не свою версию: список исключений он читает **из канона**
(`docs/EXPERTS.md`, раздел с исключениями), поэтому список исключений живёт в
одном месте и разойтись с кодом не может.

**Чего гейт НЕ трогает (и почему).**

* Правки только документации и операционные записи — исключения из канона
  (см. таблицу исключений в `docs/EXPERTS.md`): документ правит словами,
  поведение продукта не меняет, а разбор о разборе не пишется.
* Механические изменения (пробелы, пустые строки, режим файла): содержание не
  меняется — обсуждать нечего.
* Разборы, которые не относятся к текущей правке: гейт проверяет те разборы,
  что лежат в диффе этой ветки.

**Границы.** Гейт — это проверка, а не запрет работы: он говорит, чего не хватает,
и называет виновника (файлы, ради которых нужен разбор, и разбор, который не
дотягивает). Обойти его нельзя молча — красный гейт чинится, а не выключается.

Запуск:

    python scripts/expert_review_gate.py             # молча, exit 0 — разбор на месте
    python scripts/expert_review_gate.py --verbose   # печатает счёт даже когда всё цело
    python scripts/expert_review_gate.py --base main # другая база для сравнения
    python scripts/expert_review_gate.py --root DIR  # ad-hoc проверка другого дерева

Коды возврата: 0 — разбор есть и он настоящий; 1 — разбора нет или он не
дотягивает (гейт сработал); 2 — не смог посмотреть (нет базы для сравнения, нет
канона с исключениями, git не отвечает). «Не смог посмотреть» ≠ «сошлось»:
молчаливый exit 0 там, где проверки не было, означал бы «канон соблюдён», а это
неправда.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]

#: Канон, в котором живут правило и список исключений.
EXPERTS_DOC = "docs/EXPERTS.md"

#: Каталог разборов.
EXPERTS_DIR = "docs/experts"

#: Базы для сравнения ветки — по порядку. Первая существующая и есть база.
DEFAULT_BASES: Tuple[str, ...] = (
    "origin/main",
    "refs/remotes/origin/main",
    "main",
)

#: Имя файла разбора: дата + слаг латиницей.
REVIEW_NAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-[a-z0-9][a-z0-9-]*\.md$")

#: Обязательные разделы разбора (шаблон — `docs/INTAKE.md` §4).
REQUIRED_SECTIONS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("Разбор (координатор)", re.compile(r"^#{2,6}\s+.*разбор.*координатор", re.M | re.I)),
    ("План", re.compile(r"^#{2,6}\s+план\b", re.M | re.I)),
    ("Что сделал программист", re.compile(r"^#{2,6}\s+что сделал программист", re.M | re.I)),
    ("Вердикт критика", re.compile(r"^#{2,6}\s+вердикт критика", re.M | re.I)),
    ("Стенд (тестер)", re.compile(r"^#{2,6}\s+стенд", re.M | re.I)),
    ("Приёмка", re.compile(r"^#{2,6}\s+при[её]мка", re.M | re.I)),
    ("Совет", re.compile(r"^#{2,6}\s+совет\b", re.M | re.I)),
)

#: Заголовок раздела «Совет» — его тело должно быть непустым.
COUNCIL_HEADING_RE = re.compile(r"^#{2,6}\s+совет\b", re.I)

#: Роли, которые должны быть видны в разборе всегда, и слова, по которым их видно.
#: Роль видна либо меткой ``[роль]``, либо своим словом в заголовке («Вердикт
#: критика» — это критик).
REQUIRED_ROLES: Dict[str, Tuple[str, ...]] = {
    "координатор": ("координатор",),
    "критик": ("критик",),
    "тестер": ("тестер",),
}

#: Разведка обязательна на сложном маршруте (шаг 3 приёма).
SCOUT_STEMS: Tuple[str, ...] = ("разведчик", "разведка")

#: Метки ролей совета — на сложном маршруте совет виден по метке.
COUNCIL_ROLE_MARKS: Tuple[str, ...] = ("нужность", "эффективность", "антропогенез", "шут")

#: Заголовок раздела канона со списком исключений (ищем по слову).
EXCEPTIONS_HEADING_WORD = "исключени"


class GateError(Exception):
    """Не смог посмотреть: проверки не было, а не «всё в порядке»."""


class Exception_(NamedTuple):
    """Одно исключение из канона: путь и почему он исключён."""

    pattern: str
    reason: str


class ChangeSet(NamedTuple):
    """Изменения ветки: все файлы и те, что изменены по делу."""

    all: List[str]
    meaningful: List[str]


# --- Чтение канона ----------------------------------------------------------


def parse_exceptions(text: str) -> List[Exception_]:
    """Список исключений из канона (`docs/EXPERTS.md`).

    Таблица разбирается из раздела, в заголовке которого есть слово
    «исключения». Первая ячейка — путь в обратных кавычках, вторая — причина.
    Пустая или неразобранная таблица — это не «исключений нет», а «канон не
    прочитан»: разные вещи, и гейт обязан их различать.
    """
    lines = text.splitlines()
    start: Optional[int] = None
    for idx, line in enumerate(lines):
        if line.startswith("#") and EXCEPTIONS_HEADING_WORD in line.lower():
            start = idx
            break
    if start is None:
        raise GateError(f"в {EXPERTS_DOC} нет раздела со списком исключений")

    out: List[Exception_] = []
    for line in lines[start + 1 :]:
        if line.startswith("#"):
            break
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 2:
            continue
        match = re.fullmatch(r"`([^`]+)`", cells[0])
        if not match:
            continue  # заголовок таблицы или разделитель
        out.append(Exception_(match.group(1), cells[1]))

    if not out:
        raise GateError(f"в {EXPERTS_DOC} список исключений пуст или не разобран")
    return out


def match_pattern(rel: str, pattern: str) -> bool:
    """Подходит ли путь под шаблон исключения.

    Шаблон со «/» ищется по всему пути; шаблон без «/» — только в корне
    репозитория (``*.md`` — это `AGENTS.md`, а не `docs/что-нибудь.md`).
    Сравнение регистронезависимое и одинаковое на Windows и на Linux: гейт
    должен вести себя на машине владельца так же, как в CI.
    """
    rel_low = rel.lower()
    pattern_low = pattern.lower()
    if "/" in pattern_low:
        return fnmatch.fnmatchcase(rel_low, pattern_low)
    return "/" not in rel_low and fnmatch.fnmatchcase(rel_low, pattern_low)


def is_excepted(rel: str, exceptions: Sequence[Exception_]) -> Optional[Exception_]:
    """Исключение, под которое подходит путь (или ``None``)."""
    for exception in exceptions:
        if match_pattern(rel, exception.pattern):
            return exception
    return None


# --- Проверка разбора --------------------------------------------------------


def role_visible(text: str, stems: Sequence[str]) -> bool:
    """Видна ли роль в разборе: меткой ``[роль]`` либо своим словом в заголовке."""
    for stem in stems:
        if re.search(r"\[" + re.escape(stem) + r"\]", text, re.IGNORECASE):
            return True
    for line in text.splitlines():
        if line.startswith("#"):
            low = line.lower()
            if any(stem in low for stem in stems):
                return True
    return False


def mark_present(text: str, stem: str) -> bool:
    """Есть ли в разборе метка роли (``[нужность]`` и подобные)."""
    return bool(re.search(r"\[" + re.escape(stem) + r"\]", text, re.IGNORECASE))


def section_body(text: str, heading_re: "re.Pattern[str]") -> str:
    """Тело раздела: всё между его заголовком и следующим заголовком того же
    или более высокого уровня.

    Подзаголовки (у «Совета» это «Кого позвали», «Решение совета», «Отвергнуто»)
    тело не обрывают: раздел идёт до следующего раздела, а не до следующей
    строки-заголовка.
    """
    body: List[str] = []
    inside = False
    level = 0
    for line in text.splitlines():
        heading = re.match(r"^(#{1,6})\s", line)
        if heading:
            if inside:
                if len(heading.group(1)) <= level:
                    break
                continue  # подзаголовок — тело продолжается
            if heading_re.match(line):
                inside = True
                level = len(heading.group(1))
            continue
        if inside:
            body.append(line)
    return "\n".join(body).strip()


def is_review_name(rel: str) -> bool:
    """Похоже ли имя файла на разбор (`docs/experts/<дата>-<слаг>.md`)."""
    prefix = EXPERTS_DIR + "/"
    if not rel.startswith(prefix):
        return False
    return bool(REVIEW_NAME_RE.match(rel[len(prefix) :]))


def validate_review(rel: str, text: str) -> List[str]:
    """Проблемы разбора: чего не хватает до «это разбор»."""
    problems: List[str] = []

    if not re.search(r"^#\s+разбор задания", text, re.M | re.I):
        problems.append(f"{rel}: нет заголовка «# Разбор задания: …»")
    if not re.search(r"^\*\*промт:\*\*", text, re.M | re.I):
        problems.append(f"{rel}: нет строки «**Промт:**» (откуда задание)")

    route_match = re.search(r"^\*\*маршрут:\*\*\s*(.+)$", text, re.M | re.I)
    complex_route = False
    if not route_match:
        problems.append(f"{rel}: нет строки «**Маршрут:**»")
    else:
        route = route_match.group(1).strip().lower()
        if "сложная" in route:
            complex_route = True
        elif "простая" in route:
            complex_route = False
        else:
            problems.append(
                f"{rel}: маршрут не распознан: «{route_match.group(1).strip()}» "
                "(ожидается «простая задача» или «сложная задача»)"
            )

    for name, pattern in REQUIRED_SECTIONS:
        if not pattern.search(text):
            problems.append(f"{rel}: нет обязательного раздела «{name}»")

    for role, stems in REQUIRED_ROLES.items():
        if not role_visible(text, stems):
            problems.append(
                f"{rel}: не видна роль «{role}» — нужна метка [{role}] или заголовок с ней"
            )

    if complex_route:
        if not role_visible(text, SCOUT_STEMS):
            problems.append(
                f"{rel}: сложная задача, а разведки не видно — нужен раздел "
                "«Факты (разведчик)» или метка [разведчик]"
            )
        if not any(mark_present(text, mark) for mark in COUNCIL_ROLE_MARKS):
            marks = ", ".join(f"[{mark}]" for mark in COUNCIL_ROLE_MARKS)
            problems.append(f"{rel}: нет ни одной метки роли совета ({marks})")

    if len(section_body(text, COUNCIL_HEADING_RE)) < 10:
        problems.append(f"{rel}: раздел «Совет» пуст — что решил совет, пишется здесь же")

    return problems


# --- Git ---------------------------------------------------------------------


def git(root: Path, args: Sequence[str]) -> Tuple[int, str, str]:
    """Вызвать git в корне репозитория."""
    proc = subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, proc.stdout, proc.stderr


def resolve_base(root: Path, explicit: Optional[str]) -> Optional[str]:
    """База для сравнения: с аргумента, из переменной среды или по умолчанию."""
    candidates: List[str] = []
    if explicit:
        candidates.append(explicit)
    env_base = os.environ.get("EXPERT_GATE_BASE")
    if env_base:
        candidates.append(env_base)
    candidates.extend(DEFAULT_BASES)
    for candidate in candidates:
        code, _out, _err = git(
            root, ["rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}"]
        )
        if code == 0:
            return candidate
    return None


def diff_names(root: Path, *args: str) -> List[str]:
    """Имена файлов, изменённых командой ``git diff``."""
    code, out, err = git(root, ["diff", "--name-only", *args])
    if code != 0:
        raise GateError(f"git diff не отработал: {err.strip() or 'неизвестная ошибка'}")
    return [line.strip() for line in out.splitlines() if line.strip()]


def diff_stats(root: Path, *args: str) -> Dict[str, Tuple[str, str]]:
    """Сколько строк добавлено и удалено в каждом файле.

    Ключи — пути файлов, значения — пара «добавлено, удалено». Считается без
    учёта пробелов и пустых строк: у механического изменения (пробелы, режим
    файла) счётчик нулевой, у содержательного — нет.
    """
    code, out, err = git(root, ["diff", "--numstat", "-z", "-w", "--ignore-blank-lines", *args])
    if code != 0:
        raise GateError(f"git diff --numstat не отработал: {err.strip() or 'неизвестная ошибка'}")

    stats: Dict[str, Tuple[str, str]] = {}
    tokens = out.split("\0")
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token:
            continue
        parts = token.split("\t")
        if len(parts) < 3:
            continue
        added, deleted, path = parts[0], parts[1], parts[2]
        if not path:
            # Переименование: после NUL идут старый и новый пути.
            if index + 1 < len(tokens):
                path = tokens[index + 1]
                index += 2
        stats[path] = (added, deleted)
    return stats


def meaningful_paths(stats: Dict[str, Tuple[str, str]]) -> List[str]:
    """Файлы, изменённые по делу (а не механически)."""
    out: List[str] = []
    for path, (added, deleted) in stats.items():
        try:
            if int(added) != 0 or int(deleted) != 0:
                out.append(path)
        except ValueError:
            # Бинарный файл: «-» вместо числа — изменение содержательное.
            out.append(path)
    return out


def untracked_files(root: Path) -> List[str]:
    """Неотслеживаемые файлы рабочего дерева (без игнорируемых).

    `git diff` их не видит: новый файл не отслеживается, пока его не добавили.
    Ручной прогон гейта должен видеть и их — иначе «моя правка с разбором или
    без» отвечает не про всю картину.
    """
    code, out, err = git(root, ["ls-files", "--others", "--exclude-standard"])
    if code != 0:
        raise GateError(f"git ls-files не отработал: {err.strip() or 'неизвестная ошибка'}")
    return [line.strip() for line in out.splitlines() if line.strip()]


def change_set(root: Path, base: str, scope: str = "tree") -> ChangeSet:
    """Изменения ветки относительно базы.

    Сравнивается база с **рабочим деревом**. В pre-commit это ровно то, что
    уедет в коммит: хук на время работы откатывает незакоммиченные правки, и
    рабочее дерево совпадает с индексом. При ручном запуске в сравнение
    попадает всё, что ещё не закоммичено, — гейт отвечает на вопрос «а моя
    текущая правка с разбором или нет».

    Область `commit` не смотрит на неотслеживаемые файлы: их в коммите не
    будет, и требовать разбор за то, что ещё не добавлено, — придирка.
    """
    code, out, err = git(root, ["merge-base", base, "HEAD"])
    if code != 0:
        raise GateError(f"не смог найти общую базу с {base}: {err.strip()}")
    merge_base = out.strip()
    if not merge_base:
        raise GateError(f"не смог найти общую базу с {base}")

    all_files = set(diff_names(root, merge_base))
    meaningful = set(meaningful_paths(diff_stats(root, merge_base)))

    if scope == "tree":
        for path in untracked_files(root):
            all_files.add(path)
            meaningful.add(path)

    return ChangeSet(sorted(all_files), sorted(meaningful))


# --- Проверка правки ---------------------------------------------------------


def triggering_files(meaningful: Sequence[str], exceptions: Sequence[Exception_]) -> List[str]:
    """Файлы, которые требуют разбора (всё, кроме исключений)."""
    return [path for path in meaningful if is_excepted(path, exceptions) is None]


def check_change(
    changed: Sequence[str],
    meaningful: Sequence[str],
    root: Path,
    exceptions: Sequence[Exception_],
) -> List[str]:
    """Проблемы правки: разбор нужен, но его нет, или он не дотягивает."""
    triggering = triggering_files(meaningful, exceptions)
    if not triggering:
        return []

    reviews = [path for path in changed if is_review_name(path)]
    if not reviews:
        shown = ", ".join(triggering[:8])
        if len(triggering) > 8:
            shown += f" и ещё {len(triggering) - 8}"
        return [
            f"правка затрагивает проект ({shown}), но разбора в {EXPERTS_DIR}/ нет — "
            f"добавь разбор по шаблону `docs/INTAKE.md` §4"
        ]

    problems: List[str] = []
    for rel in reviews:
        path = root / rel
        if not path.is_file():
            problems.append(f"разбор {rel} есть в правке, но файла нет на диске")
            continue
        problems.extend(validate_review(rel, path.read_text(encoding="utf-8", errors="replace")))
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="гейт «разбор обязателен»")
    parser.add_argument(
        "--root",
        default=str(ROOT),
        help="корень репозитория (по умолчанию — репозиторий этого скрипта)",
    )
    parser.add_argument(
        "--base",
        default=None,
        help="база для сравнения (по умолчанию origin/main, затем main)",
    )
    parser.add_argument(
        "--scope",
        choices=("tree", "commit"),
        default="tree",
        help=(
            "что считать правкой: tree — всё рабочее дерево, включая "
            "неотслеживаемые файлы (ручной прогон); commit — только то, что "
            "уедет в коммит (pre-commit)"
        ),
    )
    parser.add_argument("--verbose", action="store_true", help="печатает счёт даже когда всё цело")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"expert-review-gate: не нашёл корень {root}", file=sys.stderr)
        return 2

    canon = root / EXPERTS_DOC
    if not canon.is_file():
        print(f"expert-review-gate: не нашёл {EXPERTS_DOC}", file=sys.stderr)
        return 2

    try:
        exceptions = parse_exceptions(canon.read_text(encoding="utf-8", errors="replace"))
    except GateError as exc:
        print(f"expert-review-gate: {exc}", file=sys.stderr)
        return 2

    base = resolve_base(root, args.base)
    if base is None:
        print(
            "expert-review-gate: не нашёл базу для сравнения (origin/main, main) — "
            "сказать «разбор нужен или не нужен» нечем",
            file=sys.stderr,
        )
        return 2

    try:
        changes = change_set(root, base, args.scope)
    except GateError as exc:
        print(f"expert-review-gate: {exc}", file=sys.stderr)
        return 2

    problems = check_change(changes.all, changes.meaningful, root, exceptions)

    if problems:
        print(
            "expert-review-gate: правка затрагивает проект, а разбора нет или он не дотягивает",
            file=sys.stderr,
        )
        for line in problems:
            print(f"  - {line}", file=sys.stderr)
        print(
            "\nЧто считается разбором — `docs/EXPERTS.md` §8; "
            "шаблон разбора — `docs/INTAKE.md` §4.",
            file=sys.stderr,
        )
        return 1

    if args.verbose:
        triggering = triggering_files(changes.meaningful, exceptions)
        print(
            f"expert-review-gate: база {base}, файлов в правке {len(changes.all)}, "
            f"изменено по делу {len(changes.meaningful)}, разбор требуют {len(triggering)}, "
            f"исключений в каноне {len(exceptions)}, разбор на месте"
        )
    return 0


if __name__ == "__main__":
    # Гейт обязан падать громко: молчаливый exit 0 здесь означал бы «сошлось» там,
    # где на деле не удалось посмотреть (G375 — сеть безопасности должна
    # различать «нечего сказать» и «не смог сказать»).
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(
            f"expert-review-gate: не смог отработать ({type(exc).__name__}: {exc})", file=sys.stderr
        )
        sys.exit(2)
