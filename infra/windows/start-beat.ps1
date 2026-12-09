# Планировщик Celery на Windows — замена systemd-юнита `setka-celery-beat`.
#
# На проде beat пишет файл расписания в каталог рядом с приложением
# (`--schedule=...`). На Windows путь к файлу расписания тоже задаётся
# явно: иначе beat пишет его в текущий каталог, и при перезапуске из
# планировщика задач «рабочий каталог» может оказаться другим — расписание
# молча потерялось бы.

param(
    [string]$EnvFile = "",
    [switch]$Foreground
)

. "$PSScriptRoot\common.ps1"

$null = Initialize-StandEnvironment -EnvFile $EnvFile

$schedule = Join-Path $script:LogDir "celerybeat-schedule"
$pidfile = Join-Path $script:LogDir "celery-beat.pid"

# Единственный экземпляр: если beat уже работает — второй не поднимаем.
Wait-StandUnitFree -Name "setka-beat" -Pattern 'celery_app\s+beat(\s|$)'

# Протухший pid-файл — это «Pidfile already exists (pid: N)» при старте, то
# есть расписание молча стоит. Файл с pid'ом живого процесса не трогаем.
if (Test-Path $pidfile) {
    $pidInFile = 0
    try { $pidInFile = [int](Get-Content $pidfile -Raw).Trim() } catch { $pidInFile = 0 }
    if ($pidInFile -gt 0 -and (Get-Process -Id $pidInFile -ErrorAction SilentlyContinue)) {
        Write-Host "[setka-beat] pid-файл указывает на живой pid=$pidInFile — не трогаю"
    }
    else {
        Remove-Item -Path $pidfile -Force -ErrorAction SilentlyContinue
        Write-Host "[setka-beat] снесён протухший pid-файл (pid=$pidInFile не в процессах)"
    }
}

$proc = Start-StandProcess -Name "setka-beat" -LogFileName "celery-beat.log" -Foreground:$Foreground -Arguments @(
    "-m", "celery", "-A", "celery_app", "beat",
    "--loglevel=info",
    "--pidfile=$pidfile",
    "--schedule=$schedule"
)

Write-Host "[setka-beat] pid=$($proc.Id) расписание: $schedule"
