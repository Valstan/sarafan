# Фикс «задвоения» процессов на Windows: один интерпретатор — один процесс.
#
# Зачем это (живой замер 08.12.2026):
#
#   `python -m venv` на Windows кладёт в `venv\Scripts\python.exe` НЕ копию
#   интерпретатора, а маленький **launcher** (~274 КБ, `OriginalFilename=py.exe`).
#   Этот launcher не запускает интерпретатор внутри себя — он **перезапускает
#   базовый** `Python312\python.exe` **дочерним процессом** и ждёт его.
#   Итог: каждый юнит, запущенный через `venv\Scripts\python.exe`, даёт
#   **два** процесса python.exe (родитель 24524 → ребёнок 4104).
#
#   На стенде Сарафана это и было «по два демона каждого»: vk-bot,
#   radar-intake, celery worker, wave worker, celery beat — 10 процессов на
#   5 логических демонов. Само по себе это не поломка (ребёнок делает всю
#   работу), но:
#     * список процессов врёт — «демон задвоен»;
#     * `stop-unit.ps1` вынужден снимать **оба** процесса, иначе остаётся
#       сирота, который держит порт (см. комментарий в `stop-unit.ps1`);
#     * лишний процесс на каждый юнит ест память на тесной машине.
#
#   Важно: это НЕ ошибка репозитория и НЕ лечится `python -m venv --copies`
#   (проверено 08.12: `--copies` даёт тот же launcher в 274 424 байта).
#   Это свойство Python 3.12 на Windows.
#
# Что делает скрипт:
#   1. Находит базовый интерпретатор из `venv\pyvenv.cfg` (`home = ...`).
#   2. Если `venv\Scripts\python.exe` — уже настоящий интерпретатор
#      (совпадает по размеру/путём), ничего не делает: повторный запуск безопасен.
#   3. Иначе: сохраняет launcher как `python.exe.bak-<метка>` и кладёт
#      рядом **настоящий** интерпретатор + `python312.dll`, `python3.dll`,
#      `vcruntime140.dll`, `vcruntime140_1.dll`.
#   4. Проверяет результат: `sys.prefix` == корень venv, `sys.base_prefix` ==
#      базовый Python, импорт `celery`/`sqlalchemy` работает.
#
# Почему DLL кладутся именно в `venv\Scripts`:
#   интерпретатор грузит `python312.dll` из своего каталога; если её там
#   нет, Windows ищет по PATH — и находит **чужую** (базовую) копию, а с
#   другой версией/сборкой это уже расхождение. Своя копия рядом с exe —
#   единственный вариант, где загрузка детерминирована.
#
# Применение:
#   powershell -ExecutionPolicy Bypass -File scripts\fix_venv_launcher.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\fix_venv_launcher.ps1 -WhatIfOnly
#
# ⚠️ Если venv\Scripts\python.exe занят живым процессом — сначала снимите
#    юниты (`infra\windows\stop-unit.ps1 -TaskName <юнит>`), потом запустите
#    скрипт. Иначе файл не перезапишется (Windows держит образ exe).

param(
    [string]$VenvPath = "",
    # Только показать, что будет сделано, ничего не меняя.
    [switch]$WhatIfOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $VenvPath) {
    $VenvPath = Join-Path (Split-Path -Parent $PSScriptRoot) "venv"
}
$VenvPath = (Resolve-Path -LiteralPath $VenvPath).Path

$scriptsDir = Join-Path $VenvPath "Scripts"
$cfgPath = Join-Path $VenvPath "pyvenv.cfg"
$targetExe = Join-Path $scriptsDir "python.exe"

Write-Host "[fix-venv] venv: $VenvPath"

if (-not (Test-Path $cfgPath)) {
    Write-Error "pyvenv.cfg не найден: $cfgPath — это не venv"
    exit 2
}

# ── Базовый интерпретатор из pyvenv.cfg ────────────────────────────────────
$venvHome = $null
foreach ($line in (Get-Content -LiteralPath $cfgPath)) {
    if ($line -match '^\s*home\s*=\s*(.+?)\s*$') { $venvHome = $Matches[1].Trim(); break }
}
if (-not $venvHome) {
    Write-Error "в pyvenv.cfg нет ключа home"
    exit 2
}
$baseExe = Join-Path $venvHome "python.exe"
if (-not (Test-Path $baseExe)) {
    Write-Error "базовый интерпретатор не найден: $baseExe"
    exit 2
}
Write-Host "[fix-venv] базовый интерпретатор: $baseExe"

# ── Уже починено? ──────────────────────────────────────────────────────────
$current = Get-Item -LiteralPath $targetExe
$base = Get-Item -LiteralPath $baseExe
if ($current.Length -eq $base.Length -and $current.VersionInfo.OriginalFilename -eq $base.VersionInfo.OriginalFilename) {
    Write-Host "[fix-venv] уже настоящий интерпретатор ($($current.Length) байт) — менять нечего"
    exit 0
}
Write-Host "[fix-venv] текущий python.exe: $($current.Length) байт, $($current.VersionInfo.OriginalFilename)"

if ($WhatIfOnly) {
    Write-Host "[fix-venv] WhatIfOnly: заменил бы $targetExe на копию $baseExe + 4 DLL"
    exit 0
}

# ── Бэкап и замена ─────────────────────────────────────────────────────────
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$backup = Join-Path $scriptsDir "python.exe.bak-$stamp"
try {
    Copy-Item -LiteralPath $targetExe -Destination $backup -Force
}
catch {
    Write-Error "не удалось сделать бэкап $backup : $($_.Exception.Message)"
    exit 3
}
Write-Host "[fix-venv] бэкап: $backup"

try {
    Copy-Item -LiteralPath $baseExe -Destination $targetExe -Force
    $baseW = Join-Path $venvHome "pythonw.exe"
    if (Test-Path $baseW) {
        Copy-Item -LiteralPath $baseW -Destination (Join-Path $scriptsDir "pythonw.exe") -Force
    }
    foreach ($dll in @("python312.dll", "python3.dll", "vcruntime140.dll", "vcruntime140_1.dll")) {
        $src = Join-Path $venvHome $dll
        if (Test-Path $src) {
            Copy-Item -LiteralPath $src -Destination (Join-Path $scriptsDir $dll) -Force
        }
    }
}
catch {
    Write-Error "замена не удалась: $($_.Exception.Message) — откат из $backup"
    Copy-Item -LiteralPath $backup -Destination $targetExe -Force
    exit 3
}

# ── Проверка ───────────────────────────────────────────────────────────────
$check = & $targetExe -c "import sys;print(sys.prefix);print(sys.base_prefix)" 2>&1
$lines = @($check | ForEach-Object { "$_" })
if ($lines.Count -lt 2 -or $lines[0].Trim() -ne $VenvPath) {
    Write-Error "проверка не прошла: sys.prefix='$($lines[0])' ожидался '$VenvPath'"
    exit 4
}
Write-Host "[fix-venv] sys.prefix = $($lines[0].Trim())"
Write-Host "[fix-venv] sys.base_prefix = $($lines[1].Trim())"

# Импорт-проверка — только для пакетов, которые в venv **есть**: на свежем
# venv без `pip install -r requirements.txt` импортировать нечего, и падать
# из-за отсутствия celery тут неправильно. Наличие спрашиваем у самого
# интерпретатора (find_spec), а не по наличию папки.
$importCheck = & $targetExe -c @"
import importlib.util, sys
missing = [m for m in ('celery', 'sqlalchemy') if importlib.util.find_spec(m) is None]
print('SKIP' if missing and len(missing) == 2 else ('FAIL:' + ','.join(missing) if missing else 'ok'))
"@ 2>&1
$importResult = "$importCheck"
if ($importResult -match 'FAIL:') {
    Write-Error "часть пакетов venv не импортируется: $importResult"
    exit 4
}
if ($importResult -match 'SKIP') {
    Write-Host "[fix-venv] site-packages без celery/sqlalchemy — проверку импортов пропускаю"
}
else {
    Write-Host "[fix-venv] site-packages живы (celery, sqlalchemy импортируются)"
}
Write-Host "[fix-venv] DONE: один интерпретатор — один процесс."
