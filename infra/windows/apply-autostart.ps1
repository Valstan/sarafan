# Одноразовое применение автостарта боевого контура Сарафана (Windows).
#
# Кому и зачем: 09.12.2026 владелец потребовал, чтобы прод SARAFAN после
# любой перезагрузки и после включения машины поднимался сам, в полном
# объёме, и сам себя перезапускал при сбоях — без ручных команд.
#
# Почему нужен именно этот скрипт и почему его надо запустить ОДИН раз
# от администратора:
#   * задачи, которые должны стартовать при загрузке Windows ДО входа
#     владельца, работают через S4U («Log on as a batch job», без пароля);
#   * регистрация и изменение таких задач требует прав администратора:
#     из обычной сессии Register-ScheduledTask отвечает «Access is denied»;
#   * всё остальное (интерактивные задачи, сторож в режиме Interactive)
#     регистрируется без прав — но полноценный автостарт получается только
#     после этого запуска.
#
# Что делает:
#   1. Проверяет повышенные права (иначе — понятная ошибка и выход).
#   2. Кладёт бэкап: выгрузку определений всех задач планировщика SETKA
#      (XML) и копии infra\windows\* — в отдельный каталог с меткой времени.
#   3. Регистрирует заново все задачи юнитов + задачу сторожа
#      (infra\windows\register-scheduled-tasks.ps1).
#   4. Печатает сводку: что зарегистрировано, что поднять прямо сейчас.
#
# Применение (одна команда, PowerShell от администратора):
#   powershell -ExecutionPolicy Bypass -File infra\windows\apply-autostart.ps1
#
# Откат: infra\windows\rollback-autostart.ps1 -BackupRoot <каталог бэкапа>

param(
    # Куда класть бэкап определений задач и файлов infra\windows.
    # По умолчанию — рядом с профилем пользователя.
    [string]$BackupRoot = "",
    # Только показать, что будет сделано, ничего не меняя.
    [switch]$WhatIfOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. "$PSScriptRoot\common.ps1"

$repoRoot = Get-StandRepoRoot

if (-not $BackupRoot) {
    $BackupRoot = Join-Path $env:USERPROFILE "autopilot-backup\sarafan-autostart"
}

# ── Права ───────────────────────────────────────────────────────────────────
$isElevated = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isElevated) {
    Write-Host ""
    Write-Host "✖ Нужны права администратора: без них нельзя зарегистрировать задачи,"
    Write-Host "  которые стартуют при загрузке Windows (S4U, без пароля)."
    Write-Host ""
    Write-Host "  Что сделать: открыть PowerShell от имени администратора и выполнить"
    Write-Host "    powershell -ExecutionPolicy Bypass -File infra\windows\apply-autostart.ps1"
    Write-Host ""
    exit 2
}

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$backupDir = Join-Path $BackupRoot $stamp

Write-Host "=== 1. Бэкап ==="
if (-not $WhatIfOnly) {
    New-Item -ItemType Directory -Force -Path $backupDir | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $backupDir "tasks") | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $backupDir "infra-windows") | Out-Null

    foreach ($task in Get-ScheduledTask -TaskName "setka*" -ErrorAction SilentlyContinue) {
        try {
            $xml = Export-ScheduledTask -TaskName $task.TaskName
            Set-Content -Path (Join-Path $backupDir "tasks\$($task.TaskName).xml") -Value $xml -Encoding UTF8
            Write-Host "  выгружена задача: $($task.TaskName)"
        }
        catch {
            Write-Warning "  не выгружена задача $($task.TaskName): $($_.Exception.Message)"
        }
    }
    Copy-Item -Path (Join-Path $PSScriptRoot "*") -Destination (Join-Path $backupDir "infra-windows") -Recurse -Force
    Write-Host "  копия infra\windows\*: $(Join-Path $backupDir 'infra-windows')"
    Write-Host "  бэкап: $backupDir"
}
else {
    Write-Host "  (режим -WhatIfOnly: бэкап не делается)"
}

Write-Host ""
Write-Host "=== 2. Регистрация задач ==="
if (-not $WhatIfOnly) {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "register-scheduled-tasks.ps1")
    if ($LASTEXITCODE -ne 0) {
        Write-Error "регистрация задач завершилась с кодом $LASTEXITCODE"
        exit $LASTEXITCODE
    }
}
else {
    Write-Host "  (режим -WhatIfOnly: регистрация не выполняется)"
}

Write-Host ""
Write-Host "=== 3. Сводка ==="
Get-ScheduledTask -TaskName "setka*" -ErrorAction SilentlyContinue |
    ForEach-Object {
        $triggers = ($_.Triggers | ForEach-Object { $_.CimClass.CimClassName -replace "MSFT_Task", "" }) -join "+"
        Write-Host ("  {0,-28} {1,-8} {2,-8} {3}" -f $_.TaskName, $_.State, $_.Principal.LogonType, $triggers)
    }
Write-Host ""
Write-Host "  Состояние контура сейчас:"
Write-Host "    powershell -ExecutionPolicy Bypass -File infra\windows\watchdog.ps1 -CheckOnly"
Write-Host "  Поднять всё сейчас:"
Write-Host "    powershell -ExecutionPolicy Bypass -File infra\windows\stop-unit.ps1 -Start"
Write-Host ""
Write-Host "Готово. Бэкап определений задач: $backupDir"
Write-Host "Откат: powershell -ExecutionPolicy Bypass -File infra\windows\rollback-autostart.ps1 -BackupRoot `"$backupDir`""
