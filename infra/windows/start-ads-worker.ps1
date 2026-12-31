# Воркер очереди `ads` — вынесен из общего воркера `celery` (P306).
#
# Зачем: скан входящих ЛС (`scan_inbound_dm_ads`) занимает общий персистентный
# event-loop до ~300 с; адаптивный диспетчер (`dispatch_adaptive_waves`) в том же
# процессе ждёт владельца петли и теряет слот (P306, 28.12 — слот 11:40).
# Отдельный процесс со своей очередью держит длинную периодику подальше от
# диспетчера.
#
# Пул `threads`, а не `solo` (P253): при `solo` ETA-задачи уходят в поток таймера
# celery и делят общий event-loop с обычными задачами. Prefork на Windows не
# работает вовсе (WinError 5, проверено 26.11).

param(
    [string]$EnvFile = "",
    [string]$Queues = "ads",
    [string]$Hostname = "ads@%h",
    [string]$Pool = "threads",
    [int]$Concurrency = 1,
    [switch]$Foreground
)

. "$PSScriptRoot\common.ps1"

$null = Initialize-StandEnvironment -EnvFile $EnvFile

# Единственный экземпляр: если воркер уже работает — второй не поднимаем.
Wait-StandUnitFree -Name "setka-ads-worker" -Pattern 'celery_app\s+worker.*--queues=ads(\s|$)'

$proc = Start-StandProcess -Name "setka-ads-worker" -LogFileName "celery-ads.log" -Foreground:$Foreground -Arguments @(
    "-m", "celery", "-A", "celery_app", "worker",
    "--loglevel=info",
    "--queues=$Queues",
    "--concurrency=$Concurrency",
    "--pool=$Pool",
    "--hostname=$Hostname"
)

Write-Host "[setka-ads-worker] pid=$($proc.Id) очереди: $Queues пул: $Pool слотов: $Concurrency"
