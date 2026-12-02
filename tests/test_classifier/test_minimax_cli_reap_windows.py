"""Сбор осиротевших CLI на Windows: признак «процесс пережил своего родителя» (P250).

Linux-часть сборщика не менялась (её тесты — в соседнем файле
``test_minimax_cli_reap.py``). Здесь — Windows: почему «родитель умер» читается иначе
и почему живой процесс агента не должен быть убит.

**Замер 01.12 на боевой машине (дерево вызова движка):**

    python.exe (Celery-воркер)
      └─ cmd.exe /c …\\mcode.cmd exec --permission off --output-format json
         │             --output-last-message <файл> --system-prompt-file <файл> …
         └─ node.exe …\\@minimax-ai\\code\\cli.js exec … --output-last-message <файл> …

Windows **не переподбирает** осиротевших процессов: в PEB остаётся PID умершего
родителя, поэтому «родитель умер» — это «процесса с таким PID больше нет», а ещё и
«процесс с таким PID создан позже» (PID переиспользован).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from modules import minimax_cli_reap as reap

# ---------------------------------------------------------------------------
# Поддельный psutil: снимок процессов задаётся тестом, никакой реальной машины.
# ---------------------------------------------------------------------------


class _FakeProcess:
    """Процесс в поддельном снимке Windows.

    ``create_time`` — то, что видно в **снимке**; ``live_create_time`` — то, что вернёт
    ``Process(pid).create_time()`` **сейчас**. Расхождение между ними — это ровно
    «PID переиспользован».
    """

    def __init__(
        self,
        pid: int,
        ppid: int,
        cmdline: List[str],
        create_time: float,
        name: str = "node.exe",
    ) -> None:
        self.pid = pid
        self.ppid = ppid
        self._cmdline = list(cmdline)
        self._create_time = create_time
        self.live_create_time = create_time
        self._name = name

    @property
    def info(self) -> Dict[str, Any]:
        return {
            "pid": self.pid,
            "ppid": self.ppid,
            "cmdline": list(self._cmdline),
            "create_time": self._create_time,
            "name": self._name,
        }

    def cmdline(self) -> List[str]:
        return list(self._cmdline)

    def create_time(self) -> float:
        return self.live_create_time


class _FakePsutil:
    """Минимальный ``psutil``: ``process_iter`` и ``Process``."""

    class NoSuchProcess(Exception):
        pass

    class AccessDenied(Exception):
        pass

    def __init__(self, procs: Optional[List[_FakeProcess]] = None, boom: bool = False) -> None:
        self._procs = {proc.pid: proc for proc in (procs or [])}
        self._boom = boom

    def process_iter(self, attrs: Any = None) -> Any:
        if self._boom:
            raise OSError("список процессов недоступен")
        return list(self._procs.values())

    def Process(self, pid: int) -> _FakeProcess:  # noqa: N802 — как в psutil
        if pid not in self._procs:
            raise self.NoSuchProcess(pid)
        return self._procs[pid]


# ---------------------------------------------------------------------------
# Образцы командных строк
# ---------------------------------------------------------------------------

#: Вызов **движка**: маркер ``--output-last-message`` есть.
ENGINE_CMD = [
    "C:\\windows\\system32\\cmd.exe",
    "/c",
    "C:\\app\\npm\\mcode.cmd",
    "exec",
    "--permission",
    "off",
    "--output-format",
    "json",
    "--output-last-message",
    "C:\\tmp\\minimax-abc\\answer.json",
    "--system-prompt-file",
    "C:\\tmp\\minimax-abc\\system.txt",
    "--max-steps",
    "8",
    "--mode",
    "plan",
    "--timeout",
    "180s",
]

#: Клиент MiniMax Code под обёрткой ``cmd.exe`` — тоже вызов движка.
ENGINE_NODE_CMD = [
    "node",
    "C:\\app\\npm\\node_modules\\@minimax-ai\\code\\cli.js",
    "exec",
    "--permission",
    "off",
    "--output-format",
    "json",
    "--output-last-message",
    "C:\\tmp\\minimax-abc\\answer.json",
]

#: Интерактивная сессия агента: маркера движка нет (там ``--cwd`` и ``--input -``).
AGENT_SESSION_CMD = [
    "C:\\windows\\system32\\cmd.exe",
    "/c",
    "C:\\app\\npm\\mcode.cmd",
    "exec",
    "--cwd",
    "D:\\repo\\project",
    "--input",
    "-",
]


#: Состояния родителя (воркера) в дереве вызова движка.
WORKER_ALIVE = "alive"  # воркер жив — клиент не осиротел
WORKER_DEAD = "dead"  # воркер умер — его PID в снимке нет вовсе
WORKER_REUSED = "reused"  # воркер умер, его PID занял другой процесс (создан позже)


def _tree(worker: str = WORKER_ALIVE) -> List[_FakeProcess]:
    """Дерево вызова движка: воркер → ``cmd.exe`` → ``node.exe`` (клиент)."""
    procs = [
        _FakeProcess(200, 100, ENGINE_CMD, 1000.0, name="cmd.exe"),
        _FakeProcess(201, 200, ENGINE_NODE_CMD, 1001.0, name="node.exe"),
    ]
    if worker == WORKER_ALIVE:
        procs.append(_FakeProcess(100, 1, ["python", "-m", "celery"], 900.0, name="python.exe"))
    elif worker == WORKER_REUSED:
        # тот же PID, но процесс создан ПОЗЖЕ клиента ⇒ настоящий родитель умер
        procs.append(_FakeProcess(100, 1, ["other.exe"], 2000.0, name="other.exe"))
    return procs


# ---------------------------------------------------------------------------
# Признак «осиротел»
# ---------------------------------------------------------------------------


def test_windows_orphan_cli_is_found() -> None:
    """Воркер умер — клиент движка найден (и найдены обе части дерева)."""
    psutil = _FakePsutil(_tree(WORKER_DEAD))

    found = reap.find_orphan_cli_pids_windows(psutil)

    assert found == [200, 201]


def test_windows_live_cli_is_not_touched() -> None:
    """Воркер жив — клиент движка не осиротел, его не трогаем."""
    psutil = _FakePsutil(_tree(WORKER_ALIVE))

    report = reap.reap_orphan_cli_windows(psutil_module=psutil, kill=lambda pid, sig: None)

    assert report["found"] == 0
    assert report["candidates"] == []
    assert report["killed"] == []
    assert report["status"] == reap.STATUS_OK
    # живые клиенты показаны в отчёте — их видно, что не убиты
    assert report["skipped_live"] == [200, 201]


def test_windows_reused_pid_is_treated_as_orphan() -> None:
    """PID умершего родителя занят **другим** процессом ⇒ родитель умер.

    Без проверки времени запуска такой PID выглядел бы как живой родитель, и
    утечка копилась бы незамеченной (или, наоборот, живой процесс убивался бы).
    """
    psutil = _FakePsutil(_tree(WORKER_REUSED))

    found = reap.find_orphan_cli_pids_windows(psutil)

    assert found == [200, 201]


def test_windows_agent_session_is_never_touched() -> None:
    """Живой процесс агента (интерактивная сессия) не сборщик не трогает.

    У сессии агента нет маркера движка (``--output-last-message``) — даже если её
    родитель умер. Это и есть «процесс агента не убит никогда».
    """
    psutil = _FakePsutil(
        [
            _FakeProcess(300, 999, AGENT_SESSION_CMD, 1000.0, name="cmd.exe"),
            _FakeProcess(301, 300, AGENT_SESSION_CMD, 1001.0, name="node.exe"),
        ]
    )
    killed: List[int] = []

    report = reap.reap_orphan_cli_windows(
        psutil_module=psutil, kill=lambda pid, sig: killed.append(pid)
    )

    assert report["found"] == 0
    assert report["candidates"] == []
    assert report["killed"] == []
    assert killed == []


def test_windows_other_processes_are_ignored() -> None:
    """Чужие процессы (воркер, БД, браузер) не отбираются."""
    psutil = _FakePsutil(
        [
            _FakeProcess(100, 1, ["python", "-m", "celery"], 900.0, name="python.exe"),
            _FakeProcess(400, 1, ["postgres"], 900.0, name="postgres.exe"),
            _FakeProcess(401, 1, ["browser.exe", "--type=renderer"], 900.0, name="browser.exe"),
        ]
    )

    assert reap.find_orphan_cli_pids_windows(psutil) == []


# ---------------------------------------------------------------------------
# Сбор: что именно снимается
# ---------------------------------------------------------------------------


def test_windows_reap_kills_orphan_tree_but_not_live_one() -> None:
    """Снимаем осиротевшее дерево, живое дерево агента не трогаем."""
    procs = _tree(WORKER_DEAD)
    # рядом — живой вызов движка другого (не умершего) воркера
    procs.append(_FakeProcess(210, 110, ENGINE_CMD, 1100.0, name="cmd.exe"))
    procs.append(_FakeProcess(211, 110, ENGINE_NODE_CMD, 1101.0, name="node.exe"))
    procs.append(_FakeProcess(110, 1, ["python", "-m", "celery"], 1050.0, name="python.exe"))
    psutil = _FakePsutil(procs)
    killed: List[int] = []

    report = reap.reap_orphan_cli_windows(
        psutil_module=psutil, kill=lambda pid, sig: killed.append(pid)
    )

    assert sorted(report["candidates"]) == [200, 201]
    assert sorted(report["killed"]) == [200, 201]
    assert sorted(killed) == [200, 201]
    # живое дерево не тронуто
    assert 210 not in killed
    assert 211 not in killed
    assert sorted(report["skipped_live"]) == [210, 211]


def test_windows_reap_kills_children_before_parents() -> None:
    """Потомка снимаем раньше родителя: на Windows убийство родителя детей не уносит."""
    psutil = _FakePsutil(_tree(WORKER_DEAD))
    killed: List[int] = []

    report = reap.reap_orphan_cli_windows(
        psutil_module=psutil, kill=lambda pid, sig: killed.append(pid)
    )

    assert killed == [201, 200]
    assert report["killed"] == [201, 200]


def test_windows_reap_dry_run_kills_nothing() -> None:
    psutil = _FakePsutil(_tree(WORKER_DEAD))
    killed: List[int] = []

    report = reap.reap_orphan_cli_windows(
        psutil_module=psutil, kill=lambda pid, sig: killed.append(pid), dry_run=True
    )

    assert report["found"] == 2
    assert report["candidates"] == [200, 201]
    assert report["killed"] == []
    assert killed == []


def test_windows_reap_survives_dead_process() -> None:
    """Процесс умер между поиском и убийством — это не ошибка."""
    psutil = _FakePsutil(_tree(WORKER_DEAD))

    def _kill(pid: int, sig: int) -> None:
        raise ProcessLookupError(pid)

    report = reap.reap_orphan_cli_windows(psutil_module=psutil, kill=_kill)

    assert report["found"] == 2
    assert report["killed"] == []
    assert report["errors"] == []


def test_windows_reap_reports_permission_error() -> None:
    psutil = _FakePsutil(_tree(WORKER_DEAD))

    def _kill(pid: int, sig: int) -> None:
        raise PermissionError("denied")

    report = reap.reap_orphan_cli_windows(psutil_module=psutil, kill=_kill)

    assert report["killed"] == []
    assert report["errors"] == ["201: denied", "200: denied"]


def test_windows_reap_skips_reused_pid_before_kill() -> None:
    """Перед убийством перепроверяем: тот ли это процесс (PID мог переиспользоваться)."""
    procs = _tree(WORKER_DEAD)
    psutil = _FakePsutil(procs)
    # процесс 201 «переродился» — время запуска другое
    psutil._procs[201].live_create_time = 9999.0
    killed: List[int] = []

    report = reap.reap_orphan_cli_windows(
        psutil_module=psutil, kill=lambda pid, sig: killed.append(pid)
    )

    assert 201 not in killed
    assert report["errors"] == ["201: PID переиспользован — процесс создан позже"]
    assert killed == [200]


# ---------------------------------------------------------------------------
# Отказ вместо тишины
# ---------------------------------------------------------------------------


def test_windows_unavailable_when_psutil_missing(monkeypatch) -> None:
    """Нет ``psutil`` — понятный отказ, а не «нашёл 0 и молча вышел»."""
    monkeypatch.setattr(reap, "_psutil_module", lambda: None)

    report = reap.reap_orphan_cli_windows()

    assert report["status"] == reap.STATUS_UNAVAILABLE
    assert report["reason"] == reap.REASON_PSUTIL_MISSING
    assert report["found"] == 0
    assert report["killed"] == []


def test_windows_unavailable_when_process_list_unreadable() -> None:
    """Список процессов не прочитан — отказ, а не «утечек нет»."""
    psutil = _FakePsutil(boom=True)

    report = reap.reap_orphan_cli_windows(psutil_module=psutil)

    assert report["status"] == reap.STATUS_UNAVAILABLE
    assert report["reason"].startswith(reap.REASON_PROCESS_LIST_UNAVAILABLE)


def test_windows_unavailable_is_logged(caplog) -> None:
    """Отказ виден в журнале — иначе поломка сборщика выглядит как «утечки нет»."""
    psutil = _FakePsutil(boom=True)

    with caplog.at_level("WARNING"):
        reap.reap_orphan_cli_windows(psutil_module=psutil)

    assert any("НЕ РАБОТАЕТ" in record.message for record in caplog.records)


def test_linux_unavailable_when_proc_root_unreadable(tmp_path) -> None:
    """Linux-ветка тоже не молчит, если список процессов не прочитан."""
    report = reap.reap_orphan_cli(tmp_path / "нет-такого")

    assert report["status"] == reap.STATUS_UNAVAILABLE
    assert report["reason"].startswith(reap.REASON_PROCESS_LIST_UNAVAILABLE)
    assert report["platform"] == reap.PLATFORM_LINUX


# ---------------------------------------------------------------------------
# Диспетчер платформы
# ---------------------------------------------------------------------------


def test_platform_dispatcher_uses_linux_on_linux(monkeypatch) -> None:
    monkeypatch.setattr(reap, "current_platform", lambda: reap.PLATFORM_LINUX)

    report = reap.reap_orphan_cli_platform()

    assert report["platform"] == reap.PLATFORM_LINUX


def test_platform_dispatcher_uses_windows_on_windows(monkeypatch) -> None:
    monkeypatch.setattr(reap, "current_platform", lambda: reap.PLATFORM_WINDOWS)

    # dry_run: тест не должен снимать процессы живой машины
    report = reap.reap_orphan_cli_platform(dry_run=True)

    assert report["platform"] == reap.PLATFORM_WINDOWS


def test_current_platform_follows_os() -> None:
    import os

    expected = reap.PLATFORM_WINDOWS if os.name == "nt" else reap.PLATFORM_LINUX
    assert reap.current_platform() == expected


@pytest.mark.parametrize("platform_name", [reap.PLATFORM_LINUX, reap.PLATFORM_WINDOWS])
def test_platform_dispatcher_never_raises(platform_name: str) -> None:
    """Диспетчер не бросает: поломка уборки не должна ронять вызов движка."""
    # dry_run: тест не должен снимать процессы живой машины
    report = reap.reap_orphan_cli_platform(platform=platform_name, dry_run=True)

    assert report["status"] in (reap.STATUS_OK, reap.STATUS_UNAVAILABLE)
