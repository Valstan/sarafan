"""Файлы правил («грабли») по ролям агента: что случилось и как обходить дальше.

**Зачем это.** Каждая роль движка (``headless``, ``post_rewrite``, ``daily_digest``,
``ad_judge``, ``discovery``, ``conveyor``, ``ad_network_judge`` и разовые роли) —
это отдельный вызов модели со своим заданием. Пока у роли нет своей памяти,
один и тот же отказ повторяется снова и снова: агент не знает, что в прошлый раз
он уже упал по этой причине и как это обошли.

**Два слоя, как у правил сети (``modules/ad_network/rules.py``).**

- **Базовый слой** — ``rules/agents/<роль>.md``, tracked в репозитории. Это
  канон роли: что агент делает, чего не делает, какие ошибки уже известны.
  Пишет его человек (или агент через ``scripts/agent_rules.py``).
- **Выученный слой** — каталог ``SARAFAN_AGENT_RULES_DIR`` (на проде —
  untracked, иначе beat перезаписывал бы tracked-файл и ломал ``git pull``
  грязным деревом — ADR-0002). Сюда пишется то, что агент **увидел сам**:
  отказ движка с подписью роли.

**Правила копятся, но не раздуваются.** Три механизма:

1. **Дедуп по причине.** Один и тот же отказ (та же причина) не создаёт новую
   запись — он повышает счётчик «встреч» и обновляет дату. Поэтому 11 000
   отказов одного вида дают одну строку, а не 11 000.
2. **Потолок активных правил** (``MAX_ACTIVE_RULES``). Если правил стало больше
   потолка, самые старые (по дате последней встречи) **вытесняются в архив** —
   не пропадают молча, а уезжают в ``<роль>/archive/`` с пометкой даты.
3. **Потолок символов в промпте** (``MAX_RULES_CHARS``). Правила идут в
   платный вызов на каждую роль, поэтому блок правил обрезается по потолку,
   а факт обрезки пишется в лог.

**Старое не значит ненужное.** Архив — это не свалка: вытесненное правило
можно вернуть (``scripts/agent_rules.py restore``), и оно остаётся в дашборде
состояния роли. Владелец просил и разумный потолок, и архив — здесь оба.

**Как правило попадает в промпт.** ``modules/minimax_engine.chat()`` — единая
точка входа движка для всех ролей, и там известна метка роли (``label``).
Функция :func:`apply_to_prompt` дописывает блок правил роли к системному
промпту ровно один раз — значит, агент подхватывает свои правила в **следующем**
вызове, без правок на стороне каждой роли.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: Постоянные роли движка (их семь — по условию владельца от 08.12.2026).
PERMANENT_ROLES: Tuple[str, ...] = (
    "headless",
    "post_rewrite",
    "daily_digest",
    "ad_judge",
    "discovery",
    "conveyor",
    "ad_network_judge",
)

#: Разовые роли — те же файлы правил, но накапливаются они медленнее.
ONEOFF_ROLES: Tuple[str, ...] = (
    "ad_network_dialog",
    "distill",
    "parity-smoke",
    "probe",
)

#: Все роли: постоянные + разовые.
ALL_ROLES: Tuple[str, ...] = PERMANENT_ROLES + ONEOFF_ROLES

#: Потолок активных правил на роль. Больше — вытесняется в архив.
MAX_ACTIVE_RULES = 40

#: Потолок блока правил, который идёт в промпт (символы).
MAX_RULES_CHARS = 6000

#: Потолок длины одной записи (чтобы одна грабля не съела весь блок).
MAX_ENTRY_CHARS = 400

#: Сколько знаков подробности отказа оставить в записи.
MAX_DETAIL_CHARS = 240

#: Каталог выученного слоя по умолчанию: **внутри ``logs/``, а не рядом с
#: базовыми файлами**. Причина — ADR-0002: на боевой машине выученный слой
#: перезаписывается движком, и tracked-файл, который он перезаписывает, ломает
#: ``git pull`` грязным деревом. ``logs/`` в ``.gitignore`` ⇒ файл гарантированно
#: untracked, и перезапись его не мешает выкатке.
DEFAULT_LEARNED_SUBDIR = ("logs", "agent_rules")

#: Имя каталога базового слоя (tracked, в репозитории).
BASE_DIR_NAME = "agents"

#: Разделитель в записи правила. Формат строки:
#: ``- [2026-12-08] причина: подробность (встреч: 3, последний раз: 2026-12-08)``
_ENTRY_RE = re.compile(
    r"^-\s*\[(?P<date>\d{4}-\d{2}-\d{2})\]\s*"
    r"(?P<reason>[^:]+):\s*(?P<detail>.*?)"
    r"(?:\s*\(встреч:\s*(?P<hits>\d+),\s*последний раз:\s*(?P<last>[\d-]+)\))?\s*$"
)

#: Что делать при конкретном отказе движка. Смысл — не «что сломалось», а
#: «что сделать в следующий раз». Ключ — причина отказа в терминах движка.
ADVICE: Dict[str, str] = {
    "quota_exhausted": "очки кончились — не повторяй тот же вызов, жди новый аккаунт",
    "auth_expired": "вход протух — нужен новый access-токен, повтор с тем же токеном не поможет",
    "engine_oom": "не хватило памяти — уменьши объём пачки, повтор того же размера убьёт снова",
    "exec_failed": "CLI упал — сначала посмотри stderr в журнале расхода",
    "timeout": "не уложился в лимит времени — уменьши пачку или подними timeout",
    "empty_system": "пустой системный промпт — вызов бессмысленный, проверь сборку промпта роли",
    "empty_prompt": "пустой пользовательский текст — проверь, что данные дошли до вызова",
    "no_accounts": "нет свободных аккаунтов — вызов откладывается, повторять в цикл нельзя",
    "pool_dead": "пул аккаунтов признан мёртвым — жди восстановления, не долби ручку",
    "karman_unavailable": "Карман не отвечает — общая пауза, повтор только усилит сбой",
    "conversation_history": "история диалога разрослась — начни новую сессию",
    "llm_unparseable": "ответ не разобран — требуемый JSON не пришёл, проверь формат задания",
}


#: Отказы, которые в правила роли **не** пишутся.
#:
#: - ``quota_exhausted`` — кончились очки аккаунта: это решение оператора
#:   (дать другой аккаунт), а не грабля, которую агент обходит сам;
#: - ``empty_prompt`` / ``no_accounts`` / ``pool_dead`` / ``karman_unavailable`` —
#:   состояние контура, а не ошибка роли: повторив их, агент ничего не изменит.
SKIP_REASONS: Tuple[str, ...] = (
    "quota_exhausted",
    "empty_prompt",
    "no_accounts",
    "pool_dead",
    "karman_unavailable",
    "accounts_exhausted",
)


def _today() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")


def normalize_role(role: str) -> str:
    """Имя роли приводится к безопасному виду (имя файла)."""
    cleaned = re.sub(r"[^a-z0-9_]+", "_", str(role or "").strip().lower())
    return cleaned.strip("_")


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def get_base_dir() -> Path:
    """Каталог базовых (tracked) правил ролей."""
    raw = (os.getenv("SARAFAN_AGENT_RULES_DIR") or "").strip()
    if raw:
        return Path(raw)
    return _repo_root() / "rules" / BASE_DIR_NAME


def get_learned_dir() -> Path:
    """Каталог выученного (runtime, untracked) слоя правил.

    По умолчанию — ``logs/agent_rules/`` внутри репозитория: ``logs/`` в
    ``.gitignore``, поэтому слой гарантированно **untracked** и его перезапись
    движком не ломает ``git pull`` грязным деревом (ADR-0002). Путь
    переопределяется env ``SARAFAN_AGENT_LEARNED_RULES_DIR``.
    """
    raw = (os.getenv("SARAFAN_AGENT_LEARNED_RULES_DIR") or "").strip()
    if raw:
        return Path(raw)
    return _repo_root().joinpath(*DEFAULT_LEARNED_SUBDIR)


def base_path(role: str) -> Path:
    """Файл базовых правил роли."""
    return get_base_dir() / ("%s.md" % normalize_role(role))


def learned_dir(role: str) -> Path:
    """Каталог выученного слоя роли."""
    return get_learned_dir() / normalize_role(role)


def learned_path(role: str) -> Path:
    """Файл активных выученных правил роли."""
    return learned_dir(role) / "rules.md"


def archive_dir(role: str) -> Path:
    """Каталог архива вытесненных правил роли."""
    return learned_dir(role) / "archive"


def read_text(path: Path) -> str:
    """Прочитать файл; нет файла — пусто, без исключения."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except OSError as exc:
        logger.warning("правила ролей: не прочитан %s (%s)", path, exc)
        return ""


def _atomic_write(path: Path, content: str) -> None:
    """Записать файл атомарно (через временный) — читатель не увидит полуфайл."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(str(tmp), str(path))


def parse_entries(text: str) -> List[Dict[str, object]]:
    """Разобрать файл активных правил в список записей.

    Строка без формата ``- [дата] причина: подробность`` правилом не
    считается: так в файле можно писать комментарии владельца (заголовки,
    пояснения) — как в ``rules/ad_network_learned.md``.
    """
    out: List[Dict[str, object]] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _ENTRY_RE.match(line)
        if not match:
            continue
        detail = str(match.group("detail") or "").strip()
        if not detail:
            continue
        out.append(
            {
                "date": str(match.group("date") or ""),
                "reason": str(match.group("reason") or "").strip(),
                "detail": detail,
                "hits": int(match.group("hits") or 1),
                "last_seen": str(match.group("last") or match.group("date") or ""),
                "text": line,
            }
        )
    return out


def render_entry(entry: Dict[str, object]) -> str:
    """Собрать строку записи из полей."""
    return "- [%s] %s: %s (встреч: %s, последний раз: %s)" % (
        entry.get("date") or _today(),
        entry.get("reason") or "ошибка",
        entry.get("detail") or "",
        entry.get("hits") or 1,
        entry.get("last_seen") or entry.get("date") or _today(),
    )


def load_base(role: str) -> str:
    """Текст базовых правил роли (пусто — файла нет)."""
    return read_text(base_path(role)).strip()


def load_learned(role: str) -> List[Dict[str, object]]:
    """Активные выученные правила роли."""
    return parse_entries(read_text(learned_path(role)))


def advice_for(reason: str) -> str:
    """Что делать при этом отказе (по карте ``ADVICE``)."""
    key = re.sub(r"[^a-z0-9_]+", "_", str(reason or "").strip().lower()).strip("_")
    return ADVICE.get(
        key, "повтор без разбора причины повторит отказ — сначала прочти журнал расхода"
    )


def record_failure(
    role: str,
    reason: str,
    detail: str = "",
    *,
    max_active: int = MAX_ACTIVE_RULES,
) -> Optional[Dict[str, object]]:
    """Записать отказ роли в её выученный слой.

    Поведение:

    - отказ с **той же причиной**, что уже записан, — не создаёт новую запись,
      а повышает счётчик встреч и обновляет дату (дедуп по причине);
    - правил стало больше потолка — самые старые (по дате последней встречи)
      **вытесняются в архив** с пометкой даты;
    - запись приклеивается к причине **обход**: что делать в следующий раз.

    Возвращает записанную запись (или ``None``, если отказ нечего записывать).
    """
    role_name = normalize_role(role)
    if not role_name:
        return None
    reason_text = str(reason or "").strip() or "ошибка"
    detail_text = str(detail or "").strip()
    if len(detail_text) > MAX_DETAIL_CHARS:
        detail_text = detail_text[:MAX_DETAIL_CHARS] + "…"

    target = learned_path(role_name)
    entries = load_learned(role_name)

    existing = None
    for entry in entries:
        if str(entry.get("reason") or "") == reason_text:
            existing = entry
            break

    today = _today()
    if existing is not None:
        existing["hits"] = int(existing.get("hits") or 1) + 1
        existing["last_seen"] = today
        if detail_text:
            existing["detail"] = detail_text
    else:
        existing = {
            "date": today,
            "reason": reason_text,
            "detail": detail_text or advice_for(reason_text),
            "hits": 1,
            "last_seen": today,
        }
        entries.append(existing)

    existing["detail"] = "%s — обход: %s" % (
        existing.get("detail") or "",
        advice_for(reason_text),
    )
    if len(str(existing["detail"])) > MAX_ENTRY_CHARS:
        existing["detail"] = str(existing["detail"])[:MAX_ENTRY_CHARS] + "…"

    entries.sort(key=lambda e: (str(e.get("last_seen") or ""), str(e.get("date") or "")))
    evicted = _evict_over_limit(entries, int(max_active or MAX_ACTIVE_RULES), role_name)

    lines = [
        "# Выученные правила роли «%s»" % role_name,
        "",
        "Пишет их движок: строка — один отказ, который эта роль видела.",
        "Дубли по причине схлопываются в счётчик «встреч».",
        "Вытесненные по потолку правила лежат в ``archive/`` (см. ``scripts/agent_rules.py``).",
        "",
    ]
    lines.extend(render_entry(entry) for entry in entries)
    _atomic_write(target, "\n".join(lines).rstrip("\n") + "\n")

    if evicted:
        logger.info(
            "правила роли %s: вытеснено %s правил в архив (потолок %s)",
            role_name,
            len(evicted),
            max_active,
        )
    return existing


def _evict_over_limit(
    entries: List[Dict[str, object]], max_active: int, role: str
) -> List[Dict[str, object]]:
    """Вытеснить самые старые правила в архив.

    Список ``entries`` правится **на месте**: вытесненные из него записи
    возвращаются отдельно, а в активной части остаются только те, что в
    потолке. (Раньше здесь архивировалась копия, а активный файл оставался
    больше потолка — потолок был номинальным.)
    """
    if len(entries) <= max_active:
        return []
    evicted = entries[: len(entries) - max_active]
    del entries[: len(entries) - max_active]
    target = archive_dir(role)
    target.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")
    path = target / ("%s-%s.md" % (stamp, normalize_role(role)))
    header = [
        "# Архив правил роли «%s»" % role,
        "",
        "Вытеснено %s — потолок активных правил (%s). Дата вытеснения: %s."
        % (
            stamp,
            max_active,
            stamp,
        ),
        "Вернуть правило: ``scripts/agent_rules.py restore %s --reason <причина>``." % role,
        "",
    ]
    existing = read_text(path)
    body = "\n".join(render_entry(entry) for entry in evicted)
    _atomic_write(path, (existing + "\n" if existing else "") + "\n".join(header) + body + "\n")
    return evicted


def restore_rule(role: str, reason: str) -> bool:
    """Вернуть правило из архива в активные (по причине)."""
    role_name = normalize_role(role)
    wanted = str(reason or "").strip()
    if not role_name or not wanted:
        return False
    adir = archive_dir(role_name)
    if not adir.exists():
        return False
    restored: Optional[Dict[str, object]] = None
    for path in sorted(adir.glob("*.md")):
        for entry in parse_entries(read_text(path)):
            if str(entry.get("reason") or "") == wanted:
                restored = entry
                break
        if restored is not None:
            break
    if restored is None:
        return False

    entries = load_learned(role_name)
    entries = [e for e in entries if str(e.get("reason") or "") != wanted]
    entries.append(restored)
    entries.sort(key=lambda e: (str(e.get("last_seen") or ""), str(e.get("date") or "")))
    # Возврат из архива не должен пробивать потолок: лишнее уходит обратно в
    # архив (правило остаётся в файле, просто не в активной части).
    _evict_over_limit(entries, MAX_ACTIVE_RULES, role_name)
    lines = [
        "# Выученные правила роли «%s»" % role_name,
        "",
        "Пишет их движок: строка — один отказ, который эта роль видела.",
        "Дубли по причине схлопываются в счётчик «встреч».",
        "Вытесненные по потолку правила лежат в ``archive/`` (см. ``scripts/agent_rules.py``).",
        "",
    ]
    lines.extend(render_entry(entry) for entry in entries)
    _atomic_write(learned_path(role_name), "\n".join(lines).rstrip("\n") + "\n")
    return True


def render_for_prompt(role: str, max_chars: int = MAX_RULES_CHARS) -> str:
    """Блок правил роли для системного промпта.

    Порядок: базовый слой (канон роли) → выученное (что реально падало).
    Потолок по символам: обрезается хвост, факт обрезки пишется в лог —
    это сигнал «пора почистить правила роли».
    """
    role_name = normalize_role(role)
    base = load_base(role_name)
    learned = load_learned(role_name)

    parts: List[str] = []
    if base:
        parts.append("# Правила роли «%s» (канон)\n\n%s" % (role_name, base))
    if learned:
        body = "\n".join(
            "- %s" % str(entry.get("detail") or "").strip()
            for entry in learned
            if entry.get("detail")
        )
        if body:
            parts.append(
                "# Что уже падало у роли «%s» (учтено в этом вызове)\n\n%s" % (role_name, body)
            )

    if not parts:
        return ""

    joined = "\n\n".join(parts)
    if len(joined) > max_chars:
        joined = joined[:max_chars].rstrip()
        logger.warning(
            "правила роли %s: блок > потолка %s символов — обрезан",
            role_name,
            max_chars,
        )
    return joined


def apply_to_prompt(system: str, role: str) -> str:
    """Дописать блок правил роли к системному промпту (ровно один раз)."""
    role_name = normalize_role(role)
    if not role_name:
        return system
    block = render_for_prompt(role_name)
    if not block:
        return system
    marker = "# Правила роли «%s»" % role_name
    if marker in (system or ""):
        return system
    base = (system or "").rstrip()
    if not base:
        return block
    return base + "\n\n" + block


def role_state(role: str) -> Dict[str, object]:
    """Состояние правил роли — для панели и отчётов."""
    role_name = normalize_role(role)
    learned = load_learned(role_name)
    archived = 0
    adir = archive_dir(role_name)
    if adir.exists():
        for path in adir.glob("*.md"):
            archived += len(parse_entries(read_text(path)))
    return {
        "role": role_name,
        "base_exists": base_path(role_name).exists(),
        "base_chars": len(load_base(role_name)),
        "active": len(learned),
        "archived": archived,
        "limit": MAX_ACTIVE_RULES,
        "reasons": sorted(str(e.get("reason") or "") for e in learned),
    }


def all_roles_state() -> List[Dict[str, object]]:
    """Состояние правил всех известных ролей."""
    return [role_state(role) for role in ALL_ROLES]


__all__ = (
    "ALL_ROLES",
    "ADVICE",
    "MAX_ACTIVE_RULES",
    "MAX_RULES_CHARS",
    "ONEOFF_ROLES",
    "PERMANENT_ROLES",
    "SKIP_REASONS",
    "advice_for",
    "all_roles_state",
    "apply_to_prompt",
    "archive_dir",
    "base_path",
    "get_base_dir",
    "get_learned_dir",
    "learned_path",
    "load_base",
    "load_learned",
    "normalize_role",
    "parse_entries",
    "record_failure",
    "render_for_prompt",
    "restore_rule",
    "role_state",
)
