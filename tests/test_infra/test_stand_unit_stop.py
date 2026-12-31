"""Сторож процедуры остановки юнитов локального стенда.

Класс отказа, который здесь ловится: **остановка задачи планировщика не
останавливает приложение.** Задача поднимает цепочку
wscript → cmd → powershell → python, и ``Stop-ScheduledTask`` снимает только
верхушку: python-потомок переживает остановку и остаётся сиротой — держит
порт 8000 (веб) или забирает задачи из очереди (воркер). Следующий
``Start-ScheduledTask`` поднимает **второй** экземпляр рядом с первым.

Живой замер 26.11: после рестарта в 22:40 на каждую очередь висело по два
воркера (09:58 и 22:40), правки #1297/#1306 в бою не работали (работали
старые процессы, поднятые до мержей), а к вечеру у веба накопилось 11
экземпляров (P255).

Поэтому тест держит три вещи:

1. **Каждый зарегистрированный юнит умеет остановиться.** Новый юнит в
   ``register-scheduled-tasks.ps1`` без сигнатуры в ``stop-unit.ps1`` — это
   юнит, который нельзя перезапустить: остановка задачи его не убьёт.
2. **Сигнатуры не пересекаются.** Очереди ``celery`` и ``wave,digest``
   различаются только значением ``--queues``; если регулярка для ``celery``
   начнёт матчить ``wave,digest``, остановка одного воркера убьёт другой.
3. **Проба супервизора не вернулась к 5 секундам.** Именно таймаут 5 с при
   ответе веба в 229 с породил шторм из 11 экземпляров (P255): супервизор
   считал живой веб мёртвым и поднимал новый каждые 30 секунд.
4. **Воркеры не вернулись к пулу `solo`.** При `solo` ETA-задачу исполняет
   поток таймера celery, а обычные — главный поток; оба зовут общий
   персистентный event-loop, и он оказывается занят другим потоком (P253).
   Пул `threads` это убирает: тела задач исполняют потоки пула.
5. **У волнового юнита два слота.** На проде очередь `wave` обслуживают оба
   воркера (ADR-0022); на стенде очередь забирает один юнит, и один слот
   означает «сводка съела вечер, волны протухли» (P233, P234).

Канон — ``infra/windows/stop-unit.ps1``, ``infra/windows/common.ps1``,
``infra/windows/register-scheduled-tasks.ps1``.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
REGISTER = REPO_ROOT / "infra" / "windows" / "register-scheduled-tasks.ps1"
STOP_SCRIPT = REPO_ROOT / "infra" / "windows" / "stop-unit.ps1"
COMMON = REPO_ROOT / "infra" / "windows" / "common.ps1"
UNIT_ROLES = REPO_ROOT / "infra" / "windows" / "unit_roles.ps1"
START_WEB = REPO_ROOT / "infra" / "windows" / "start-web.ps1"
START_WORKER = REPO_ROOT / "infra" / "windows" / "start-worker.ps1"
START_WAVE_WORKER = REPO_ROOT / "infra" / "windows" / "start-wave-worker.ps1"
START_ADS_WORKER = REPO_ROOT / "infra" / "windows" / "start-ads-worker.ps1"

#: Юнит в реестре задач: @{ Name = "setka"; Script = "start-web.ps1"; ... }
UNIT_ENTRY = re.compile(r'@\{\s*Name\s*=\s*"(?P<name>[^"]+)"')

#: Сигнатура в стоп-скрипте: "setka" = "uvicorn\s+main:app"
SIGNATURE = re.compile(r'^\s*"(?P<unit>[^"]+)"\s*=\s*"(?P<pattern>[^"]+)"', re.MULTILINE)

#: Проба супервизора: param([int]$Port = 8000, [int]$TimeoutSec = 5)
HEALTH_TIMEOUT = re.compile(r"function\s+Test-StandWebHealth\s*\{.*?\$TimeoutSec\s*=\s*(\d+)", re.S)

#: Примеры командных строк процессов — как их видит CIM на живой машине.
SAMPLE_COMMAND_LINES: Dict[str, str] = {
    "setka": (
        '"D:\\valstan\\REPO\\sarafan\\venv\\Scripts\\python.exe" -m uvicorn main:app '
        "--host 127.0.0.1 --port 8000 --workers 1"
    ),
    "setka-celery-worker": (
        '"D:\\valstan\\REPO\\sarafan\\venv\\Scripts\\python.exe" -m celery -A celery_app worker '
        "--loglevel=info --queues=celery --concurrency=2 --pool=threads --hostname=celery@PC79"
    ),
    "setka-celery-worker-wave": (
        '"D:\\valstan\\REPO\\sarafan\\venv\\Scripts\\python.exe" -m celery -A celery_app worker '
        "--loglevel=info --queues=wave,digest --concurrency=4 --pool=threads --hostname=wave@PC79"
    ),
    "setka-celery-worker-ads": (
        '"D:\\valstan\\REPO\\sarafan\\venv\\Scripts\\python.exe" -m celery -A celery_app worker '
        "--loglevel=info --queues=ads --concurrency=1 --pool=threads --hostname=ads@PC79"
    ),
    "setka-celery-beat": (
        '"D:\\valstan\\REPO\\sarafan\\venv\\Scripts\\python.exe" -m celery -A celery_app beat '
        "--loglevel=info --pidfile=D:\\valstan\\REPO\\sarafan\\logs\\celery-beat.pid"
    ),
    "setka-vk-bot": (
        '"D:\\valstan\\REPO\\sarafan\\venv\\Scripts\\python.exe" scripts\\vk_bot_daemon.py'
    ),
    "setka-radar-intake": (
        '"D:\\valstan\\REPO\\sarafan\\venv\\Scripts\\python.exe" scripts\\radar_intake_daemon.py'
    ),
}


def _registered_units() -> List[str]:
    text = REGISTER.read_text(encoding="utf-8")
    return [match.group("name") for match in UNIT_ENTRY.finditer(text)]


def _signatures() -> Dict[str, str]:
    """Сигнатуры из блока ``$UnitPatterns = [ordered]@{ … }``."""
    text = STOP_SCRIPT.read_text(encoding="utf-8")
    start = text.index("$UnitPatterns = [ordered]@{")
    end = text.index("}", start)
    block = text[start:end]
    return {match.group("unit"): match.group("pattern") for match in SIGNATURE.finditer(block)}


def test_every_registered_unit_can_be_stopped() -> None:
    """Новый юнит без сигнатуры — юнит, который нельзя остановить."""
    registered = set(_registered_units())
    signatures = set(_signatures())
    missing = sorted(registered - signatures)
    assert not missing, f"юниты без сигнатуры в stop-unit.ps1: {missing}"


def test_no_signature_without_a_registered_unit() -> None:
    """Сигнатура без юнита — мёртвая ветка: её никто не вызовет."""
    registered = set(_registered_units())
    extra = sorted(set(_signatures()) - registered)
    assert not extra, f"сигнатуры без зарегистрированного юнита: {extra}"


def test_signatures_do_not_overlap() -> None:
    """Сигнатура одного юнита не должна ловить процессы другого."""
    signatures = _signatures()
    for unit, command_line in SAMPLE_COMMAND_LINES.items():
        assert unit in signatures, f"нет примера сигнатуры для {unit}"
    for unit, pattern in signatures.items():
        for other_unit, command_line in SAMPLE_COMMAND_LINES.items():
            matched = re.search(pattern, command_line) is not None
            if unit == other_unit:
                assert matched, f"сигнатура {unit} не ловит собственный процесс: {pattern}"
            else:
                assert not matched, (
                    f"сигнатура {unit} ловит процесс {other_unit}: {pattern!r} "
                    f"матчит {command_line!r}"
                )


def test_supervisor_health_timeout_is_not_back_to_five_seconds() -> None:
    """Таймаут 5 с породил шторм из 11 экземпляров (P255) — вернуться нельзя."""
    match = HEALTH_TIMEOUT.search(COMMON.read_text(encoding="utf-8"))
    assert match, "не найден таймаут Test-StandWebHealth"
    timeout = int(match.group(1))
    assert (
        timeout >= 30
    ), f"проба супервизора снова короче ответа веба на тесной машине: {timeout} с"


def test_supervisor_decides_by_port_not_only_by_health() -> None:
    """Сокет живёт дольше ответа: «порт занят» — главный признак, что не плодить."""
    assert "function Test-StandPortListening" in COMMON.read_text(
        encoding="utf-8"
    ), "в common.ps1 нет проверки «порт держит живой процесс»"
    web = START_WEB.read_text(encoding="utf-8")
    assert (
        "Test-StandPortListening" in web
    ), "супервизор веба не смотрит на порт — шторм экземпляров вернётся (P255)"


def test_workers_do_not_use_solo_pool() -> None:
    """Пул `solo` на Windows = ETA-задачи в потоке таймера = P253.

    Живой замер 27.11 06:47: держателем общего event-loop был поток ETA-таймера
    celery (`Timer-1`), и из-за отказа падали лента хаба и мама волны. При
    пуле `threads` тела задач исполняют потоки пула, а таймер только раздаёт
    ETA-задачи. A/B-проба: `solo` — 16 коллизий и 24 отказа из 246 задач,
    `threads` — 0 и 0.
    """
    for script in (START_WORKER, START_WAVE_WORKER, START_ADS_WORKER):
        text = script.read_text(encoding="utf-8")
        assert (
            '$Pool = "solo"' not in text
        ), f"{script.name}: пул solo вернулся — коллизии общего event-loop (P253) вернутся"
        assert (
            '$Pool = "threads"' in text
        ), f"{script.name}: пул воркера не threads — ETA-задачи снова у таймера"


def test_wave_worker_has_several_publication_slots() -> None:
    """У публикационного слота волн должно быть НЕСКОЛЬКО мест.

    На проде очередь `wave` обслуживают оба воркера
    (`--queues=celery,wave,digest` и `--queues=wave,digest`) — ADR-0022. На
    стенде очередь `wave` забирает один юнит, поэтому слоты берутся
    concurrency'ем пула. Замер 27.11: задача региона — 24,7 с, веер сводки —
    1–3 мин на регион; с одним слотом сводка забирает слот на часы и волны
    уходят в «кладбище» по сроку (26.11: волны 22:00 / 22:20 / 22:50 утрачены).

    ⚠️ **02.12: два слота → четыре.** Прежние два — это лимит бокса (ядро одно,
    1536 МБ RAM). На боевой машине 8 логических CPU и 15,8 ГБ RAM, а объём
    волн большой: 84 региона × 2 темы ≈ 170 волн, и при двух слотах разбор
    занимал ~4 часа (замер 02.12: очередь волн доходила до 172).
    """
    text = START_WAVE_WORKER.read_text(encoding="utf-8")
    assert "[int]$Concurrency = 4" in text, (
        "у волнового воркера меньше четырёх слотов — разбор очереди волн "
        "растянется на часы (P233, P234)"
    )
    assert (
        '"--concurrency=$Concurrency"' in text
    ), "параметр concurrency не проброшен в командную строку воркера"


def test_main_worker_has_more_than_one_slot() -> None:
    """У основного воркера тоже больше одного слота.

    Один слот — это лимит бокса (ядро одно, 1536 МБ RAM), а не смысл очереди:
    задачи ждали друг друга часами, и волны уходили в «кладбище» по сроку
    (ADR-0020, ADR-0022). На боевой машине 02.12 поднято до двух.

    ⚠️ Конкурентность воркеров обязана быть не больше числа слотов движка
    (``MINIMAX_CLI_MAX_CONCURRENT``): иначе лишние потоки упрутся в занятый
    слот CLI и уйдут в платный DeepSeek (P277).
    """
    text = START_WORKER.read_text(encoding="utf-8")
    assert (
        "[int]$Concurrency = 2" in text
    ), "у основного воркера один слот — задачи будут ждать друг друга часами (ADR-0020, ADR-0022)"
    assert (
        '"--concurrency=$Concurrency"' in text
    ), "параметр concurrency не проброшен в командную строку воркера"


# ── P302: супервизор нельзя снимать как «лишний экземпляр» ──────────────────
#
# Инцидент 22.12: `stop-unit.ps1` после старта веба считал экземплярами **все**
# процессы юнита и снимал «лишние» по дате создания. Держатель порта 8000 —
# процесс сессии 0, командная строка не читается, дата пустая ⇒ пустая дата
# вставала первой, «старейшим» оказывался держатель порта, а **супервизор**
# снимался как лишний. Юнит оставался без менеджера: задача в состоянии
# `Ready`, порт не слушается, health не отвечает. Контур лежал ~10 минут.

#: Прогон правила снятия лишних. Только ASCII: PS 5.1 читает .ps1 без BOM как
#: ANSI, и кириллица в проверке молча перестаёт совпадать.
#:
#: Подключается **unit_roles.ps1**, а не common.ps1: у common.ps1 есть
#: привязка к корню репозитория (виндовий путь), и на Linux он не грузится —
#: правило проверялось бы только на Windows-машине владельца.
_PS_PROBE = """
$ErrorActionPreference = 'Stop'
. '{roles}'
$now = Get-Date
$mk = {{ param($id, $date, $role)
    [PSCustomObject]@{{ ProcessId = $id; CreationDate = $date; Role = $role }} }}
$supervisor = & $mk 10 $now 'wrapper'
$service    = & $mk 11 $now.AddSeconds(1) 'service'
$holder     = & $mk 12 $null 'holder'
$old        = & $mk 20 $now 'service'
$new        = & $mk 21 $now.AddSeconds(5) 'service'
$a = @(Select-UnitExtraInstances -Processes @($supervisor, $service))
$b = @(Select-UnitExtraInstances -Processes @($supervisor, $holder))
$c = @(Select-UnitExtraInstances -Processes @($old, $new))
$d = @(Select-UnitExtraInstances -Processes @($old, $holder))
"supervisor=$($a.Count) session0=$($b.Count) duplicate=$($c.Count)"
if ($c.Count -gt 0) {{ "duplicate_pid=$($c[0].ProcessId)" }}
"holder_extra=$($d.Count)"
if ($d.Count -gt 0) {{ "holder_extra_pid=$($d[0].ProcessId)" }}
"role_powershell=$(Get-UnitProcessRole -ImageName 'powershell.exe')"
"role_python=$(Get-UnitProcessRole -ImageName 'python.exe')"
"pid_ok=$(ConvertTo-UnitPid -Text ' 12345 ')"
"pid_bad=$(ConvertTo-UnitPid -Text 'not-a-pid')"
"pid_zero=$(ConvertTo-UnitPid -Text '0')"
"supervisor_powershell=$(Test-UnitSupervisorProcessName -ImageName 'powershell.exe')"
"supervisor_pwsh=$(Test-UnitSupervisorProcessName -ImageName 'pwsh')"
"supervisor_python=$(Test-UnitSupervisorProcessName -ImageName 'python.exe')"
"""


def _powershell_exe() -> Optional[str]:
    for name in ("pwsh", "powershell"):
        path = shutil.which(name)
        if path:
            return path
    return None


def _run_powershell_probe(tmp_path: Path) -> str:
    exe = _powershell_exe()
    assert exe is not None, "PowerShell не найден — правило снятия лишних не проверено"
    probe = tmp_path / "probe_units.ps1"
    probe.write_text(_PS_PROBE.format(roles=str(UNIT_ROLES)), encoding="utf-8")
    result = subprocess.run(
        [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(probe)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, f"проба PowerShell упала: {result.stdout}\n{result.stderr}"
    return result.stdout


def test_supervisor_is_never_treated_as_a_duplicate_instance(tmp_path: Path) -> None:
    """Супервизор — не экземпляр: снять его = оставить юнит без менеджера (P302)."""
    output = _run_powershell_probe(tmp_path)
    assert "supervisor=0" in output, f"супервизор попал в лишние: {output}"
    assert "session0=0" in output, f"супервизор снят вместе с сессионным юнитом: {output}"
    assert "role_powershell=wrapper" in output, f"роль обёртки не определена: {output}"
    assert "role_python=service" in output, f"роль службы не определена: {output}"


def test_a_real_duplicate_is_still_removed(tmp_path: Path) -> None:
    """Защита от шторма экземпляров (P255) не должна размыться вместе с фиксом."""
    output = _run_powershell_probe(tmp_path)
    assert "duplicate=1" in output, f"дубль экземпляра не найден: {output}"
    assert "duplicate_pid=21" in output, f"снят не тот экземпляр (нужен более новый): {output}"


def test_stop_script_uses_the_shared_rule_instead_of_its_own() -> None:
    """Правило снятия лишних живёт в одном месте — в общем модуле."""
    text = STOP_SCRIPT.read_text(encoding="utf-8")
    assert "Select-UnitExtraInstances" in text, (
        "stop-unit.ps1 не пользуется общим правилом снятия лишних — "
        "правило разъедется между двумя местами"
    )
    assert (
        "Sort-Object CreationDate | Select-Object -Skip 1" not in text
    ), "stop-unit.ps1 вернулся к «снять всё, кроме старейшего» — супервизор снесут снова (P302)"
    assert "Get-UnitProcessRole" in text, "процессы юнита не размечены по ролям (P302)"
    assert "unit_roles.ps1" in COMMON.read_text(
        encoding="utf-8"
    ), "common.ps1 не подключает unit_roles.ps1 — правило не попадёт в скрипты"
    assert "unit_roles.ps1" in text, (
        "stop-unit.ps1 не подключает unit_roles.ps1 — функции ролей и правила "
        "снятия лишних не определены, и прогон упадёт уже после остановки "
        "юнита (P302)"
    )


def test_role_markers_are_ascii_only() -> None:
    """PS 5.1 читает .ps1 без BOM как ANSI — кириллица в сравнениях не совпадёт.

    Проверяются только строковые литералы: комментарий на кириллице при
    неверном прочтении остаётся комментарием и логику не трогает.
    """
    common = UNIT_ROLES.read_text(encoding="utf-8")
    body = common[common.index("function Get-UnitProcessRole") :]
    body = body[: body.index("function Select-UnitExtraInstances")]
    offenders = []
    for line in body.splitlines():
        if '"' not in line and "'" not in line:
            continue
        code = line.split("#", 1)[0]
        if any(ord(ch) > 127 for ch in code):
            offenders.append(line.strip())
    assert not offenders, (
        "в сравнениях роли есть не-ASCII символы: PS 5.1 прочитает .ps1 без BOM "
        f"как ANSI и проверка молча перестанет совпадать: {offenders}"
    )


# ── P302, хвосты: pid-файл супервизора, готовность порта, «умер сам» ────────


def test_supervisor_pid_file_is_written_and_read() -> None:
    """Супервизор пишет pid, а stop-unit читает его — иначе сессию 0 не найти."""
    web = START_WEB.read_text(encoding="utf-8")
    stop = STOP_SCRIPT.read_text(encoding="utf-8")
    assert "setka-web.supervisor.pid" in web, "start-web не пишет pid-файл супервизора (P302)"
    assert "Set-Content" in web and "$PID" in web, "pid-файл супервизора не содержит свой PID"
    assert "setka-web.supervisor.pid" in stop, "stop-unit не знает про pid-файл супервизора (P302)"
    assert "Get-UnitSupervisorPidFromFile" in stop, "stop-unit не читает pid-файл супервизора"
    assert "Test-UnitSupervisorProcessName" in stop, (
        "pid из файла не проверяется на powershell — переиспользованный pid можно "
        "принять за супервизора и снять чужой процесс"
    )


def test_pid_helpers_are_pure_and_ascii(tmp_path: Path) -> None:
    """Чужие pid и мусор в файле не должны приниматься за супервизора."""
    output = _run_powershell_probe(tmp_path)
    assert "pid_ok=12345" in output, f"числовой pid-файл не разобран: {output}"
    assert "pid_bad=0" in output, f"мусорный pid-файл не отвергнут: {output}"
    assert "pid_zero=0" in output, f"pid=0 не отвергнут: {output}"
    assert "supervisor_powershell=True" in output, f"powershell не признан супервизором: {output}"
    assert "supervisor_pwsh=True" in output, f"pwsh не признан супервизором: {output}"
    assert "supervisor_python=False" in output, f"python признан супервизором: {output}"


def test_start_success_waits_for_port_readiness() -> None:
    """Успех — порт занят, а не «процесс появился» (P302, отчёт за 46 с до готовности)."""
    text = STOP_SCRIPT.read_text(encoding="utf-8")
    assert "function Test-UnitPortListening" in text, "нет TCP-пробы порта в stop-unit"
    assert (
        "if (Test-UnitPortListening -Port $Port)" in text
    ), "Start-UnitTask не ждёт готовности порта — снова отчитается раньше службы"
    assert "порт $Port не занят за" in text, "таймаут готовности порта не рапортует ошибку"


def test_vanished_process_is_not_reported_as_failure() -> None:
    """Процесс умер сам между списком и Stop-Process — это не ошибка рестарта (P302)."""
    text = STOP_SCRIPT.read_text(encoding="utf-8")
    assert (
        text.count("уже завершился сам — считаю снятым") >= 2
    ), "stop-unit считает исчезнувший процесс ошибкой — снова EXITCODE=1 при успехе"
    assert (
        "Get-Process -Id $proc.ProcessId -ErrorAction SilentlyContinue" in text
    ), "после ошибки Stop-Process нет проверки, жив ли ещё процесс"


def test_supervisor_does_not_spawn_second_instance_while_starting() -> None:
    """Пока поднятый экземпляр жив, второй не поднимаем — даже если порт ещё пуст."""
    web = START_WEB.read_text(encoding="utf-8")
    assert "$launched = $null" in web, "супервизор не помнит поднятый им экземпляр (P302)"
    assert (
        "$launched -and -not $launched.HasExited" in web
    ), "супервизор снова поднимает второй экземпляр, пока первый ещё не открыл порт"


def test_windows_scripts_keep_utf8_bom() -> None:
    """PS 5.1 без BOM читает .ps1 как ANSI: кириллица в строках превращается в мусор.

    Редактор, снявший BOM, ломает весь скрипт на разборе (проверено 22.12.2026).
    """
    scripts = sorted((REPO_ROOT / "infra" / "windows").glob("*.ps1"))
    assert scripts, "каталог infra/windows пуст — проба не имеет смысла"
    offenders = [p.name for p in scripts if not p.read_bytes().startswith(b"\xef\xbb\xbf")]
    assert not offenders, f"без UTF-8 BOM: {offenders} — PS 5.1 прочтёт кириллицу как ANSI"


def test_port_holder_wins_over_older_instance(tmp_path: Path) -> None:
    """Держатель порта остаётся, даже если второй экземпляр старше по дате."""
    output = _run_powershell_probe(tmp_path)
    assert "holder_extra=1" in output, f"правило не выбрало лишнего при держателе порта: {output}"
    assert "holder_extra_pid=20" in output, f"снят держатель порта вместо старого: {output}"
