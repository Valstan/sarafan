# Запуск боевого PostgreSQL Сарафана на Windows — замена systemd-юнита `postgresql`.
#
# Почему это отдельный скрипт, а не строка в `common.ps1`:
#
#   * PostgreSQL у нас — **portable-сборка** (`downloads\pgsql`) со своим
#     кластером (`downloads\pgdata`) на порту **5433**. На 5432 на этой машине
#     стоит **чужой** PostgreSQL (`postgresql-x64-17`), и его базу мы не трогаем.
#   * Порт 5433 задаётся **дважды**: строкой `port = 5433` в `postgresql.conf`
#     кластера (чтобы ручной `pg_ctl start` тоже попал на свой порт) и
#     аргументом `-p 5433` ниже (чтобы конфиг не могли переписать мимо).
#   * Юнит должен жить под планировщиком: `postgres.exe` идёт **на переднем
#     плане**, скрипт ждёт его и выходит с его кодом — тогда планировщик
#     видит падение и перезапускает (аналог `Restart=always`). Если запускать
#     через `pg_ctl start`, процесс отвязывается от задачи, и задача считается
#     выполненной — падение БД останется незамеченным.
#
# Применение (вручную, разово):
#   powershell -ExecutionPolicy Bypass -File infra\windows\start-postgres.ps1 -Foreground
#
# Постоянно — задачей планировщика:
#   powershell -ExecutionPolicy Bypass -File infra\windows\register-scheduled-tasks.ps1

param(
    [switch]$Foreground
)

$ErrorActionPreference = 'Stop'

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$dataDir = Join-Path $repoRoot "downloads\pgdata"
$pgBin = Join-Path $repoRoot "downloads\pgsql\bin"
$postgresExe = Join-Path $pgBin "postgres.exe"
$isreadyExe = Join-Path $pgBin "pg_isready.exe"
$logDir = Join-Path $repoRoot "logs"
$logFile = Join-Path $logDir "pg-stand.log"

if (-not (Test-Path $postgresExe)) {
    Write-Error "нет бинарника PostgreSQL: $postgresExe (portable-сборка должна лежать в downloads\pgsql)"
    exit 2
}
if (-not (Test-Path (Join-Path $dataDir "PG_VERSION"))) {
    Write-Error "нет кластера: $dataDir"
    exit 2
}
if (-not (Test-Path $logDir)) {
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
}

# Порт из конфига кластера (его же подставляет `pg_ctl`).
$port = 5433
$conf = Join-Path $dataDir "postgresql.conf"
if (Test-Path $conf) {
    $match = Select-String -Path $conf -Pattern '^\s*port\s*=\s*(\d+)' -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($match) { $port = [int]$match.Matches[0].Groups[1].Value }
}

# Уже поднят — ничего не делаем (задача может стартовать второй раз).
if (Test-Path $isreadyExe) {
    & $isreadyExe -h 127.0.0.1 -p $port -t 3 | Out-Null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "[postgresql] уже принимает подключения на порту $port — не запускаю второй"
        exit 0
    }
}

Write-Host "[postgresql] старт: кластер $dataDir, порт $port"
Write-Host "[postgresql] лог: $logFile"

$arguments = @("-D", $dataDir, "-p", "$port", "-c", "listen_addresses=127.0.0.1")
# Два разных файла: Start-Process не даёт перенаправлять stdout и stderr в
# один и тот же файл (файл занят процессом). PostgreSQL пишет свой лог в stderr.
$proc = Start-Process -FilePath $postgresExe -ArgumentList $arguments `
    -WorkingDirectory $repoRoot -NoNewWindow -PassThru `
    -RedirectStandardOutput (Join-Path $logDir "pg-stand.out.log") -RedirectStandardError $logFile

if ($Foreground) {
    # Ждём процесс и уходим с его кодом: планировщик увидит падение и
    # перезапустит задачу (RestartCount 999, раз в минуту).
    $proc.WaitForExit()
    Write-Host "[postgresql] процесс завершился с кодом $($proc.ExitCode)"
    exit $proc.ExitCode
}

exit 0
