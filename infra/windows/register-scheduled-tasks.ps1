# Регистрация задач планировщика Windows — замена systemd-юнитов Сарафана.
#
# На проде unit-файл systemd даёт три вещи: автостарт вместе с машиной
# (`WantedBy=multi-user.target`), перезапуск при падении (`Restart=always`)
# и «не убивать при остановке» (`KillMode`). Планировщик задач Windows
# умеет всё то же — и это ближайший аналог, потому что он **переживает
# закрытие окна**: процесс живёт в сессии пользователя, а не в окне.
#
# Отличия, которые надо знать заранее:
#
# * **Запуск — по входу в систему.** С триггером «при входе» задачи
#   стартуют, когда владелец залогинился. Пока никто не вошёл — стенд не
#   работает. Альтернатива «при старте системы» требует записи пароля
#   учётной записи в задаче, а это ровно то, чего канон не хочет.
# * **Уровень запуска — `Interactive`:** процесс идёт в сессии пользователя
#   и therefore имеет сеть (S4U — без сети, а VK и DeepSeek без сети не
#   работают).
# * **Перезапуск:** `RestartCount` + `RestartInterval` — аналог
#   `Restart=always`/`RestartSec=10`. Лимит снят (`RestartCount 999`),
#   потому что Windows всё равно считает его конечным.
# * **Время выполнения — ноль** (`ExecutionTimeLimit = 0`): иначе Windows
#   убьёт «зависшую» задачу через 72 часа. Это ровно тот случай, когда
#   система молча перестаёт публиковать.
#
# Применение:
#   powershell -ExecutionPolicy Bypass -File infra\windows\register-scheduled-tasks.ps1
#   powershell -ExecutionPolicy Bypass -File infra\windows\register-scheduled-tasks.ps1 -List
#   powershell -ExecutionPolicy Bypass -File infra\windows\register-scheduled-tasks.ps1 -Unregister

param(
    [switch]$Unregister,
    [switch]$List,
    [string]$EnvFile = "",
    # Зарегистрировать только выбранные юниты (например, новый воркер на живом
    # стенде), не пересоздавая задачи работающих. Сторож и бэкап не трогаются.
    [string[]]$Only = @()
)

. "$PSScriptRoot\common.ps1"

$repoRoot = Get-StandRepoRoot

# Юнит прода → скрипт запуска на Windows. Имена задач совпадают с именами
# юнитов: так проще сверять «что чем заменено».
#
# Флаг `NoLogin = $true` — юнит должен подниматься БЕЗ входа пользователя в
# систему (заказ владельца 2026-11-27: «сайт должен работать после
# перезагрузки компьютера без входа в систему»). Для таких юнитов триггер —
# «при старте системы», а вход — S4U (без сохранения пароля учётной записи в
# задаче; право «Log on as a batch job» у группы Users на машине есть).
#
# ⚠️ **PostgreSQL — исключение из `NoLogin`.** S4U-вход администратора даёт
# elevated-токен (без UAC-разделения), а PostgreSQL отказывается работать под
# администратором: `logs\pg-stand.log` → «Запускать PostgreSQL под именем
# пользователя с правами администратора не разрешается». Поэтому
# `setka-postgres` — Interactive, как воркеры. Публикация всё равно начинается
# только после входа владельца (воркеры и beat — Interactive), так что
# отдельный автозапуск БД без входа смысла не добавляет. Для настоящего
# no-login нужен отдельный non-admin пользователь — это отдельное решение.
#
# Почему не все юниты такие: воркеры и beat поднимают CLI-движок MiniMax и
# прочие консольные инструменты, которым нужна интерактивная сессия; их
# перевод на S4U — отдельное решение владельца (см. PENDING). Юниты без
# флага работают как раньше: «при входе в систему», в сессии владельца.
$units = @(
    # PostgreSQL — боевой кластер на порту 5433 (portable-сборка в
    # downloads\pgsql, данные в downloads\pgdata). На 5432 на этой машине
    # стоит ЧУЖОЙ PostgreSQL (служба postgresql-x64-17) — его не трогаем.
    #
    # Почему это задача, а не служба Windows: portable-сборка не ставится
    # установщиком, и до 02.12 база вообще не поднималась после перезагрузки
    # машины — контур лежал 26 ч 58 мин (P274). Плюс важная деталь: запущенная
    # из сессии агента база остаётся дочерним процессом этой сессии и умирает
    # вместе с ней (Windows сносит дерево процессов: 0xC0000142). Под
    # планировщиком база живёт своей жизнью.
    @{ Name = "setka-postgres"; Script = "start-postgres.ps1"; Description = "SETKA PostgreSQL (боевая база, порт 5433)"; NoEnv = $true },
    @{ Name = "setka"; Script = "start-web.ps1"; Description = "SETKA FastAPI (веб-интерфейс)"; NoLogin = $true },
    @{ Name = "setka-celery-worker"; Script = "start-worker.ps1"; Description = "SETKA Celery Worker (очередь celery)" },
    @{ Name = "setka-celery-worker-wave"; Script = "start-wave-worker.ps1"; Description = "SETKA Celery Worker (очереди wave,digest)" },
    @{ Name = "setka-celery-worker-ads"; Script = "start-ads-worker.ps1"; Description = "SETKA Celery Worker (очередь ads)" },
    @{ Name = "setka-celery-beat"; Script = "start-beat.ps1"; Description = "SETKA Celery Beat (расписание)" },
    @{ Name = "setka-vk-bot"; Script = "start-vk-bot.ps1"; Description = "SETKA VK bot (Bots Long Poll)" },
    @{ Name = "setka-radar-intake"; Script = "start-radar-intake.ps1"; Description = "SETKA radar intake (VK Long Poll + Telegram getUpdates)" },
    # Обратный SSH-туннель на боевой VPS: публичная витрина САРАФАНА
    # (валентин.вмалмыже.рф) с данными с этой машины. Env-файл ему не нужен —
    # он запускает ssh, а не приложение (NoEnv). Без входа в систему туннель
    # тоже должен подниматься, иначе публичный сайт ляжет до входа владельца.
    @{ Name = "setka-public-tunnel"; Script = "start-tunnel.ps1"; Description = "Обратный SSH-туннель на VPS: публичная витрина САРАФАНА"; NoEnv = $true; NoLogin = $true },
    # Redis — брокер celery и общий кеш. До 27.11 он был просто процессом,
    # запущенным вручную, и после перезагрузки не появлялся: без него не
    # работают ни воркеры, ни ограничения движка. Службой Windows он не
    # стал: на папку с бинарниками доступ есть только у владельца, а
    # LocalSystem (под которым идёт служба) к ней не допущен — отсюда
    # «Access is denied» при старте. Задача с S4U работает под владельцем и
    # поднимается без входа в систему.
    @{ Name = "setka-redis"; Script = "start-redis.ps1"; Description = "Redis локального стенда (брокер celery и общий кеш)"; NoEnv = $true; NoLogin = $true }
)

if ($List) {
    Get-ScheduledTask -TaskName "setka*" -ErrorAction SilentlyContinue |
        Select-Object TaskName, State | Format-Table -AutoSize
    exit 0
}

if ($Unregister) {
    foreach ($unit in $units) {
        if (Get-ScheduledTask -TaskName $unit.Name -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskName $unit.Name -Confirm:$false
            Write-Host "снята задача: $($unit.Name)"
        }
    }
    exit 0
}

if (-not (Get-Command Register-ScheduledTask -ErrorAction SilentlyContinue)) {
    Write-Error "модуль ScheduledTasks недоступен (нужна Windows 8+/Server 2012+)"
    exit 2
}

$userId = "$env:USERDOMAIN\$env:USERNAME"
$failedTasks = @()
foreach ($unit in $units) {
    if ($Only.Count -gt 0 -and ($Only -notcontains [string]$unit.Name)) { continue }
    $scriptPath = Join-Path $PSScriptRoot $unit.Script
    if (-not (Test-Path $scriptPath)) {
        Write-Error "нет скрипта запуска: $scriptPath"
        exit 2
    }

    # ⚠️ ContainsKey, а не `$unit.NoEnv`: обращение к ОТСУТСТВУЮЩЕМУ ключу
    # хеша под Set-StrictMode (common.ps1) роняет строку — и переменная
    # $envArg остаётся от ПРЕДЫДУЩЕГО юнита. Так юнит без NoEnv получал
    # чужой env-файл, а юнит с флагом NoEnv — чужой (или никакой).
    $envArg = ""
    if ($EnvFile -and $unit.ContainsKey("NoEnv") -and -not $unit.NoEnv) {
        $envArg = "-EnvFile `"$EnvFile`""
    }

    # Тихий запуск. Задача выполняется в сессии владельца, поэтому любая
    # консольная программа создаёт на экране окно. Скрытие стиля окна его
    # прячет, но не отменяет создания — на быстрых машинах это вспышка.
    # Поэтому действием задачи стоит wscript.exe (приложение без консоли),
    # а он запускает цепочку cmd -> powershell -> python скрыто.
    # Цепочка лежит в .cmd-файле: так в аргументы не тащится экранирование
    # кавычек, а планировщик получает одну короткую команду.
    $launchDir = Join-Path $repoRoot "logs\launch"
    New-Item -ItemType Directory -Force -Path $launchDir | Out-Null
    $cmdFile = Join-Path $launchDir "$($unit.Name).cmd"
    $cmdBody = @"
@echo off
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "$scriptPath" -Foreground $envArg
"@
    Set-Content -Path $cmdFile -Value $cmdBody -Encoding ASCII

    $vbs = Join-Path $PSScriptRoot "hidden_run.vbs"
    if (-not (Test-Path $vbs)) {
        Write-Error "нет скрытого лаунчера: $vbs"
        exit 2
    }

    $action = New-ScheduledTaskAction `
        -Execute "$env:SystemRoot\System32\wscript.exe" `
        -Argument "//nologo `"$vbs`" `"$cmdFile`"" `
        -WorkingDirectory $repoRoot

    # Триггер и вход — по флагу NoLogin:
    #   * обычный юнит — «при входе в систему», LogonType Interactive:
    #     процесс живёт в сессии владельца (интерактивная среда нужна
    #     консольным инструментам движка);
    #   * юнит с NoLogin — «при старте системы», LogonType S4U: поднимается
    #     без входа владельца и БЕЗ сохранения его пароля в задаче
    #     (S4U = «Log on as a batch job», право у группы Users есть).
    #
    # ⚠️ ContainsKey — по той же причине, что и в NoEnv выше: отсутствующий
    # ключ под StrictMode роняет строку, и юнит наследует триггер предыдущего.
    $noLogin = $unit.ContainsKey("NoLogin") -and [bool]$unit.NoLogin
    if ($noLogin) {
        $trigger = New-ScheduledTaskTrigger -AtStartup
        # Пауза после старта системы: сеть и PostgreSQL к этому моменту ещё
        # поднимаются, а S4U-задача стартует сразу. Сама пауза не страшна:
        # у каждого такого юнита есть перезапуск, а туннель вдобавок
        # переподключается сам.
        #
        # ⚠️ Пауза увеличена с 1 до 3 минут (09.12.2026): после перезагрузки
        # от Windows Update в 02:33 цепочка cmd → powershell юнитов падала с
        # 0xc0000142 («Ошибка при запуске приложения») — система ещё не успела
        # поднять сессию. Три минуты — это запас на то, чтобы Windows
        # доехала до состояния, в котором процесс запускается нормально.
        $trigger.Delay = "PT3M"
        $principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType S4U -RunLevel Limited
        # Второй триггер — «при входе в систему». Если загрузка прошла криво и
        # юнит не поднялся, вход владельца даёт ему второй шанс подняться
        # БЕЗ ручных команд. Само по себе это не чинит зависшую задачу
        # (MultipleInstances=IgnoreNew не даст второй экземпляр) — это делает
        # сторож (infra\windows\watchdog.ps1).
        $logonTrigger = New-ScheduledTaskTrigger -AtLogOn -User $userId
        $triggers = @($trigger, $logonTrigger)
    }
    else {
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $userId
        $principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited
        $triggers = @($trigger)
    }

    $settings = New-ScheduledTaskSettingsSet `
        -RestartCount 999 `
        -RestartInterval (New-TimeSpan -Minutes 1) `
        -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -MultipleInstances IgnoreNew `
        -StartWhenAvailable `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries

    try {
        Register-ScheduledTask -TaskName $unit.Name -Action $action -Trigger $triggers `
            -Principal $principal -Settings $settings -Description $unit.Description `
            -Force | Out-Null
        Write-Host "зарегистрирована задача: $($unit.Name) — $($unit.Description)"
    }
    catch {
        # S4U-задачи (при старте системы, без пароля) регистрируются только
        # с правами администратора: без них — «Access is denied». Это НЕ тихая
        # ошибка: задачи без автостарта — ровно тот отказ, который 09.12
        # оставил контур мёртвым. Поэтому — явное сообщение и подсказка.
        Write-Warning "НЕ зарегистрирована задача $($unit.Name): $($_.Exception.Message)"
        $failedTasks += $unit.Name
    }
}

# Только выбранные юниты: сторож и бэкап не пересоздаём, чтобы не трогать
# работающие задачи. Ненулевой код — если регистрация выбранного юнита не удалась.
if ($Only.Count -gt 0) {
    if ($failedTasks.Count -gt 0) { exit 1 }
    exit 0
}

# --- Задача сторожа: самовосстановление контура -----------------------------
#
# Заказ владельца 09.12.2026: «прод не поднимается сам после перезагрузки,
# должен стартовать сам и сам себя перезапускать при сбоях, без участия
# владельца и без ручных команд».
#
# Что регистрируем:
#   * задача `setka-watchdog` — сторож (infra\windows\watchdog.ps1): раз в
#     две минуты проверяет порты и процессы всех юнитов, поднимает мёртвые,
#     снимает задвоения и чинит ЗАВИСШИЕ задачи (задача «Running», а юнита
#     нет — ровно тот отказ, который 09.12 оставил контур мёртвым);
#   * триггеры: «при старте системы» (через минуту), «при входе» и повтор
#     каждые две минуты;
#   * правило: «не запускать вторую копию, если задача уже выполняется»
#     (MultipleInstances = IgnoreNew) + перезапуск при сбое (RestartCount 999,
#     интервал 1 минута) + ExecutionTimeLimit = 0 (иначе Windows убьёт задачу
#     через 72 часа — и контур замолчит на трое суток).
#
# Уровень запуска: если скрипт запущен с правами администратора — S4U (запуск
# на старте системы, без входа владельца, без сохранения пароля). Если прав
# нет — Interactive: сторож работает, пока владелец залогинен, и об этом
# честно пишет в консоль и в лог.
$watchdogScript = Join-Path $PSScriptRoot "watchdog.ps1"
if (-not (Test-Path $watchdogScript)) {
    Write-Error "нет скрипта сторожа: $watchdogScript"
    exit 2
}

$watchdogCmdFile = Join-Path $launchDir "setka-watchdog.cmd"
$watchdogCmdBody = @"
@echo off
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "$watchdogScript" >> "$launchDir\setka-watchdog.out.log" 2>&1
"@
Set-Content -Path $watchdogCmdFile -Value $watchdogCmdBody -Encoding ASCII

$watchdogAction = New-ScheduledTaskAction `
    -Execute "$env:SystemRoot\System32\wscript.exe" `
    -Argument "//nologo `"$vbs`" `"$watchdogCmdFile`"" `
    -WorkingDirectory $repoRoot

# Повтор каждые две минуты: «-Once» с повтором на год — это штатный способ
# задать «каждую N минут» в планировщике (у него нет отдельного триггера
# «каждые N минут»).
$watchdogRepeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) `
    -RepetitionInterval (New-TimeSpan -Minutes 2) `
    -RepetitionDuration (New-TimeSpan -Days 3650)
$watchdogBoot = New-ScheduledTaskTrigger -AtStartup
$watchdogBoot.Delay = "PT1M"
$watchdogLogon = New-ScheduledTaskTrigger -AtLogOn -User $userId

$isElevated = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)

$watchdogSettings = New-ScheduledTaskSettingsSet `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries

try {
    if ($isElevated) {
        $watchdogPrincipal = New-ScheduledTaskPrincipal -UserId $userId -LogonType S4U -RunLevel Limited
    }
    else {
        $watchdogPrincipal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited
    }
    Register-ScheduledTask -TaskName "setka-watchdog" -Action $watchdogAction `
        -Trigger @($watchdogBoot, $watchdogLogon, $watchdogRepeat) `
        -Principal $watchdogPrincipal -Settings $watchdogSettings `
        -Description "SETKA: сторож боевого контура (порты, процессы, зависшие задачи)" `
        -Force | Out-Null
    Write-Host "зарегистрирована задача: setka-watchdog — сторож боевого контура (каждые 2 минуты)"
    if (-not $isElevated) {
        Write-Host ""
        Write-Host "⚠️ Сторож зарегистрирован как Interactive: он работает, пока владелец залогинен."
        Write-Host "   Чтобы сторож поднимал контур СРАЗУ после загрузки Windows (без входа),"
        Write-Host "   запусти ОДИН раз от администратора:"
        Write-Host "   powershell -ExecutionPolicy Bypass -File infra\windows\apply-autostart.ps1"
    }
}
catch {
    Write-Warning "НЕ зарегистрирована задача setka-watchdog: $($_.Exception.Message)"
    $failedTasks += "setka-watchdog"
}

# --- Задача ежедневного бэкапа: НЕ по входу, а по часу (03:00). ---
# На боевом боксе это делал cron, который с октября падал на разборе
# DATABASE_URL и оставлял пустые файлы (P242) — то есть рабочего бэкапа
# боевой базы не было полгода. После переезда локальная машина — единственное
# место, где лежит боевая база, поэтому бэкап здесь обязателен.
$backupScript = Join-Path $PSScriptRoot "backup_db.ps1"
if (-not (Test-Path $backupScript)) {
    Write-Error "нет скрипта бэкапа: $backupScript"
    exit 2
}
$launchDir = Join-Path $repoRoot "logs\launch"
New-Item -ItemType Directory -Force -Path $launchDir | Out-Null
$backupCmd = Join-Path $launchDir "sarafan-db-backup.cmd"
$backupBody = @"
@echo off
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "$backupScript"
"@
Set-Content -Path $backupCmd -Value $backupBody -Encoding ASCII

$backupAction = New-ScheduledTaskAction `
    -Execute "$env:SystemRoot\System32\wscript.exe" `
    -Argument "//nologo `"$vbs`" `"$backupCmd`"" `
    -WorkingDirectory $repoRoot
$backupTrigger = New-ScheduledTaskTrigger -Daily -At 03:00
$backupPrincipal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited
$backupSettings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName "sarafan-db-backup" -Action $backupAction -Trigger $backupTrigger `
    -Principal $backupPrincipal -Settings $backupSettings `
    -Description "SETKA: ежедневный дамп локальной боевой базы (03:00)" -Force | Out-Null
Write-Host "зарегистрирована задача: sarafan-db-backup — ежедневный дамп базы (03:00)"

Write-Host ""
if ($failedTasks.Count -gt 0) {
    Write-Host "⚠️ Не зарегистрированы задачи: $($failedTasks -join ', ')"
    Write-Host "   S4U-задачи (при старте системы, без пароля) требуют прав администратора."
    Write-Host "   Запусти ОДИН раз от администратора:"
    Write-Host "   powershell -ExecutionPolicy Bypass -File infra\windows\apply-autostart.ps1"
    Write-Host ""
}
Write-Host "Проверка: Get-ScheduledTask -TaskName 'setka*'"
Write-Host "Запуск сейчас: Start-ScheduledTask -TaskName 'setka'"
Write-Host "Состояние контура: powershell -ExecutionPolicy Bypass -File infra\windows\watchdog.ps1 -CheckOnly"
