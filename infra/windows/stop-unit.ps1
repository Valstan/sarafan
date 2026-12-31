# Остановка и перезапуск юнита локального стенда — Сарафан (Windows).
#
# Зачем этот скрипт (объяснение из живого замера 26.11):
#
#   **Остановка задачи планировщика НЕ останавливает приложение.**
#   Задача поднимает цепочку wscript → cmd → powershell → python, и
#   `Stop-ScheduledTask` снимает только верхушку (wscript/cmd/powershell).
#   Сам python переживает остановку и остаётся сиротой: он продолжает держать
#   порт 8000 (веб) или забирать задачи из очереди (воркер). Следующий
#   `Start-ScheduledTask` поднимает **второй** экземпляр рядом с первым.
#
#   Живой замер 26.11: после рестарта в 22:40 на каждую очередь висело по два
#   воркера (09:58 и 22:40), а правки #1297/#1306 в бою не работали — работали
#   старые процессы, поднятые до мержей. У веба к 20:36 накопилось 11
#   экземпляров (P255).
#
#   Поэтому порядок жёсткий: **снять задачу → снять процессы → поднять задачу**.
#   Пропустить второй шаг — значит не перезапустить, а размножить.
#
# Что делает:
#   1. Ставит **удержание** для сторожа (`watchdog.ps1`): пока идёт перезапуск,
#      сторож не трогает эти юниты. Без этого сторож (раз в 2 минуты) успевает
#      поднять юнит между «сняли процессы» и «подняли задачу» — и получаются
#      **два** экземпляра (тот самый класс отказа, ради которого скрипт и есть).
#   2. Stop-ScheduledTask по имени задачи (если задача есть).
#   3. Гасит ВСЕ процессы юнита — по сигнатуре в командной строке **и по цепочке
#      запуска** (cmd/wscript с `logs\launch\<юнит>.cmd`), а не только по PID:
#      PID меняется, а сигнатура одна на юнит.
#   4. Проверяет, что процессов не осталось. Не осталось — иначе падает с
#      ненулевым кодом возврата.
#   5. С -Start поднимает задачу заново, ждёт экземпляр (а для юнита с портом —
#      готовность порта) и проверяет, что экземпляр **один** (лишние — снимает).
#      Супервизор снимается и по pid-файлу: из не-повышенной сессии его
#      командная строка не видна (P302).
#
#   ⚠️ **Один недоступный юнит не роняет весь план.** Раньше скрипт делал
#   `exit 1` на первом же таком юните, и юниты после него **не перезапускались
#   вообще** — план оставался выполненным наполовину. Теперь ошибки копятся, а
#   остальные юниты обрабатываются; код возврата ненулевой в конце.
#
# Применение:
#   powershell -ExecutionPolicy Bypass -File infra\windows\stop-unit.ps1 -TaskName setka-celery-worker
#   powershell -ExecutionPolicy Bypass -File infra\windows\stop-unit.ps1 -TaskName setka -Start
#   powershell -ExecutionPolicy Bypass -File infra\windows\stop-unit.ps1 -List
#
# ⚠️ Шаг 3 гасит процессы БОЕВОГО контура. На стенде владельца это боевые
# воркеры и веб: публикация на паузе, пока юнит не поднят заново. Отсюда
# -WhatIfOnly: он показывает, что будет снято, ничего не трогая.

param(
    # Имя задачи планировщика: setka, setka-celery-worker,
    # setka-celery-worker-wave, setka-celery-beat, setka-vk-bot,
    # setka-radar-intake, setka-public-tunnel. Пусто — все юниты стенда.
    [string]$TaskName = "",
    # Поднять задачу заново после остановки.
    [switch]$Start,
    # Показать, что будет снято, ничего не меняя.
    [switch]$WhatIfOnly,
    # Показать список юнитов и их сигнатуры — и ВЫЙТИ, ничего не трогая.
    # ⚠️ Параметр обязателен: без него вызов `stop-unit.ps1 -List` уходил в
    # основной путь и ОСТАНАВЛИВАЛ боевые юниты (замечено 02.12: `-List`
    # снял задачу веба). Список — это список, а не «остановить всё».
    [switch]$List,
    # Сколько секунд ждать после старта появления экземпляра, а для юнитов
    # с портом — ещё и готовности порта (порт занят). Раньше успех считался
    # по появлению процесса, и служба не успевала подняться (P302).
    [int]$StartTimeoutSec = 90,
    # На сколько секунд удержать юниты от стороны сторожа.
    #
    # ⚠️ Не больше, чем нужно: если скрипт упадёт до `finally` (убили
    # консоль, выбило питание), юнит останется без ремонта сторожа на всё это
    # время. Перезапуск занимает ~90 с ⇒ 180 с с запасом.
    [int]$HoldSeconds = 180
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# ⚠️ **Подключение обязательное.** Этот скрипт НЕ подключает `common.ps1`
# (в отличие от стартовых скриптов юнитов), а роли процессов и правило снятия
# лишних живут в `unit_roles.ps1`. Без этой строки функции не определены, и
# прогон падает «команда не найдена» — уже ПОСЛЕ того, как юнит остановлен и
# процессы сняты: юнит остаётся лежать (P302).
. (Join-Path $PSScriptRoot "unit_roles.ps1")

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$logDir = Join-Path $repoRoot "logs"
if (-not (Test-Path $logDir)) {
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
}

# Файл удержания: его читает сторож (`watchdog.ps1`) и по нему знает, какие
# юниты сейчас перезапускает человек (или другой инструмент).
$holdFile = Join-Path $logDir "setka-unit-hold.json"

# ── Сигнатуры юнитов ────────────────────────────────────────────────────────
#
# Ключ — имя задачи планировщика, значение — регулярка по командной строке
# процесса. Порядок в регулярке важен: у воркеров очереди различаются
# значением --queues, и «celery» матчится и в «wave,digest» не должен.
$UnitPatterns = [ordered]@{
    "setka"                  = "uvicorn\s+main:app|start-web\.ps1"
    "setka-celery-worker"    = "celery_app\s+worker.*--queues=celery(\s|$)|start-worker\.ps1"
    "setka-celery-worker-wave" = "celery_app\s+worker.*--queues=wave,digest(\s|$)|start-wave-worker\.ps1"
    "setka-celery-worker-ads" = "celery_app\s+worker.*--queues=ads(\s|$)|start-ads-worker\.ps1"
    "setka-celery-beat"      = "celery_app\s+beat(\s|$)|start-beat\.ps1"
    "setka-vk-bot"           = "vk_bot_daemon\.py|start-vk-bot\.ps1"
    "setka-radar-intake"     = "radar_intake_daemon\.py|start-radar-intake\.ps1"
    # Обратный SSH-туннель на VPS (публичная витрина). Это не python, а ssh —
    # поэтому в выборку процессов добавлены ssh.exe и powershell.exe.
    "setka-public-tunnel"    = "ssh.*-R\s+127\.0\.0\.1:\d+:127\.0\.0\.1:\d+|start-tunnel\.ps1"
    # Redis локального стенда (брокер celery и общий кеш).
    "setka-redis"            = "redis-server\.exe|RedisService\.exe|start-redis\.ps1"
    # PostgreSQL боевой базы (portable-сборка, кластер downloads\pgdata, порт 5433).
    "setka-postgres"         = "postgres\.exe.*pgdata|start-postgres\.ps1"
}

# Порт, который держит юнит. Нужен, чтобы видеть и S4U-экземпляры: юнит,
# поднятый с триггером «при старте системы» (S4U), живёт в **сессии 0**, и его
# командная строка из не-повышенной сессии **не видна** — `Win32_Process`
# отдаёт пустую строку. По порту держатель находится всегда.
$UnitPorts = @{
    "setka"          = 8000
    "setka-postgres" = 5433
    "setka-redis"    = 6379
}

# Файлы, которые надо снеть вместе с юнитом. Оставшийся pid-файл celery-beat
# не даёт следующему старту подняться: beat видит «Pidfile already exists
# (pid: N)» и молча уходит, а всё расписание остаётся стоять.
$UnitStaleFiles = @{
    "setka-celery-beat" = @("logs\celery-beat.pid")
}

# pid-файл фонового супервизора (его пишет start-web.ps1 в режиме -Foreground).
# Нужен потому, что из не-повышенной сессии командная строка процессов сессии 0
# не читается и Get-UnitProcess их не находит: без pid-файла старый супервизор
# переживает рестарт и супервизоры копятся (P302).
$UnitSupervisorPidFiles = @{
    "setka" = "logs\setka-web.supervisor.pid"
}

# ── Удержание для сторожа ───────────────────────────────────────────────────

function Set-UnitHold {
    param([string[]]$Units, [int]$Seconds)
    if (-not $Units -or $Units.Count -eq 0) { return }
    $payload = @{
        units = @($Units)
        until = (Get-Date).AddSeconds($Seconds).ToString("o")
        by    = "stop-unit.ps1"
    }
    try {
        # Запись **атомарная**: сторож читает файл удержания, и прочитанный
        # наполовину JSON означал бы «удержания нет» — то есть ровно тот
        # двойной запуск, ради которого удержание и введено.
        $tmp = "$holdFile.tmp"
        $payload | ConvertTo-Json -Depth 4 | Set-Content -Path $tmp -Encoding UTF8
        Move-Item -Path $tmp -Destination $holdFile -Force
        Write-Host ("удержание для сторожа: {0} (на {1} с)" -f ($Units -join ", "), $Seconds)
    }
    catch {
        Write-Host "удержание для сторожа не записалось: $($_.Exception.Message)"
    }
}

function Clear-UnitHold {
    try {
        if (Test-Path $holdFile) { Remove-Item -Path $holdFile -Force }
        Write-Host "удержание снято — сторож снова чинит юниты"
    }
    catch {
        Write-Host "удержание не снялось: $($_.Exception.Message)"
    }
}

# ── Процессы юнита ──────────────────────────────────────────────────────────

function Get-UnitSupervisorPidFromFile {
    param([string]$RelPath)
    if (-not $RelPath) { return 0 }
    $file = Join-Path $repoRoot $RelPath
    if (-not (Test-Path $file)) { return 0 }
    $raw = ""
    try { $raw = (Get-Content -Path $file -Raw -ErrorAction Stop) } catch { return 0 }
    return (ConvertTo-UnitPid -Text $raw)
}

function Get-UnitProcess {
    param([string]$Pattern, [string]$LaunchPattern = "", [int]$Port = 0, [string]$SupervisorPidFile = "")
    # python.exe — юниты приложения; ssh.exe — обратный туннель;
    # redis-server/RedisService — Redis; powershell.exe — СУПЕРВИЗОРЫ юнитов;
    # cmd.exe и wscript.exe — обёртки цепочки запуска.
    #
    # ⚠️ Супервизор (powershell.exe со скриптом запуска) обязан попадать в
    # выборку: остановка задачи планировщика его НЕ убивает, и он продолжает
    # поднимать новые экземпляры поверх остановленного — ровно тот шторм
    # экземпляров, который дал P255 (11 веб-инстансов за вечер).
    #
    # ⚠️ **Цепочка запуска (cmd/wscript) — тоже.** Обёртка wscript ждёт cmd, а
    # cmd ждёт powershell: если снять только powershell и python, цепочка
    # остаётся висеть и может поднять юнит снова. Ловим её по имени файла
    # запуска `logs\launch\<юнит>.cmd`.
    $procs = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='ssh.exe' OR Name='redis-server.exe' OR Name='RedisService.exe' OR Name='powershell.exe' OR Name='postgres.exe' OR Name='cmd.exe' OR Name='wscript.exe'" -ErrorAction SilentlyContinue |
        Where-Object {
            $_.CommandLine -and (
                ($Pattern -and $_.CommandLine -match $Pattern) -or
                ($LaunchPattern -and $_.CommandLine -match $LaunchPattern)
            )
        } |
        ForEach-Object {
            # Роль важна дальше: обёртка (супервизор, цепочка запуска) — не
            # экземпляр, и её нельзя снять как «лишний экземпляр» (P302).
            [PSCustomObject]@{
                ProcessId    = $_.ProcessId
                CreationDate = $_.CreationDate
                CommandLine  = $_.CommandLine
                Role         = (Get-UnitProcessRole -ImageName $_.Name -CommandLine $_.CommandLine)
            }
        })

    # Держатель порта — в дополнение к выборке по командной строке. Так видно
    # юниты сессии 0 (S4U): их командная строка не читается, а «рестарт» без
    # этого оставляет старый экземпляр держать порт (см. P276).
    if ($Port -gt 0) {
        $holders = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty OwningProcess -Unique)
        foreach ($holder in $holders) {
            $existing = @($procs | Where-Object { $_.ProcessId -eq $holder })
            if ($existing.Count -gt 0) {
                # Держатель порта может быть виден и по командной строке
                # (повышенная сессия). Роль holder важнее: правило лишних
                # оставляет именно его, а не «старейшего по дате» (P302).
                foreach ($proc in $existing) { $proc.Role = "holder" }
            }
            else {
                $procs += [PSCustomObject]@{
                    ProcessId    = $holder
                    CommandLine  = "(держатель порта $Port — командная строка не видна)"
                    CreationDate = $null
                    Role         = "holder"
                }
            }
        }
    }

    # Супервизор по pid-файлу: его командная строка может быть не видна
    # (процесс сессии 0), но PID из файла известен. Роль wrapper — значит,
    # он не считается экземпляром и не снимается как лишний (P302).
    if ($SupervisorPidFile) {
        $supPid = Get-UnitSupervisorPidFromFile -RelPath $SupervisorPidFile
        if ($supPid -gt 0 -and -not ($procs | Where-Object { $_.ProcessId -eq $supPid })) {
            $supProc = Get-Process -Id $supPid -ErrorAction SilentlyContinue
            if ($supProc -and (Test-UnitSupervisorProcessName -ImageName $supProc.ProcessName)) {
                $supStarted = $null
                try { $supStarted = $supProc.StartTime } catch { $supStarted = $null }
                $procs += [PSCustomObject]@{
                    ProcessId    = $supPid
                    CommandLine  = "(супервизор по pid-файлу — командная строка не видна)"
                    CreationDate = $supStarted
                    Role         = "wrapper"
                }
            }
        }
    }
    return $procs
}

function Stop-UnitProcesses {
    param([string]$Task, [string]$Pattern, [string]$LaunchPattern = "", [int]$Port = 0, [string]$SupervisorPidFile = "")
    $procs = @(Get-UnitProcess -Pattern $Pattern -LaunchPattern $LaunchPattern -Port $Port -SupervisorPidFile $SupervisorPidFile)
    if ($procs.Count -eq 0) {
        Write-Host "[$Task] процессов не было — снимать нечего"
        return @()
    }
    $failed = @()
    foreach ($proc in $procs) {
        Write-Host ("[{0}] снимаю pid={1} start={2}" -f $Task, $proc.ProcessId, $proc.CreationDate)
        if ($WhatIfOnly) { continue }
        try {
            Stop-Process -Id $proc.ProcessId -Force -ErrorAction Stop
        }
        catch {
            # Процесс мог умереть сам между чтением списка и Stop-Process —
            # это НЕ ошибка рестарта (P302: «не удаётся найти процесс» давало
            # EXITCODE=1 при успешном рестарте). Ошибка — только если pid
            # ещё жив, а снять его не дали (нужна повышенная сессия).
            if (-not (Get-Process -Id $proc.ProcessId -ErrorAction SilentlyContinue)) {
                Write-Host ("[{0}] pid={1} уже завершился сам — считаю снятым" -f $Task, $proc.ProcessId)
            }
            else {
                $failed += ("pid={0}: {1}" -f $proc.ProcessId, $_.Exception.Message)
                Write-Host ("[{0}] ВНИМАНИЕ: pid={1} не снят ({2})" -f $Task, $proc.ProcessId, $_.Exception.Message)
            }
        }
    }
    if ($WhatIfOnly) {
        Write-Host "[$Task] dry-run: процессов снято не было бы: $($procs.Count)"
        return @()
    }
    Start-Sleep -Seconds 2
    $left = @(Get-UnitProcess -Pattern $Pattern -LaunchPattern $LaunchPattern -Port $Port -SupervisorPidFile $SupervisorPidFile)
    if ($left.Count -gt 0) {
        foreach ($proc in $left) {
            Write-Host ("[{0}] ВНИМАНИЕ: pid={1} выжил после Stop-Process" -f $Task, $proc.ProcessId)
            try {
                Stop-Process -Id $proc.ProcessId -Force -ErrorAction Stop
            }
            catch {
                if (-not (Get-Process -Id $proc.ProcessId -ErrorAction SilentlyContinue)) {
                    Write-Host ("[{0}] pid={1} уже завершился сам — считаю снятым" -f $Task, $proc.ProcessId)
                }
                else {
                    $failed += ("pid={0}: {1}" -f $proc.ProcessId, $_.Exception.Message)
                }
            }
        }
        Start-Sleep -Seconds 2
        $left = @(Get-UnitProcess -Pattern $Pattern -LaunchPattern $LaunchPattern -Port $Port -SupervisorPidFile $SupervisorPidFile)
    }
    if ($left.Count -gt 0) {
        Write-Host ("[{0}] НЕ СНЯТЫ: {1}" -f $Task, (($left.ProcessId) -join ", "))
        Write-Host "  Если это юнит, живущий в сессии 0 (S4U: веб, Redis, туннель),"
        Write-Host "  его нельзя снять из не-повышенной сессии — Access denied."
        Write-Host "  Снимите его из повышенного PowerShell: taskkill /PID <pid> /F"
        return $failed
    }
    Write-Host "[$Task] снято процессов: $($procs.Count)"
    return $failed
}

function Test-UnitPortListening {
    param([int]$Port, [int]$TimeoutSec = 2)
    # Порт занят живым процессом? Та же TCP-проба, что у супервизора
    # (common.ps1 -> Test-StandPortListening), но без подключения common.ps1:
    # stop-unit грузится на CI и без виндового резолва корня.
    if ($Port -le 0) { return $false }
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        try {
            $async = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
            if (-not $async.AsyncWaitHandle.WaitOne($TimeoutSec * 1000, $false)) { return $false }
            $client.EndConnect($async)
            return $true
        }
        finally {
            $client.Close()
        }
    }
    catch {
        return $false
    }
}

function Start-UnitTask {
    param([string]$Task, [string]$Pattern, [string]$LaunchPattern = "", [int]$Port = 0, [string]$SupervisorPidFile = "")
    try {
        Start-ScheduledTask -TaskName $Task -ErrorAction Stop
        Write-Host "[$Task] задача запущена, жду процессы…"
    }
    catch {
        Write-Host ("[{0}] задачу запустить НЕ удалось: {1}" -f $Task, $_.Exception.Message)
        Write-Host "  Юнит в сессии 0 (S4U) запускается только из повышенной сессии."
        return $false
    }
    $deadline = (Get-Date).AddSeconds($StartTimeoutSec)
    $seen = @()
    $instances = @()
    $ready = $false
    while ((Get-Date) -lt $deadline) {
        $seen = @(Get-UnitProcess -Pattern $Pattern -LaunchPattern $LaunchPattern -Port $Port -SupervisorPidFile $SupervisorPidFile)
        # ⚠️ Ждём **экземпляр** (службу или держателя порта), а не обёртку.
        # Обёртка (супервизор) появляется первой и сама по себе ничего не
        # значит: раньше скрипт уходил с «живой» задачей, а службы не было —
        # юнит оставался в состоянии «задача Running» без процесса (P302).
        $instances = @($seen | Where-Object { $_.Role -ne "wrapper" })
        if ($Port -gt 0) {
            # ⚠️ Критерий успеха — порт занят, а не «процесс появился»:
            # 22.12 скрипт отчитался «готово» на 46 с раньше, чем веб открыл
            # порт (P302).
            if (Test-UnitPortListening -Port $Port) { $ready = $true; break }
        }
        elseif ($instances.Count -gt 0) { $ready = $true; break }
        Start-Sleep -Seconds 2
    }
    if (-not $ready) {
        if ($Port -gt 0) {
            Write-Host "[$Task] порт $Port не занят за $StartTimeoutSec с — служба не готова (смотри лог юнита)"
        }
        if ($instances.Count -gt 0) {
            foreach ($proc in $instances) {
                Write-Host ("[{0}] процесс есть, но служба не готова: pid={1} start={2} роль={3}" -f $Task, $proc.ProcessId, $proc.CreationDate, $proc.Role)
            }
        }
        elseif ($seen.Count -gt 0) {
            Write-Host "[$Task] цепочка запуска жива, но экземпляр юнита не поднялся за $StartTimeoutSec с — смотри лог юнита"
            foreach ($proc in $seen) {
                Write-Host ("[{0}] только обёртка pid={1}" -f $Task, $proc.ProcessId)
            }
        }
        else {
            Write-Host "[$Task] процессы не появились за $StartTimeoutSec с — смотри лог юнита"
        }
        return $false
    }
    if ($Port -gt 0) {
        Write-Host "[$Task] порт $Port занят — служба готова"
        # Перечитываем: TCP-проба могла пройти в тот же миг, когда снимок
        # Get-UnitProcess ещё не видел держателя порта. Без этого лишние
        # экземпляры не проверились бы на том же шаге.
        $seen = @(Get-UnitProcess -Pattern $Pattern -LaunchPattern $LaunchPattern -Port $Port -SupervisorPidFile $SupervisorPidFile)
        $instances = @($seen | Where-Object { $_.Role -ne "wrapper" })
    }
    foreach ($proc in $instances) {
        Write-Host ("[{0}] живой pid={1} start={2} роль={3}" -f $Task, $proc.ProcessId, $proc.CreationDate, $proc.Role)
    }
    # ⚠️ **Экземпляр должен быть один.** Два — это тот самый класс отказа
    # (11 веб-инстансов за вечер), и он обязан быть виден сразу, а не через
    # сутки, когда «страшная дубликация» превратится в инцидент.
    #
    # ⚠️ Снимать можно только **экземпляры**: супервизор и цепочку запуска не
    # трогаем. 22.12 снятый супервизор оставил живой веб без менеджера, и
    # юнит не поднимался сам (P302).
    $extras = @(Select-UnitExtraInstances -Processes $instances)
    if ($extras.Count -gt 0) {
        Write-Host ("[{0}] ВНИМАНИЕ: экземпляров {1} — лишние снимаю" -f $Task, $instances.Count)
        foreach ($proc in $extras) {
            try {
                Stop-Process -Id $proc.ProcessId -Force -ErrorAction Stop
                Write-Host ("[{0}] снят лишний pid={1}" -f $Task, $proc.ProcessId)
            }
            catch {
                Write-Host ("[{0}] лишний pid={1} не снят: {2}" -f $Task, $proc.ProcessId, $_.Exception.Message)
            }
        }
    }
    return $true
}

if ($List) {
    Write-Host "Юниты стенда и их сигнатуры:"
    foreach ($key in $UnitPatterns.Keys) {
        $portInfo = if ($UnitPorts.ContainsKey($key)) { ", порт $($UnitPorts[$key])" } else { "" }
        Write-Host ("  {0,-26} {1}{2}" -f $key, $UnitPatterns[$key], $portInfo)
    }
    exit 0
}

$targets = if ($TaskName) { @($TaskName) } else { @($UnitPatterns.Keys) }
$failures = New-Object System.Collections.ArrayList

# Сторож не должен трогать юниты, пока идёт наш перезапуск.
if (-not $WhatIfOnly) {
    Set-UnitHold -Units $targets -Seconds $HoldSeconds
}

try {
    foreach ($unit in $targets) {
        if (-not $UnitPatterns.Contains($unit)) {
            Write-Host "неизвестный юнит: $unit (см. -List)"
            [void]$failures.Add("неизвестный юнит: $unit")
            continue
        }
        $pattern = $UnitPatterns[$unit]
        # Файл запуска цепочки: logs\launch\<юнит>.cmd
        $launchPattern = ([regex]::Escape($unit) + "\.cmd")
        $port = 0
        if ($UnitPorts.ContainsKey($unit)) { $port = $UnitPorts[$unit] }
        $supervisorPidFile = ""
        if ($UnitSupervisorPidFiles.ContainsKey($unit)) { $supervisorPidFile = $UnitSupervisorPidFiles[$unit] }
        Write-Host "=== $unit ==="

        if (Get-ScheduledTask -TaskName $unit -ErrorAction SilentlyContinue) {
            if ($WhatIfOnly) {
                Write-Host "[$unit] было бы: Stop-ScheduledTask"
            }
            else {
                try {
                    Stop-ScheduledTask -TaskName $unit -ErrorAction Stop
                    Write-Host "[$unit] задача остановлена"
                }
                catch {
                    Write-Host ("[{0}] задачу остановить не удалось: {1}" -f $unit, $_.Exception.Message)
                    [void]$failures.Add("${unit}: Stop-ScheduledTask — $($_.Exception.Message)")
                }
            }
        }
        else {
            Write-Host "[$unit] задачи планировщика нет — снимаю процессы напрямую"
        }

        $failed = @(Stop-UnitProcesses -Task $unit -Pattern $pattern -LaunchPattern $launchPattern -Port $port -SupervisorPidFile $supervisorPidFile)
        foreach ($f in $failed) { [void]$failures.Add("${unit}: $f") }

        # Оставшиеся файлы юнита: pid-файл beat'а без процесса — это «Pidfile
        # already exists» при следующем старте, то есть расписание молча стоит.
        if ($UnitStaleFiles.ContainsKey($unit) -and -not $WhatIfOnly) {
            foreach ($rel in $UnitStaleFiles[$unit]) {
                $file = Join-Path $repoRoot $rel
                if (Test-Path $file) {
                    Remove-Item -Path $file -Force -ErrorAction SilentlyContinue
                    if (Test-Path $file) {
                        Write-Host "[$unit] НЕ УДАЛОСЬ снести $rel (нужна повышенная сессия)"
                        [void]$failures.Add("${unit}: не снесён $rel")
                    }
                    else {
                        Write-Host "[$unit] снесён $rel"
                    }
                }
            }
        }

        # pid-файл супервизора: сняли процесс (или он уже умер) — файл протух.
        # Живой процесс (снять не смогли) — файл оставляем: по нему следующий
        # повышенный прогон найдёт супервизора (P302).
        if ($supervisorPidFile -and -not $WhatIfOnly) {
            $supFile = Join-Path $repoRoot $supervisorPidFile
            $supPid = Get-UnitSupervisorPidFromFile -RelPath $supervisorPidFile
            $supAlive = $false
            if ($supPid -gt 0) {
                $supProc = Get-Process -Id $supPid -ErrorAction SilentlyContinue
                if ($supProc -and (Test-UnitSupervisorProcessName -ImageName $supProc.ProcessName)) { $supAlive = $true }
            }
            if ($supAlive) {
                Write-Host "[$unit] pid-файл супервизора $supervisorPidFile указывает на живой pid=$supPid — оставляю"
            }
            elseif (Test-Path $supFile) {
                Remove-Item -Path $supFile -Force -ErrorAction SilentlyContinue
                if (Test-Path $supFile) {
                    Write-Host "[$unit] НЕ УДАЛОСЬ снести $supervisorPidFile (нужна повышенная сессия)"
                    [void]$failures.Add("${unit}: не снесён $supervisorPidFile")
                }
                else {
                    Write-Host "[$unit] снесён pid-файл супервизора $supervisorPidFile"
                }
            }
        }

        if ($Start) {
            if ($WhatIfOnly) {
                Write-Host "[$unit] было бы: Start-ScheduledTask"
                continue
            }
            if (-not (Start-UnitTask -Task $unit -Pattern $pattern -LaunchPattern $launchPattern -Port $port -SupervisorPidFile $supervisorPidFile)) {
                [void]$failures.Add("${unit}: не поднялся")
            }
        }
    }
}
finally {
    if (-not $WhatIfOnly) { Clear-UnitHold }
}

if ($failures.Count -gt 0) {
    Write-Host ""
    Write-Host "НЕ УДАЛОСЬ ($($failures.Count)):"
    foreach ($f in $failures) { Write-Host "  - $f" }
    Write-Host "готово (с ошибками)"
    exit 1
}

Write-Host "готово"
