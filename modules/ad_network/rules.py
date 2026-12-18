"""Правила разбора предложек сети — чтение файла и склейка в промпт.

**Почему отдельный файл, а не код.** Правила разбора — это редакционное
решение владельца, а не строчка в модуле: «животные и мебель — мусор» в ленте
района и в рекламной сети означают разное (см. ``config/classification_postulates.md``
и раздел «Порог сети ≠ порог сайта» в ``rules/ad_network.md``). Поэтому правила
лежат текстом в репозитории и правятся правкой файла, без релиза кода — ровно
так же, как ``rules/_base.md`` для сайтового конвейера.

**Два файла.**

- ``rules/ad_network.md`` — **база**: ручная правка владельцем, читается всегда.
- ``rules/ad_network_learned.md`` — **выученный слой**: правила, выведенные
  дистиллятором из правок оператора. Каждое правило помечено ``[proposed]``
  (ждёт согласования) или ``[approved]`` (в деле). **В промпт идут только
  ``[approved]``** — машина предлагает, человек решает (ADR-0005).

Путь выученного слоя переопределяется env ``AD_NETWORK_LEARNED_RULES_PATH``:
на боевой машине он должен оставаться **untracked** (tracked-файл, перезаписанный
beat'ом, сломал бы ``git pull`` грязным деревом — ADR-0002); захват в
git-историю — шагом dev-сессии, как у снапшота постулатов.

**Потолок склейки** — тот же, что у конвейера (``MAX_RULES_CHARS``): правила
растут дистилляцией, а промпт уходит в платный вызов на каждую предложку.
Разросшийся файл — не повод уронить прогон, поэтому лишнее обрезается, а
факт обрезки пишется в лог: это сигнал «пора дистиллировать правила».
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

#: Базовый файл правил сети (в каталоге ``rules/``).
BASE_FILE = "ad_network.md"

#: Файл выученного слоя: предложенные и утверждённые правила.
LEARNED_FILE = "ad_network_learned.md"

#: Потолок на склеенные правила. Тот же, что у конвейера (D-015): файл растёт
#: дистилляцией, а промпт уходит в платный вызов на каждую предложку.
MAX_RULES_CHARS = 8000

#: Маркеры статуса выученного правила. В промпт идёт только ``approved``.
STATUS_PROPOSED = "proposed"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"

#: Строка выученного правила: ``12. [approved] (id=7) Текст правила``.
_LEARNED_LINE = re.compile(
    r"^\s*(?P<index>\d+)\.\s*\[(?P<status>proposed|approved|rejected)\]" r"\s*(?P<rest>.*)$"
)
#: Метка правила в файле: ``(id=7)`` — по ней правило ищется при согласовании.
_LEARNED_ID = re.compile(r"\(id=(\d+)\)")

#: Метка **алгоритмического** правила в выученном слое: ``[algo]``.
#:
#: Обычное правило выученного слоя — это текст для промпта нейросети. Алгоритмическое
#: правило — это машиночитаемая правка веса сигнала:
#: ``[algo] signal=trash.greeting weight=1 reason=приветствия ловят местные новости``.
#: Оно действует только в алгоритмическом разборе и только со статусом
#: ``[approved]`` — машина предлагает, человек решает (ADR-0005).
ALGO_MARKER = "[algo]"


def get_rules_dir() -> Path:
    """Каталог правил: env ``AD_NETWORK_RULES_DIR`` либо ``rules/`` в корне репо."""
    raw = (os.getenv("AD_NETWORK_RULES_DIR") or "").strip()
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parents[2] / "rules"


def get_learned_rules_path() -> Path:
    """Путь файла выученного слоя (env ``AD_NETWORK_LEARNED_RULES_PATH``).

    Дефолт — файл в репозитории: на dev-машине это удобно и видно в git-диффе.
    На боевой машине путь должен оставаться untracked (см. докстринг модуля).
    """
    raw = (os.getenv("AD_NETWORK_LEARNED_RULES_PATH") or "").strip()
    if raw:
        return Path(raw)
    return get_rules_dir() / LEARNED_FILE


def _read(path: Path) -> str:
    """Прочитать файл правил. Нет файла или нечитаем — пусто, без исключения.

    Разбор предложек — фоновая рутина: отсутствие файла не должно отменять
    прогон. Нечитаемый файл — уже неожиданность, и он попадает в лог, чтобы не
    выглядеть как «правил нет».
    """
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except (OSError, ValueError) as e:
        logger.warning("правила сети: не прочитан %s (%s)", path, e)
        return ""


def load_base_rules(rules_dir: Optional[Path] = None) -> str:
    """Текст базовых правил сети (пусто — файла нет)."""
    directory = rules_dir if rules_dir is not None else get_rules_dir()
    return _read(directory / BASE_FILE).strip()


def parse_learned_rules(text: str) -> List[Dict[str, object]]:
    """Разобрать файл выученного слоя на список правил.

    Возвращает список ``{"index", "status", "rule_id", "text"}``. Строка без
    маркера статуса — обычный текст (заголовок, пояснение) и правилом не
    считается: так в файле можно писать комментарии владельца.
    """
    out: List[Dict[str, object]] = []
    for raw_line in (text or "").splitlines():
        match = _LEARNED_LINE.match(raw_line)
        if not match:
            continue
        rest = str(match.group("rest") or "").strip()
        id_match = _LEARNED_ID.search(rest)
        rule_text = _LEARNED_ID.sub("", rest).strip()
        if not rule_text:
            continue
        out.append(
            {
                "index": int(match.group("index")),
                "status": str(match.group("status")),
                "rule_id": int(id_match.group(1)) if id_match else None,
                "text": rule_text,
            }
        )
    return out


def load_learned_rules(path: Optional[Path] = None) -> List[Dict[str, object]]:
    """Правила выученного слоя из файла (все статусы)."""
    target = path if path is not None else get_learned_rules_path()
    return parse_learned_rules(_read(target))


def render_approved_learned(rules: List[Dict[str, object]]) -> str:
    """Текст утверждённых выученных правил — то, что идёт в промпт.

    ``proposed`` и ``rejected`` не идут: машина предлагает, человек решает
    (ADR-0005). Правило, помеченное вручную в файле, работает без всякой БД.
    """
    approved = [r for r in rules if r.get("status") == STATUS_APPROVED]
    if not approved:
        return ""
    lines = [f"{i}. {str(r.get('text') or '').strip()}" for i, r in enumerate(approved, 1)]
    return "\n".join(lines)


def parse_algo_overrides(rules: List[Dict[str, object]]) -> List[Dict[str, object]]:
    """Алгоритмические правила выученного слоя: «сигнал → вес».

    Разбираются только **одобренные** правила с меткой ``[algo]``: черновик
    ждёт человека и сам по себе ничего не меняет (ADR-0005). Формат строки:

    ```
    12. [approved] (id=7) [algo] signal=trash.greeting weight=1 reason=приветствия ловят новости
    ```

    ``reason`` — хвост строки (может содержать пробелы), остальное — пары
    ``key=value``. Правило с неизвестным сигналом или нечисловым весом
    пропускается: файл правил читает человек, опечатка не должна ронять разбор.
    """
    out: List[Dict[str, object]] = []
    for rule in rules or []:
        if str(rule.get("status") or "") != STATUS_APPROVED:
            continue
        text = str(rule.get("text") or "").strip()
        if not text.startswith(ALGO_MARKER):
            continue
        payload = text[len(ALGO_MARKER) :].strip()
        if not payload:
            continue
        head, _, tail = payload.partition(" reason=")
        fields: Dict[str, str] = {}
        for token in head.split():
            key, sep, value = token.partition("=")
            if sep and key.strip():
                fields[key.strip()] = value.strip()
        signal_id = fields.get("signal")
        raw_weight = fields.get("weight")
        if not signal_id or raw_weight is None:
            logger.warning(
                "правила сети: алгоритмическое правило без signal/weight пропущено: %r",
                text[:120],
            )
            continue
        try:
            weight = int(raw_weight)
        except ValueError:
            logger.warning(
                "правила сети: у алгоритмического правила нечисловой вес %r — пропущено",
                raw_weight,
            )
            continue
        out.append({"signal": signal_id, "weight": weight, "reason": tail.strip()})
    return out


def render_effective_rules(
    *, base: Optional[str] = None, learned: Optional[List[Dict[str, object]]] = None
) -> str:
    """Эффективные правила сети: база + утверждённые выученные.

    Порядок склейки — тот же, что у конвейера: сначала база, потом надстройка,
    и то, что идёт позже, для модели весомее. Факт обрезки пишется в лог.
    """
    base_text = base if base is not None else load_base_rules()
    learned_rules = learned if learned is not None else load_learned_rules()
    approved = render_approved_learned(learned_rules)

    parts = []
    if base_text:
        parts.append("# Базовые правила разбора предложек сети\n\n" + base_text)
    if approved:
        parts.append(
            "# Выученные правила сети (утверждены оператором; при конфликте "
            "побеждают базовые)\n\n" + approved
        )
    joined = "\n\n".join(parts)
    if len(joined) > MAX_RULES_CHARS:
        logger.warning(
            "правила сети: %s символов > потолка %s — обрезаны, пора дистиллировать",
            len(joined),
            MAX_RULES_CHARS,
        )
        joined = joined[:MAX_RULES_CHARS].rstrip()
    return joined


def rules_version(base: Optional[str] = None) -> str:
    """Отпечаток правил (хэш базы) — чтобы вердикт помнил, по каким правилам он вынесен."""
    text = base if base is not None else load_base_rules()
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:10]


def _atomic_write(path: Path, content: str) -> None:
    """Записать файл атомарно (через временный) — чтобы читатель не увидел полуфайл."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(str(tmp), str(path))


def append_learned_rule(
    text: str,
    *,
    status: str = STATUS_PROPOSED,
    rule_id: Optional[int] = None,
    path: Optional[Path] = None,
) -> Optional[int]:
    """Дописать правило в файл выученного слоя. Вернёт номер строки или ``None``.

    Правило пишется **предложением** (``[proposed]``) и в промпт не идёт, пока
    человек не поменяет маркер на ``[approved]`` — это и есть «человек в петле»
    для сети. Номер строки нужен, чтобы согласование по id было однозначным.
    """
    body = (text or "").strip()
    if not body:
        return None
    if status not in (STATUS_PROPOSED, STATUS_APPROVED, STATUS_REJECTED):
        status = STATUS_PROPOSED
    target = path if path is not None else get_learned_rules_path()
    current = _read(target)
    rules = parse_learned_rules(current)
    index = (max((int(r["index"]) for r in rules), default=0)) + 1
    marker = f"(id={int(rule_id)}) " if rule_id else ""
    line = f"{index}. [{status}] {marker}{body}"
    if current and not current.endswith("\n"):
        current += "\n"
    _atomic_write(target, current + line + "\n")
    return index


def set_learned_status(
    rule_id: int,
    status: str,
    *,
    path: Optional[Path] = None,
) -> bool:
    """Сменить статус правила в файле (по метке ``(id=N)``). True — нашли и поменяли.

    Правка одной строки в файле — тот же путь, что и ручная правка владельцем:
    ни релиза, ни кода.
    """
    if status not in (STATUS_PROPOSED, STATUS_APPROVED, STATUS_REJECTED):
        return False
    target = path if path is not None else get_learned_rules_path()
    current = _read(target)
    if not current:
        return False
    changed = False
    out_lines = []
    for line in current.splitlines():
        match = _LEARNED_LINE.match(line)
        if match:
            id_match = _LEARNED_ID.search(str(match.group("rest") or ""))
            if id_match and int(id_match.group(1)) == int(rule_id):
                rest = str(match.group("rest") or "").strip()
                line = f"{match.group('index')}. [{status}] {rest}"
                changed = True
        out_lines.append(line)
    if changed:
        _atomic_write(target, "\n".join(out_lines).rstrip("\n") + "\n")
    return changed


def learned_rules_state(path: Optional[Path] = None) -> Dict[str, int]:
    """Счётчики по статусам выученного слоя — для панели и логов."""
    rules = load_learned_rules(path)
    out = {STATUS_PROPOSED: 0, STATUS_APPROVED: 0, STATUS_REJECTED: 0}
    for r in rules:
        status = str(r.get("status") or "")
        out[status] = out.get(status, 0) + 1
    return out


__all__ = (
    "ALGO_MARKER",
    "BASE_FILE",
    "LEARNED_FILE",
    "MAX_RULES_CHARS",
    "STATUS_APPROVED",
    "STATUS_PROPOSED",
    "STATUS_REJECTED",
    "append_learned_rule",
    "get_learned_rules_path",
    "get_rules_dir",
    "learned_rules_state",
    "load_base_rules",
    "load_learned_rules",
    "parse_algo_overrides",
    "parse_learned_rules",
    "render_approved_learned",
    "render_effective_rules",
    "rules_version",
    "set_learned_status",
)
