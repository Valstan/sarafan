# Откат автостарта боевого контура Сарафана (Windows) — по бэкапу.
#
# Что делает: возвращает задачи планировщика к тому виду, в котором они были
# в момент снятия бэкапа (выгрузка XML), и снимает задачу сторожа, если её
# не было в бэкапе. Файлы infra\windows\* из бэкапа НЕ трогает — это файлы
# репозитория, их откатывает git.
#
# Применение (PowerShell от администратора — S4U-задачи меняются только там):
#   powershell -ExecutionPolicy Bypass -File infra\windows\rollback-autostart.ps1 -BackupRoot "<каталог бэкапа>"
#
# Каталог бэкапа — тот, что напечатал apply-autostart.ps1:
#   <BackupRoot>\<метка времени>\tasks\*.xml

param(
    [Parameter(Mandatory = $true)]
    [string]$BackupRoot,
    [switch]$WhatIfOnly
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$isElevated = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isElevated) {
    Write-Host "✖ Для отката S4U-задач нужны права администратора."
    exit 2
}

$tasksDir = Join-Path $BackupRoot "tasks"
if (-not (Test-Path $tasksDir)) {
    Write-Error "в бэкапе нет каталога с определениями задач: $tasksDir"
    exit 2
}

$xmlFiles = @(Get-ChildItem -Path $tasksDir -Filter "*.xml" -File)
Write-Host "найдено определений в бэкапе: $($xmlFiles.Count)"

$restored = @()
foreach ($file in $xmlFiles) {
    $taskName = [System.IO.Path]::GetFileNameWithoutExtension($file.Name)
    $xml = Get-Content $file.FullName -Raw -Encoding UTF8
    if ($WhatIfOnly) {
        Write-Host "  было бы восстановлено: $taskName"
        continue
    }
    try {
        Register-ScheduledTask -TaskName $taskName -Xml $xml -Force | Out-Null
        $restored += $taskName
        Write-Host "  восстановлена задача: $taskName"
    }
    catch {
        Write-Warning "  НЕ восстановлена задача $taskName : $($_.Exception.Message)"
    }
}

# Сторожа в бэкапе не было — значит, его надо снять, иначе он останется
# чинить контур по старой схеме.
if ($restored -notcontains "setka-watchdog") {
    $wd = Get-ScheduledTask -TaskName "setka-watchdog" -ErrorAction SilentlyContinue
    if ($wd) {
        if ($WhatIfOnly) {
            Write-Host "  было бы снято: setka-watchdog (её не было в бэкапе)"
        }
        else {
            Stop-ScheduledTask -TaskName "setka-watchdog" -ErrorAction SilentlyContinue
            Unregister-ScheduledTask -TaskName "setka-watchdog" -Confirm:$false
            Write-Host "  снята задача: setka-watchdog (её не было в бэкапе)"
        }
    }
}

Write-Host ""
Write-Host "Готово. Восстановлено задач: $($restored.Count)"
Write-Host "Файлы infra\windows\* откатываются git'ом (git checkout -- infra/windows)."
