# Сторож боевого контура Сарафана (Windows) — самовосстановление юнитов.
#
# Заказ владельца 09.12.2026: «прод SARAFAN после перезагрузки/включения Windows
# не поднимается сам… должен стартовать сам, в полном объёме, и сам себя
# перезапускать при сбоях — без участия владельца и без ручных команд».
#
# Что случилось 09.12 (живой замер, разбор в отчёте артефактов):
#   * 02:29 Windows Update перезагрузил машину;
#   * 02:33 поднялись три boot-триггерные задачи (setka, setka-redis,
#     setka-public-tunnel), но их цепочка cmd -> powershell умерла с 0xc0000142,
#     а обёртка wscript осталась висеть — задачи числятся «Running», а процесса
#     нет; планировщик такие задачи не перезапускает (RestartCount срабатывает
#     на ПАДЕНИЕ, а не на «завис с мёртвым потомком»);
#   * 08:22 вход владельца поднял logon-юниты: воркеры и beat умерли на
#     «Redis недоступен» (6379), веб не поднялся вовсе;
#   * отдельно: hidden_run.vbs всегда завершался кодом 0, поэтому
#     RestartCount=999 НИКОГДА не срабатывал — падение юнита было тихим.
#
# Сторож закрывает именно этот класс отказа: он **не верит состоянию задачи**
# и проверяет живое состояние — порт/процесс. Если задача «Running», а юнита
# нет — он снимает её и поднимает заново.
#
# Что проверяется по каждому юниту:
#   * postgres — порт 5433;  redis — порт 6379;  веб — порт 8000;
#   * celery worker / wave / beat, vk-bot, radar-intake — процесс по сигнатуре
#     (у них порта нет);
#   * туннель на VPS — процесс ssh.
#
# Правила:
#   * Порядок запуска — по зависимостям: postgres и redis -> веб -> воркеры,
#     beat и демоны. Юнит, у которого зависимость мертва, не поднимается.
#   * Юниты, которым нужна интерактивная сессия (воркеры, beat, демоны — они
#     ходят в сеть по логину владельца), не поднимаются, пока владелец не
#     вошёл: без сессии они получат нерабочий токен.
#   * Дубли не заводятся: если экземпляров больше одного, остаётся самый
#     старый, лишние снимаются.
#   * Ничего не публикуется наружу и в базу не пишется: сторож только
#     перезапускает процессы.
#   * Сторож защищён от гонки: эксклюзивный lock-файл, а между попытками по
#     одному юниту — пауза (cooldown), чтобы не крутить старт вхолостую.
#
# Применение:
#   powershell -ExecutionPolicy Bypass -File infra\windows\watchdog.ps1
#   powershell -ExecutionPolicy Bypass -File infra\windows\watchdog.ps1 -CheckOnly
#
# Лог: logs\setka-watchdog.log (рядом с логами остальных юнитов).

param(
    # Только проверить и написать отчёт — ничего не чинить.
    [switch]$CheckOnly,
    # Сколько секунд ждать появления порта/процесса после старта юнита.
    [int]$WaitSeconds = 90,
    # Пауза между попытками по одному юниту (секунды): не даём долбить юнит,
    # который не поднимается.
    [int]$CooldownSeconds = 600,
    # Игнорировать паузу между попытками. Ручной «подъём всего сейчас»
    # (`start-all.ps1`) не должен ждать 10 минут после прошлой неудачной
    # попытки — человек уже посмотрел и хочет повторить.
    [switch]$Force
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$logDir = Join-Path $repoRoot "logs"
if (-not (Test-Path $logDir)) {
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
}
$watchdogLog = Join-Path $logDir "setka-watchdog.log"
$lockFile = Join-Path $logDir "setka-watchdog.lock"
$stateFile = Join-Path $logDir "setka-watchdog-state.xml"
# Файл удержания: его пишет `stop-unit.ps1`, пока перезапускает юниты. Без него
# сторож (раз в 2 минуты) успевает поднять юнит между «сняли процессы» и
# «подняли задачу» — и получаются **два** экземпляра (класс отказа P255).
$holdFile = Join-Path $logDir "setka-unit-hold.json"

function Write-WatchdogLog {
    param([string]$Message, [string]$Level = "INFO")
    $line = "[{0}] {1,-5} {2}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Level, $Message
    try {
        Add-Content -Path $watchdogLog -Encoding UTF8 -Value $line
    }
    catch {
        # Лог не пишется — молча продолжаем: сторож важнее журнала.
    }
    Write-Host $line
}

# ── Эксклюзивный замок: два сторожа одновременно не работают ────────────────
# Файл открыт без разделения доступа — второй экземпляр не сможет его
# открыть и выйдет. Иначе два сторожа могли бы одновременно перезапускать
# один и тот же юнит и плодить дубли.
$lockHandle = $null
try {
    $lockHandle = [System.IO.File]::Open(
        $lockFile,
        [System.IO.FileMode]::OpenOrCreate,
        [System.IO.FileAccess]::ReadWrite,
        [System.IO.FileShare]::None)
}
catch {
    Write-WatchdogLog "другой сторож уже работает (lock занят) — выхожу" "INFO"
    exit 0
}

try {
    # ── Таблица юнитов ──────────────────────────────────────────────────────
    #
    # Proc   — сигнатура ЖИВОГО процесса (по ней считаем экземпляры и ищем
    #          дубли; обёртка powershell под неё не попадает намеренно).
    # Port   — порт, который обязан слушать (0 — порта нет).
    # Logon  — $true: юниту нужна интерактивная сессия владельца (сеть по
    #          логину); $false: поднимается без входа (S4U).
    # Deps   — что должно быть живо перед стартом.
    # Stale  — файлы, которые надо снести перед стартом (протухший pid-файл
    #          beat'а иначе блокирует старт: «Pidfile already exists»).
    # Opt    — юнит необязательный: его падение не делает прогон красным.
    $units = @(
        # PostgreSQL — Interactive, а не S4U: S4U-вход администратора даёт
        # elevated-токен, а postgres под администратором не стартует (см.
        # register-scheduled-tasks.ps1). Сторож не должен пытаться поднять его
        # без интерактивной сессии владельца.
        @{ Task = "setka-postgres"; Proc = "postgres\.exe.*pgdata"; Port = 5433; Logon = $true; Deps = @(); Stale = @(); Opt = $false },
        @{ Task = "setka-redis"; Proc = "redis-server\.exe|RedisService\.exe"; Port = 6379; Logon = $false; Deps = @(); Stale = @(); Opt = $false },
        @{ Task = "setka"; Proc = "uvicorn\s+main:app"; Port = 8000; Logon = $false; Deps = @("setka-postgres"); Stale = @(); Opt = $false },
        @{ Task = "setka-celery-worker"; Proc = "celery_app\s+worker.*--queues=celery(\s|$)"; Port = 0; Logon = $true; Deps = @("setka-postgres", "setka-redis"); Stale = @(); Opt = $false },
        @{ Task = "setka-celery-worker-wave"; Proc = "celery_app\s+worker.*--queues=wave,digest(\s|$)"; Port = 0; Logon = $true; Deps = @("setka-postgres", "setka-redis"); Stale = @(); Opt = $false },
        @{ Task = "setka-celery-worker-ads"; Proc = "celery_app\s+worker.*--queues=ads(\s|$)"; Port = 0; Logon = $true; Deps = @("setka-postgres", "setka-redis"); Stale = @(); Opt = $false },
        @{ Task = "setka-celery-beat"; Proc = "celery_app\s+beat(\s|$)"; Port = 0; Logon = $true; Deps = @("setka-redis"); Stale = @("logs\celery-beat.pid"); Opt = $false },
        @{ Task = "setka-vk-bot"; Proc = "vk_bot_daemon\.py"; Port = 0; Logon = $true; Deps = @("setka-postgres", "setka-redis"); Stale = @(); Opt = $false },
        @{ Task = "setka-radar-intake"; Proc = "radar_intake_daemon\.py"; Port = 0; Logon = $true; Deps = @("setka-postgres", "setka-redis"); Stale = @(); Opt = $false },
        @{ Task = "setka-public-tunnel"; Proc = "ssh\.exe.*-R\s+127\.0\.0\.1:\d+:127\.0\.0\.1:\d+"; Port = 0; Logon = $false; Deps = @("setka"); Stale = @(); Opt = $true; Names = @("ssh.exe") }
    )

    # ── Состояние (кулдауны между попытками) ────────────────────────────────
    #
    # Hashtable, а не PSCustomObject: под StrictMode обращение к свойству
    # PSCustomObject по имени через .Properties[] при отсутствии ключа даёт
    # $null, и следующее обращение к .Value роняет весь прогон. Hashtable
    # ведёт себя предсказуемо. Хранение — CLIXML (в PowerShell 5.1 нет
    # ConvertFrom-Json -AsHashtable).
    $state = @{}
    if (Test-Path $stateFile) {
        try {
            $loaded = Import-Clixml -Path $stateFile -ErrorAction Stop
            if ($loaded -is [hashtable]) { $state = $loaded }
            else { Write-WatchdogLog "файл состояния имеет неожиданный формат — начинаю с чистого" "WARN" }
        }
        catch {
            Write-WatchdogLog "файл состояния не прочитан ($($_.Exception.Message)) — начинаю с чистого" "WARN"
            $state = @{}
        }
    }

    function Get-StateValue {
        param([string]$UnitName, [string]$Key)
        if ($state.ContainsKey($UnitName)) {
            $entry = $state[$UnitName]
            if ($entry -is [hashtable] -and $entry.ContainsKey($Key)) { return $entry[$Key] }
        }
        return $null
    }

    function Set-StateValue {
        param([string]$UnitName, [string]$Key, $Value)
        if (-not $state.ContainsKey($UnitName)) { $state[$UnitName] = @{} }
        $state[$UnitName][$Key] = $Value
    }

    # ── Сбор живого состояния ───────────────────────────────────────────────
    function Get-LiveProcesses {
        # Командная строка процесса в сессии 0 (S4U) из обычной сессии не
        # читается — поэтому процессы S4U-юнитов видны по ИМЕНИ и по порту,
        # а не по сигнатуре. Порт — основной признак для них.
        return @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -and $_.CommandLine -notmatch "watchdog\.ps1" })
    }

    function Get-PortHolders {
        param([int]$Port)
        if ($Port -le 0) { return @() }
        try {
            return @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
                Select-Object -ExpandProperty OwningProcess -Unique)
        }
        catch {
            return @()
        }
    }

    function Test-UnitAlive {
        param([hashtable]$Unit, $Processes)
        $holders = @(Get-PortHolders -Port $Unit.Port)
        if ($Unit.Port -gt 0) {
            # Порт слушается — юнит жив (это сильнее сигнатуры: процесс может
            # быть не виден из сессии, а сокет — виден всегда).
            if ($holders.Count -gt 0) { return $true }
        }
        $matched = @($Processes | Where-Object { $_.CommandLine -match $Unit.Proc })
        if ($matched.Count -gt 0) { return $true }
        # Запасной признак — по ИМЕНИ процесса: у процессов сессии 0 (S4U)
        # командная строка из обычной сессии не читается, сигнатурный признак
        # не срабатывает, а процесс жив. Без такой поправки живой туннель
        # выглядел бы мёртвым, и сторож рубил бы его каждые 10 минут.
        if ($Unit.ContainsKey("Names") -and $Unit.Names) {
            # Get-Process -Name ждёт имя БЕЗ расширения («ssh», а не «ssh.exe»).
            $names = @($Unit.Names | ForEach-Object { [System.IO.Path]::GetFileNameWithoutExtension([string]$_) })
            $named = @(Get-Process -Name $names -ErrorAction SilentlyContinue)
            if ($named.Count -gt 0) { return $true }
        }
        return $false
    }

    function Get-UnitInstances {
        param([hashtable]$Unit, $Processes)
        $holders = @(Get-PortHolders -Port $Unit.Port)
        if ($Unit.Port -gt 0 -and $holders.Count -gt 0) {
            $out = @()
            foreach ($h in $holders) {
                $p = $Processes | Where-Object { $_.ProcessId -eq $h } | Select-Object -First 1
                $out += [PSCustomObject]@{
                    ProcessId   = $h
                    CommandLine = if ($p) { $p.CommandLine } else { "(держатель порта $($Unit.Port) — командная строка не видна)" }
                    Created     = $null
                }
            }
            return $out
        }
        return @($Processes | Where-Object { $_.CommandLine -match $Unit.Proc } |
            ForEach-Object { [PSCustomObject]@{ ProcessId = $_.ProcessId; CommandLine = $_.CommandLine; Created = $_.CreationDate } })
    }

    function Test-InteractiveSession {
        # Есть ли сессия владельца: без неё юниты с Logon=$true работать не
        # будут (нет сети по логину), и запускать их бессмысленно.
        return [bool](Get-Process -Name explorer -ErrorAction SilentlyContinue)
    }

    function Get-HeldUnits {
        # Юниты, которые сейчас перезапускает stop-unit.ps1 (удержание).
        #
        # Файл кладёт `stop-unit.ps1`, срок удержания — внутри. Просроченное
        # удержание игнорируем: иначе забытый файл заморозил бы юнит навсегда.
        $held = @()
        if (-not (Test-Path $holdFile)) { return $held }
        try {
            $data = Get-Content -Path $holdFile -Raw -ErrorAction Stop | ConvertFrom-Json
            $until = [datetime]::Parse($data.until)
            if ($until -gt (Get-Date)) {
                foreach ($name in @($data.units)) { $held += [string]$name }
            }
            else {
                Write-WatchdogLog "удержание сторожа просрочено — больше не действует" "INFO"
            }
        }
        catch {
            Write-WatchdogLog "файл удержания не прочитан ($($_.Exception.Message)) — игнорирую" "WARN"
        }
        return $held
    }

    function Get-TaskState {
        param([string]$UnitName)
        $t = Get-ScheduledTask -TaskName $UnitName -ErrorAction SilentlyContinue
        if (-not $t) { return "Missing" }
        return [string]$t.State
    }

    function Remove-StaleFiles {
        param([hashtable]$Unit)
        foreach ($rel in $Unit.Stale) {
            $file = Join-Path $repoRoot $rel
            if (-not (Test-Path $file)) { continue }
            $pidInFile = 0
            try { $pidInFile = [int](Get-Content $file -Raw -ErrorAction Stop).Trim() } catch { $pidInFile = 0 }
            $alive = $false
            if ($pidInFile -gt 0) {
                $alive = [bool](Get-Process -Id $pidInFile -ErrorAction SilentlyContinue)
            }
            if ($alive) {
                Write-WatchdogLog "$($Unit.Task): pid-файл $rel указывает на живой pid=$pidInFile — не трогаю" "WARN"
                continue
            }
            try {
                Remove-Item -Path $file -Force -ErrorAction Stop
                Write-WatchdogLog "$($Unit.Task): снесён протухший $rel (pid=$pidInFile не в процессах)" "INFO"
            }
            catch {
                Write-WatchdogLog "$($Unit.Task): НЕ УДАЛОСЬ снести $rel ($($_.Exception.Message))" "WARN"
            }
        }
    }

    function Stop-UnitProcesses {
        param([hashtable]$Unit, $Processes)
        $instances = @(Get-UnitInstances -Unit $Unit -Processes $Processes)
        if ($instances.Count -eq 0) { return 0 }
        foreach ($inst in $instances) {
            Write-WatchdogLog "$($Unit.Task): снимаю лишний/мёртвый экземпляр pid=$($inst.ProcessId)" "INFO"
            try {
                Stop-Process -Id $inst.ProcessId -Force -ErrorAction Stop
            }
            catch {
                Write-WatchdogLog "$($Unit.Task): не смог снять pid=$($inst.ProcessId): $($_.Exception.Message)" "WARN"
            }
        }
        return $instances.Count
    }

    function Start-UnitTask {
        param([hashtable]$Unit)
        Remove-StaleFiles -Unit $Unit
        try {
            $taskName = [string]$Unit.Task
            Start-ScheduledTask -TaskName $taskName -ErrorAction Stop
            Write-WatchdogLog "$($Unit.Task): задача запущена, жду юнит…" "INFO"
        }
        catch {
            Write-WatchdogLog "$($Unit.Task): НЕ УДАЛОСЬ запустить задачу: $($_.Exception.Message)" "ERROR"
            return $false
        }
        $deadline = (Get-Date).AddSeconds($WaitSeconds)
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Seconds 3
            $procs = Get-LiveProcesses
            if (Test-UnitAlive -Unit $Unit -Processes $procs) {
                Write-WatchdogLog "$($Unit.Task): юнит поднялся" "INFO"
                return $true
            }
        }
        Write-WatchdogLog "$($Unit.Task): юнит НЕ поднялся за $WaitSeconds с (смотри лог юнита)" "ERROR"
        return $false
    }

    function Test-Cooldown {
        param([string]$UnitName)
        if ($Force) { return $false }
        $lastTry = Get-StateValue -UnitName $UnitName -Key "LastTry"
        if (-not $lastTry) { return $false }
        try {
            $age = ((Get-Date) - [datetime]$lastTry).TotalSeconds
        }
        catch {
            return $false
        }
        return ($age -lt $CooldownSeconds)
    }

    # ── Основной проход ─────────────────────────────────────────────────────
    $hasSession = Test-InteractiveSession
    $mode = if ($CheckOnly) { "проверка" } else { "починка" }
    $sessionState = if ($hasSession) { "есть" } else { "нет" }
    Write-WatchdogLog "старт прогона: сессия владельца=$sessionState, режим=$mode"

    $aliveMap = @{}
    $failed = @()
    $held = @(Get-HeldUnits)
    if ($held.Count -gt 0) {
        Write-WatchdogLog "удержание сторожа: $($held -join ', ') — не трогаю (перезапускает stop-unit.ps1)" "INFO"
    }

    foreach ($unit in $units) {
        # Юнит на удержании: его сейчас перезапускают вручную (stop-unit.ps1).
        # Трогать его нельзя — иначе тот же юнит поднимется дважды.
        if ($held -contains [string]$unit.Task) {
            $aliveMap[$unit.Task] = $true
            continue
        }
        $procs = Get-LiveProcesses
        $alive = Test-UnitAlive -Unit $unit -Processes $procs
        $instances = @(Get-UnitInstances -Unit $unit -Processes $procs)
        $taskState = Get-TaskState -UnitName $unit.Task
        $aliveMap[$unit.Task] = $alive

        if ($alive) {
            # Живой — проверяем дубли: оставляем самый старый экземпляр.
            if ($instances.Count -gt 1) {
                $ordered = @($instances | Sort-Object -Property @{Expression = {
                            if ($_.Created -and $_.Created -ne $null) { [datetime]$_.Created } else { [datetime]::MaxValue }
                        } })
                $keep = $ordered[0]
                $extra = @($ordered | Select-Object -Skip 1)
                Write-WatchdogLog "$($unit.Task): экземпляров $($instances.Count) — лишние убираю (оставляю pid=$($keep.ProcessId))" "WARN"
                if (-not $CheckOnly) {
                    foreach ($e in $extra) {
                        try { Stop-Process -Id $e.ProcessId -Force -ErrorAction Stop }
                        catch { Write-WatchdogLog "$($unit.Task): не смог снять дубль pid=$($e.ProcessId): $($_.Exception.Message)" "WARN" }
                    }
                }
            }
            # Юнит жив, а его задача НЕ выполняется: значит супервизора нет
            # (задачу остановили, а процесс-сирота уцелел). Падать юниту
            # больше некуда — ничто его не поднимет. Возвращаем задачу.
            # Второго экземпляра не будет: скрипты запуска умеют проверять
            # «уже запущено» (common.ps1 -> Wait-StandUnitFree), а супервизор
            # веба по порту второй не плодит.
            if ($taskState -ne "Running" -and $taskState -ne "Missing") {
                if (Test-Cooldown -UnitName $unit.Task) {
                    Write-WatchdogLog "$($unit.Task): юнит жив, задача не выполняется — пауза после прошлой попытки" "INFO"
                }
                else {
                    Write-WatchdogLog "$($unit.Task): юнит жив, но задача не выполняется (состояние $taskState) — возвращаю супервизора" "WARN"
                    if (-not $CheckOnly) {
                        Set-StateValue -UnitName $unit.Task -Key "LastTry" -Value (Get-Date).ToString("o")
                        try {
                            Start-ScheduledTask -TaskName ([string]$unit.Task) -ErrorAction Stop
                            Write-WatchdogLog "$($unit.Task): задача запущена (супервизор возвращён)" "INFO"
                        }
                        catch {
                            Write-WatchdogLog "$($unit.Task): не удалось вернуть супервизора: $($_.Exception.Message)" "WARN"
                        }
                    }
                }
            }
            continue
        }

        # Юнит мёртв. Разбираемся, почему, и чиним.
        $reason = "юнит мёртв"
        if ($taskState -eq "Running") {
            $reason = "задача числится Running, а юнита нет (зависшая обёртка — класс отказа 09.12)"
        }
        elseif ($taskState -eq "Missing") {
            $reason = "задачи планировщика нет"
        }
        Write-WatchdogLog "$($unit.Task): МЁРТВ ($reason)" "ERROR"

        if ($CheckOnly) { continue }

        # Зависимости: не поднимаем юнит, если мёртла его опора.
        $depDead = @()
        foreach ($dep in $unit.Deps) {
            if (-not $aliveMap.ContainsKey($dep) -or -not $aliveMap[$dep]) { $depDead += $dep }
        }
        if ($depDead.Count -gt 0) {
            Write-WatchdogLog "$($unit.Task): не поднимаю — мертва зависимость: $($depDead -join ', ')" "WARN"
            continue
        }

        if ($unit.Logon -and -not $hasSession) {
            Write-WatchdogLog "$($unit.Task): не поднимаю — нет интерактивной сессии владельца (юнит требует логина)" "WARN"
            continue
        }

        # Кулдаун: не долбим юнит, который недавно не поднялся.
        if (Test-Cooldown -UnitName $unit.Task) {
            Write-WatchdogLog "$($unit.Task): пауза после прошлой попытки — повтор позже" "INFO"
            continue
        }
        Set-StateValue -UnitName $unit.Task -Key "LastTry" -Value (Get-Date).ToString("o")

        # Снимаем зависшую задачу — иначе Start-ScheduledTask не сработает
        # (MultipleInstances=IgnoreNew не даст второй экземпляр задачи).
        if ($taskState -eq "Running") {
            try {
                $taskName = [string]$unit.Task
                Stop-ScheduledTask -TaskName $taskName -ErrorAction Stop
                Write-WatchdogLog "$($Unit.Task): снял зависшую задачу" "INFO"
                Start-Sleep -Seconds 3
            }
            catch {
                Write-WatchdogLog "$($Unit.Task): Stop-ScheduledTask не сработал: $($_.Exception.Message)" "WARN"
            }
        }

        # Сироты: процесс мог пережить остановку задачи (классика этого
        # контура) — и тогда следующий старт упрётся в «address already in use».
        $stopped = Stop-UnitProcesses -Unit $unit -Processes (Get-LiveProcesses)
        if ($stopped -gt 0) { Start-Sleep -Seconds 2 }

        $ok = Start-UnitTask -Unit $unit
        $aliveMap[$unit.Task] = $ok
        if (-not $ok -and -not $unit.Opt) { $failed += $unit.Task }
    }

    # ── Итог ────────────────────────────────────────────────────────────────
    $summary = @()
    foreach ($unit in $units) {
        $st = $aliveMap[$unit.Task]
        $mark = if ($st) { "ok" } else { "МЁРТВ" }
        $summary += ("{0}={1}" -f $unit.Task, $mark)
    }
    Write-WatchdogLog ("итог: " + ($summary -join " "))
    if ($failed.Count -gt 0) {
        Write-WatchdogLog ("не поднялись: " + ($failed -join ", ")) "ERROR"
    }

    try {
        $state | Export-Clixml -Path $stateFile -Depth 5
    }
    catch {
        Write-WatchdogLog "состояние не сохранено: $($_.Exception.Message)" "WARN"
    }
}
finally {
    if ($lockHandle) {
        try { $lockHandle.Close() } catch { }
        try { Remove-Item -Path $lockFile -Force -ErrorAction SilentlyContinue } catch { }
    }
}
