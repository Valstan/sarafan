# Веб Сарафана на Windows — замена systemd-юнита `setka`.
#
# На проде: uvicorn слушает 127.0.0.1:8000, за ним — nginx с доменом.
# На локальной машине nginx не нужен: интерфейс открывается прямо по
# http://127.0.0.1:8000 — и слушать что-то кроме 127.0.0.1 нельзя
# (машина владельца в домашней сети, а не боевой сервер).

param(
    [string]$EnvFile = "",
    [int]$Port = 8000,
    # Имя НЕ $Host: в PowerShell $Host — автоматическая переменная,
    # переопределить её нельзя.
    [string]$BindAddress = "127.0.0.1",
    [switch]$Foreground
)

. "$PSScriptRoot\common.ps1"

$null = Initialize-StandEnvironment -EnvFile $EnvFile

if ($Foreground) {
    # Режим планировщика: скрипт не «ждёт один процесс», а **супервизит**:
    # держит ровно один живой экземпляр и сам поднимает новый, если тот упал.
    #
    # Почему не «просто ждать процесса»: остановка задачи убивает обёртку
    # (powershell), но не python — тот остаётся сиротой и держит порт. Следующая
    # попытка старта падает с «address already in use», задача уходит в цикл
    # ошибок, а страница при этом жива и никто не понимает, что происходит.
    # Супервизор различает три состояния: порт занят живым экземпляром (не
    # плодим второй), порт свободен (поднимаем свой), экземпляр умер (поднимаем).
    #
    # Свой лог — обязателен: окно скрыто, и без файла не видно ни слова о том,
    # что супервизор делает. Молчащий супервизор — это ровно тот класс отказа,
    # о котором предупреждает канон: «процесс жив, а что он делает — неизвестно».
    $supervisorLog = Join-Path (Join-Path $PSScriptRoot "..\..") "logs\setka-web-supervisor.log"

    function Write-SupervisorLog {
        param([string]$Message)
        try {
            Add-Content -Path $supervisorLog -Encoding UTF8 -Value ("[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message)
        }
        catch {
            # Лог не пишется — молча продолжаем: супервизор важнее журнала.
        }
    }

    # pid-файл супервизора: из не-повышенной сессии командная строка процесса
    # сессии 0 не читается, и stop-unit.ps1 не может найти супервизора иначе.
    # По этому файлу stop-unit снимает его по pid (P302).
    $supervisorPidFile = Join-Path (Join-Path $PSScriptRoot "..\..") "logs\setka-web.supervisor.pid"
    try {
        Set-Content -Path $supervisorPidFile -Value "$PID" -Encoding ASCII -Force -ErrorAction Stop
    }
    catch {
        Write-SupervisorLog "не удалось записать pid-файл супервизора: $($_.Exception.Message)"
    }

    Write-SupervisorLog "супервизор запущен, порт $Port (pid $PID)"
    # `$launched` — экземпляр, которого поднял этот супервизор. Пока он жив,
    # второй не поднимаем, даже если порт ещё не открыт: 22.12 супервизор
    # успевал запустить второй python (16:21:13), который умирал на bind,
    # потому что первый открывал порт только в 16:21:25 (P302).
    $launched = $null
    while ($true) {
        # ⚠️ Решение «жив ли экземпляр» — по ПОРТУ, а не по health-пробе (P255).
        # Health-проба на тесной по памяти машине даёт ложный «мёртв»: веб
        # отвечает десятки секунд, проба не успевает и объявляет процесс
        # мёртвым, а супервизор поднимает новый экземпляр. Так за вечер
        # накопилось 11 экземпляров (22 процесса) на машине, где свободно
        # 0,4–1,8 ГБ. Порт же живёт дольше ответа: если сокет на нём есть —
        # процесс жив, второй экземпляр не поднимаем.
        $listening = Test-StandPortListening -Port $Port
        $healthy = Test-StandWebHealth -Port $Port -TimeoutSec 30
        if ($listening) {
            if ($healthy) {
                Write-SupervisorLog "экземпляр жив и отвечает — не плодю второй"
            }
            else {
                Write-SupervisorLog "порт $Port держит живой процесс, но ответ медленный — второй не поднимаю"
            }
        }
        elseif ($launched -and -not $launched.HasExited) {
            Write-SupervisorLog "экземпляр pid $($launched.Id) запущен, порт $Port ещё не занят — второй не поднимаю"
        }
        else {
            Write-SupervisorLog "порт свободен — поднимаю экземпляр"
            try {
                $launched = Start-StandProcess -Name "setka-web" -LogFileName "setka-web.log" -Arguments @(
                    "-m", "uvicorn", "main:app",
                    "--host", $BindAddress,
                    "--port", "$Port",
                    "--workers", "1"
                )
                Write-SupervisorLog "поднят экземпляр, pid $($launched.Id)"
            }
            catch {
                Write-SupervisorLog "не поднялся: $($_.Exception.GetType().Name): $($_.Exception.Message)"
            }
        }
        Start-Sleep -Seconds 30
    }
}

$proc = Start-StandProcess -Name "setka-web" -LogFileName "setka-web.log" -Foreground:$Foreground -Arguments @(
    "-m", "uvicorn", "main:app",
    "--host", $BindAddress,
    "--port", "$Port",
    "--workers", "1"
)

Write-Host "[setka-web] pid=$($proc.Id) http://${BindAddress}:$Port"
