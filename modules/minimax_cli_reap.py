"""Уборка осиротевших процессов MiniMax Code CLI.

**Что это.** Процесс MiniMax Code CLI (``comm`` = ``minimax-code``) **перехватывает
SIGTERM**. Замер 25.11 13:40 на живом вызове: в ``/proc/<pid>/status`` бит сигнала 15
стоит в ``SigCgt`` (пойман), а не в ``SigIgn`` (не проигнорирован). Значит graceful-остановка
юнита его **не убивает**: ``systemctl restart setka-celery-worker`` шлёт SIGTERM всей cgroup,
CLI его перехватывает и продолжает жить.

**Чем это заканчивается.** Родитель CLI — fork-ребёнок Celery-воркера; когда воркер умирает,
CLI остаётся сиротой (его переподбирает init, ``PPid`` = 1) и живёт ещё **~18 минут**,
подрастая до 250–290 МБ RSS. На боксе с 1536 МБ и swap = 0 это съеденная память, а
заканчивается всё ядерным убийством, которое в логах выглядит как «новые отказы движка»:
замер 25.11 — **26** убийств в 08:13:25–08:30:36 после рестарта воркеров, при том что
**все вызовы движка в это окно прошли успешно** (см. [P240]).

**Что делает этот модуль.** Убирает **только осиротевших**: процессы ``minimax-code``, у
которых ``PPid`` = 1. Живой CLI (родитель — fork-ребёнок воркера) не трогаем никогда,
поэтому чужой вызов не прерывается. Сигнал — **SIGKILL**: SIGTERM CLI перехватывает (см.
выше), то есть «мягко» он не выйдет.

**Где вызывается:** перед каждым запуском CLI в движке
(``modules/minimax_engine.py``) и на старте воркера (``tasks/celery_app.py``). Второе важно
не меньше первого: сироты появляются **из-за** рестарта, то есть ровно в тот момент,
когда поднимается новый воркер.

**Чего это не делает.** Не заменяет ``PR_SET_PDEATHSIG`` в движке: тот убирает сироту в
момент смерти родителя, а этот — по факту (и без ``preexec_fn``, который в многопоточных
процессах Python небезопасен). Оба подхода совместимы.

**Windows (переезд боевого контура на локальную машину, P250).** На Windows нет ни
``/proc``, ни «единицы в качестве родителя»: Windows **не переподбирает** осиротевших
процессов — в PEB остаётся ``InheritedFromUniqueProcessId``, то есть PID'ом **умершего**
родителя, а тот PID ещё и переиспользуется. Поэтому признак «родитель умер» здесь другой
и читается через ``psutil``:

* **дерево вызова движка на Windows** (замер 01.12 на боевой машине): движок запускает
  ``mcode.cmd`` как ``.cmd``-файл, поэтому Windows поднимает ``cmd.exe /c mcode.cmd …``,
  а тот — ``node.exe …\\@minimax-ai\\code\\cli.js …``:

  ```
  python.exe (Celery-воркер)
    └─ cmd.exe /c …\\mcode.cmd exec --permission off --output-format json
       │             --output-last-message <файл> --system-prompt-file <файл> …
       └─ node.exe …\\@minimax-ai\\code\\cli.js exec … --output-last-message <файл> …
  ```

  Клиент движка опознаётся по маркеру ``--output-last-message`` (у интерактивных сессий
  агента его нет — там ``--cwd`` и ``--input -``) **плюс** признак клиента MiniMax Code
  в командной строке. Чужое (сессии агента, десктопное приложение) не отбирается.

* **признак «осиротел»**: у корня CLI-дерева (``cmd.exe``) родитель — тот самый воркер;
  если воркер умер, то у ``cmd.exe`` в PEB остаётся его PID, а самого процесса с таким
  PID уже нет ⇒ **родитель умер**. Проверка «процесса с таким PID нет» — это ровно то,
  что делает ``psutil.Process.parent()``, и она **однозначна**: Windows не меняет
  ``InheritedFromUniqueProcessId`` живого процесса, поэтому «родителя нет по PID» и
  «родитель есть, просто его нет в этом списке» — это разные вещи.

  ⚠️ **PID переиспользуется.** Поэтому «родителя нет» проверяется не одним PID, а PID'ом
  **вместе со временем запуска**: если процесс с ``PPid`` создан **позже** нашего, то это
  уже другой процесс, и настоящий родитель мёртв. Ровно это и делает ``psutil.parent()``.

* **что убиваем.** Только процессы с маркером движка из осиротевшего дерева (на Linux —
  один процесс CLI; на Windows — ``cmd.exe``-обёртка и сам ``node.exe`` CLI). Вспомогательные
  процессы дерева (console host, помощники bash) не добиваем: это не клиент движка.

* **Linux не меняется.** Ветка ``/proc`` + ``PPid = 1`` остаётся ровно той же — механизм
  там работает, его снимать нельзя.

**Отказ вместо тишины.** Если признак определить не удалось (``psutil`` нет, список
процессов не прочитан) — это **понятный отказ** в журнале (``status`` = ``unavailable``
+ код причины), а не «нашёл 0 и молча вышел»: молчаливый ноль выглядит как «утечки нет».
"""

from __future__ import annotations

import logging
import os
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: ``comm`` процесса CLI MiniMax Code на боксе.
CLI_COMM = "minimax-code"

#: Корень псевдо-файловой системы процессов.
PROC_ROOT = Path("/proc")

#: ``PPid``, который означает «родителя нет» — процесс осиротевший.
ORPHAN_PPID = 1

#: SIGKILL есть не на всех платформах (в Windows его нет) — там «убить» = TerminateProcess,
#: что и делает ``os.kill(pid, signal.SIGTERM)``. На боксе (Linux) это настоящий SIGKILL.
KILL_SIGNAL = getattr(signal, "SIGKILL", signal.SIGTERM)

#: Платформы, для которых умеет собирать этот модуль.
PLATFORM_LINUX = "linux"
PLATFORM_WINDOWS = "windows"

#: Статус сбора: ``ok`` — признак определён, сбор выполнен.
STATUS_OK = "ok"

#: Статус сбора: ``unavailable`` — признак определить **не удалось**.
#:
#: Это не «нашёл ноль», а поломка механизма: молчаливый ноль читается как «утечки нет».
STATUS_UNAVAILABLE = "unavailable"

#: Коды отказа — что именно помешало определить признак.
REASON_PSUTIL_MISSING = "psutil_missing"
REASON_PROCESS_LIST_UNAVAILABLE = "process_list_unavailable"

#: Маркер вызова **движка** в командной строке CLI.
#:
#: У интерактивных сессий агента его нет (там ``--cwd`` и ``--input -``), у десктопного
#: приложения — тоже. Значит маркер отбирает именно наши вызовы.
ENGINE_MARKER = "--output-last-message"

#: Признаки клиента MiniMax Code в командной строке (регистр не важен).
#:
#: ``mcode.cmd`` — npm-обёртка, которую запускает движок; ``@minimax-ai`` — настоящий
#: клиент (``cli.js``). Вместе с маркером движка это отсекает всё чужое.
CLI_SIGNATURES = ("mcode.cmd", "@minimax-ai", "minimax-ai/code/cli.js")


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _status_field(status: str, field: str) -> str:
    for line in status.splitlines():
        if line.startswith(field + ":"):
            return line.split(":", 1)[1].strip()
    return ""


# ---------------------------------------------------------------------------
# Linux: /proc + PPid = 1. Поведение не менялось (P240) — снимаем только сирот.
# ---------------------------------------------------------------------------


def _scan_linux(proc_root: Path) -> Tuple[List[int], Optional[str]]:
    """Осиротевшие CLI по ``/proc`` — список PID и код отказа (если список не прочитан)."""
    try:
        entries = list(proc_root.iterdir())
    except OSError as exc:
        return [], "%s: %s" % (REASON_PROCESS_LIST_UNAVAILABLE, exc)
    found: List[int] = []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        if _read_text(entry / "comm").strip() != CLI_COMM:
            continue
        status = _read_text(entry / "status")
        if not status:
            continue
        if _status_field(status, "State").startswith("Z"):
            continue
        if _status_field(status, "PPid") != str(ORPHAN_PPID):
            continue
        found.append(int(entry.name))
    return sorted(found), None


def find_orphan_cli_pids(proc_root: Path = PROC_ROOT) -> List[int]:
    """PID процессов ``minimax-code``, чей родитель умер (``PPid`` = 1).

    Зомби пропускаются: они уже мёртвы и ждут, пока их приберёт init, — убивать нечего.
    """
    found, _error = _scan_linux(proc_root)
    return found


def _log_unavailable(reason: str) -> None:
    """Отказ вместо тишины: признак не определён — это надо видеть в журнале."""
    logger.warning(
        "minimax: сбор осиротевших CLI НЕ РАБОТАЕТ — %s: признак «родитель умер» "
        "определить не удалось, утечка процессов не отслеживается",
        reason or "причина неизвестна",
    )


def reap_orphan_cli(
    proc_root: Path = PROC_ROOT,
    *,
    kill: Optional[Callable[[int, int], None]] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Снять осиротевшие процессы CLI. Вернуть отчёт.

    ``kill`` — подставляется в тестах. ``dry_run`` — только посчитать, ничего не убивая.
    """
    killer = kill if kill is not None else os.kill
    pids, error = _scan_linux(proc_root)
    if error is not None:
        _log_unavailable(error)
        return {
            "found": 0,
            "candidates": [],
            "killed": [],
            "errors": [],
            "status": STATUS_UNAVAILABLE,
            "reason": error,
            "platform": PLATFORM_LINUX,
            "orphan_roots": [],
            "skipped_live": [],
        }
    killed: List[int] = []
    errors: List[str] = []
    for pid in pids:
        if dry_run:
            continue
        try:
            # Именно SIGKILL: SIGTERM CLI перехватывает и не умирает.
            killer(pid, KILL_SIGNAL)
            killed.append(pid)
        except ProcessLookupError:
            # Уже мёртв — ничего страшного.
            continue
        except OSError as exc:
            errors.append("%d: %s" % (pid, exc))
    if killed:
        logger.warning(
            "minimax: снято осиротевших CLI-процессов: %s (пережили рестарт воркера)",
            killed,
        )
    if errors:
        logger.warning("minimax: не удалось снять осиротевших CLI: %s", "; ".join(errors))
    return {
        "found": len(pids),
        "candidates": pids,
        "killed": killed,
        "errors": errors,
        "status": STATUS_OK,
        "reason": "",
        "platform": PLATFORM_LINUX,
        "orphan_roots": list(pids),
        "skipped_live": [],
    }


# ---------------------------------------------------------------------------
# Windows: признак «родитель умер» через psutil (P250).
# ---------------------------------------------------------------------------


@dataclass
class _WinProc:
    """Процесс в снимке Windows."""

    pid: int
    ppid: int
    cmdline: str
    create_time: Optional[float]

    @property
    def is_engine_cli(self) -> bool:
        """Клиент MiniMax Code, запущенный **движком** (а не сессией агента)."""
        return _is_engine_cli_cmdline(self.cmdline)


def _is_engine_cli_cmdline(cmdline: str) -> bool:
    """Клиент MiniMax Code, запущенный движком.

    Два признака одновременно: маркер вызова движка (``--output-last-message``) **и**
    признак клиента MiniMax Code в командной строке. Интерактивные сессии агента
    (``--cwd``/``--input -``) и десктопное приложение отбираются первым признаком.
    """
    low = cmdline.lower()
    if ENGINE_MARKER not in low:
        return False
    return any(signature in low for signature in CLI_SIGNATURES)


def _psutil_module() -> Any:
    """Модуль ``psutil`` — или ``None``, если его нет в окружении.

    Импорт ленивый и внутри функции: модуль движка импортируется и скриптами, работающими
    без зависимостей проекта (например, прибором замера потолка кучи).
    """
    try:
        import psutil
    except ImportError:
        return None
    return psutil


def _snapshot_windows(psutil: Any) -> Tuple[Dict[int, _WinProc], Optional[str]]:
    """Снимок процессов Windows: PID → (родитель, командная строка, время запуска)."""
    procs: Dict[int, _WinProc] = {}
    try:
        for proc in psutil.process_iter(["pid", "ppid", "cmdline", "create_time"]):
            try:
                info = proc.info
            except Exception:  # noqa: BLE001 — процесс умер между итерациями
                continue
            pid = info.get("pid")
            if not pid:
                continue
            parts = info.get("cmdline") or []
            procs[int(pid)] = _WinProc(
                pid=int(pid),
                ppid=int(info.get("ppid") or 0),
                cmdline=" ".join(str(part) for part in parts),
                create_time=info.get("create_time"),
            )
    except Exception as exc:  # noqa: BLE001 — список процессов не прочитан
        return {}, "%s: %s" % (REASON_PROCESS_LIST_UNAVAILABLE, exc)
    return procs, None


def _parent_is_dead(procs: Dict[int, _WinProc], pid: int) -> bool:
    """Умер ли родитель процесса.

    Windows **не переподбирает** осиротевших: в PEB остаётся ``InheritedFromUniqueProcessId``
    — PID'ом умершего родителя, — а PID переиспользуется. Поэтому одного PID мало:

    * процесса с таким PID нет ⇒ родитель умер;
    * процесс с таким PID есть, но **создан позже** нашего ⇒ это уже другой процесс
      (PID переиспользован), настоящий родитель умер;
    * процесс с таким PID есть и создан **не позже** ⇒ родитель жив.

    Тот же признак, что у ``psutil.Process.parent()`` — с той же защитой от
    переиспользования PID, только по одному согласованному снимку.
    """
    proc = procs.get(pid)
    if proc is None:
        return True
    if proc.ppid <= 0:
        return True
    parent = procs.get(proc.ppid)
    if parent is None:
        return True
    if parent.create_time is not None and proc.create_time is not None:
        return parent.create_time > proc.create_time
    return False


def _cli_tree_roots(procs: Dict[int, _WinProc]) -> Dict[int, int]:
    """PID клиента движка → корень его CLI-дерева.

    Дерево вызова движка на Windows — это ``cmd.exe`` (обёртка ``mcode.cmd``) и под ним
    ``node.exe`` (сам клиент). Оба несут маркер движка, поэтому корень — верхний из них.
    Родителем корня идёт воркер: **если воркер умер — всё дерево осиротело.**
    """
    roots: Dict[int, int] = {}
    for pid, proc in procs.items():
        if not proc.is_engine_cli:
            continue
        root = pid
        seen = {pid}
        while True:
            parent = procs.get(procs[root].ppid)
            if parent is None or not parent.is_engine_cli or parent.pid in seen:
                break
            root = parent.pid
            seen.add(root)
        roots[pid] = root
    return roots


def _descendants(procs: Dict[int, _WinProc], root: int) -> List[int]:
    """Все потомки процесса (рекурсивно) по снимку."""
    children: Dict[int, List[int]] = {}
    for pid, proc in procs.items():
        children.setdefault(proc.ppid, []).append(pid)
    found: List[int] = []
    stack = [root]
    seen = set()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        found.append(pid)
        stack.extend(children.get(pid, []))
    return sorted(found)


def _depth(procs: Dict[int, _WinProc], pid: int) -> int:
    """Глубина процесса в дереве — чтобы снимать потомков раньше родителей."""
    depth = 0
    seen = {pid}
    current = pid
    while True:
        parent = procs.get(procs[current].ppid)
        if parent is None or parent.pid in seen:
            return depth
        depth += 1
        seen.add(parent.pid)
        current = parent.pid


def _scan_windows(psutil: Any) -> Dict[str, Any]:
    """Разбор снимка Windows: кто осиротел, кто живой, что осталось за рамками."""
    procs, error = _snapshot_windows(psutil)
    if error is not None:
        return {
            "status": STATUS_UNAVAILABLE,
            "reason": error,
            "procs": {},
            "candidates": [],
            "roots": [],
            "live": [],
            "left": [],
        }
    if not procs:
        # Пустой список процессов — это не «утечек нет», а «список не прочитан».
        return {
            "status": STATUS_UNAVAILABLE,
            "reason": REASON_PROCESS_LIST_UNAVAILABLE,
            "procs": {},
            "candidates": [],
            "roots": [],
            "live": [],
            "left": [],
        }

    roots = _cli_tree_roots(procs)
    orphan_roots = sorted({root for root in roots.values() if _parent_is_dead(procs, root)})
    orphan_set = set(orphan_roots)

    candidates: List[int] = []
    live: List[int] = []
    for pid, proc in procs.items():
        if not proc.is_engine_cli:
            continue
        root = roots.get(pid)
        if root is None:
            continue
        if root in orphan_set:
            candidates.append(pid)
        else:
            live.append(pid)

    # Потомки осиротевших корней без маркера движка (console host, помощники bash) —
    # это не клиент движка, их не снимаем, но показываем в отчёте.
    left: List[int] = []
    for root in orphan_roots:
        for pid in _descendants(procs, root):
            if pid not in candidates and not procs[pid].is_engine_cli:
                left.append(pid)

    return {
        "status": STATUS_OK,
        "reason": "",
        "procs": procs,
        "candidates": sorted(candidates),
        "roots": orphan_roots,
        "live": sorted(live),
        "left": sorted(left),
    }


def find_orphan_cli_pids_windows(psutil_module: Any = None) -> List[int]:
    """PID клиентов MiniMax Code, чей родитель умер (Windows).

    В отличие от Linux, где «осиротел» — это ``PPid`` = 1, на Windows признак другой:
    родитель (воркер) умер ⇒ его PID в PEB остался, а самого процесса уже нет.
    """
    psutil = psutil_module if psutil_module is not None else _psutil_module()
    if psutil is None:
        return []
    scan = _scan_windows(psutil)
    if scan["status"] != STATUS_OK:
        return []
    return list(scan["candidates"])


def _verify_before_kill(psutil: Any, procs: Dict[int, _WinProc], pid: int) -> Tuple[bool, str]:
    """Страховка перед завершением: это тот же процесс и тот же клиент.

    Две проверки:

    1. **PID не переиспользован** — время запуска живого процесса совпадает со снимком.
    2. **это всё ещё клиент движка** — командная строка несёт маркер ``--output-last-message``.
    """
    snapshot = procs.get(pid)
    if snapshot is None:
        return False, "процесса нет в снимке"
    try:
        live = psutil.Process(pid)
    except Exception as exc:  # noqa: BLE001 — процесс умер или его не открыть
        return False, "процесс не открывается: %s" % exc
    if snapshot.create_time is not None:
        try:
            live_create_time = live.create_time()
        except Exception as exc:  # noqa: BLE001
            return False, "не читается время запуска: %s" % exc
        if abs(live_create_time - snapshot.create_time) > 0.001:
            return False, "PID переиспользован — процесс создан позже"
    try:
        cmdline = " ".join(live.cmdline() or [])
    except Exception:  # noqa: BLE001 — командная строка может быть недоступна
        cmdline = ""
    if cmdline and not _is_engine_cli_cmdline(cmdline):
        return False, "командная строка изменилась — это не клиент движка"
    return True, ""


def reap_orphan_cli_windows(
    *,
    kill: Optional[Callable[[int, int], None]] = None,
    dry_run: bool = False,
    psutil_module: Any = None,
) -> Dict[str, Any]:
    """Снять осиротевшие процессы CLI на Windows. Вернуть отчёт.

    ``kill`` — подставляется в тестах. ``dry_run`` — только посчитать, ничего не убивая.
    """
    killer = kill if kill is not None else os.kill
    psutil = psutil_module if psutil_module is not None else _psutil_module()
    if psutil is None:
        error = REASON_PSUTIL_MISSING
        _log_unavailable(error)
        return {
            "found": 0,
            "candidates": [],
            "killed": [],
            "errors": [],
            "status": STATUS_UNAVAILABLE,
            "reason": error,
            "platform": PLATFORM_WINDOWS,
            "orphan_roots": [],
            "skipped_live": [],
            "left": [],
        }

    scan = _scan_windows(psutil)
    if scan["status"] != STATUS_OK:
        _log_unavailable(scan["reason"])
        return {
            "found": 0,
            "candidates": [],
            "killed": [],
            "errors": [],
            "status": STATUS_UNAVAILABLE,
            "reason": scan["reason"],
            "platform": PLATFORM_WINDOWS,
            "orphan_roots": [],
            "skipped_live": [],
            "left": [],
        }

    procs = scan["procs"]
    candidates = list(scan["candidates"])
    killed: List[int] = []
    errors: List[str] = []
    # Потомков снимаем раньше родителей: на Windows убийство родителя детей не уносит
    # (замер 01.12: после TerminateProcess(cmd.exe) процесс node.exe продолжал жить).
    for pid in sorted(candidates, key=lambda item: -_depth(procs, item)):
        if dry_run:
            continue
        ok, why = _verify_before_kill(psutil, procs, pid)
        if not ok:
            errors.append("%d: %s" % (pid, why))
            continue
        try:
            killer(pid, KILL_SIGNAL)
            killed.append(pid)
        except ProcessLookupError:
            # Уже мёртв — ничего страшного.
            continue
        except OSError as exc:
            errors.append("%d: %s" % (pid, exc))
    if killed:
        logger.warning(
            "minimax: снято осиротевших CLI-процессов: %s (пережили рестарт воркера)",
            killed,
        )
    if errors:
        logger.warning("minimax: не удалось снять осиротевших CLI: %s", "; ".join(errors))
    return {
        "found": len(candidates),
        "candidates": candidates,
        "killed": killed,
        "errors": errors,
        "status": STATUS_OK,
        "reason": "",
        "platform": PLATFORM_WINDOWS,
        "orphan_roots": list(scan["roots"]),
        "skipped_live": list(scan["live"]),
        "left": list(scan["left"]),
    }


# ---------------------------------------------------------------------------
# Диспетчер платформы — его зовут места вызова (движок и старт воркера).
# ---------------------------------------------------------------------------


def current_platform() -> str:
    """Платформа, на которой работает модуль."""
    return PLATFORM_WINDOWS if os.name == "nt" else PLATFORM_LINUX


def reap_orphan_cli_platform(
    *,
    kill: Optional[Callable[[int, int], None]] = None,
    dry_run: bool = False,
    platform: Optional[str] = None,
) -> Dict[str, Any]:
    """Снять осиротевшие CLI на текущей платформе.

    Linux — по ``/proc`` (``PPid`` = 1), Windows — по ``psutil`` (родитель умер).
    Признак различается по платформам, но обе величины верные: и там, и здесь
    снимается **только** процесс, чей родитель умер.
    """
    plat = platform or current_platform()
    if plat == PLATFORM_WINDOWS:
        return reap_orphan_cli_windows(kill=kill, dry_run=dry_run)
    return reap_orphan_cli(kill=kill, dry_run=dry_run)
