# Поднять все недостающие юниты стенда без перезагрузки Windows.
#
# Зачем: владелец должен уметь «поднять всё» одной командой, не перезагружая
# машину. Логика запуска и проверки живости уже живёт в стороже
# (`watchdog.ps1`): он идёт по юнитам в порядке зависимостей, пропускает уже
# живые, ждёт порт/процесс и не плодит дубли. Здесь только обёртка, которая
# вызывает сторожа с `-Force` (без 10-минутной паузы после прошлой попытки).
#
# Ничего не останавливает: уже работающие юниты не трогаются.
#
# Применение:
#   powershell -ExecutionPolicy Bypass -File infra\windows\start-all.ps1
#
# Для S4U-юнитов (веб, Redis, туннель) запуск может требовать повышенного
# PowerShell: из обычной сессии `Start-ScheduledTask` по ним может вернуть
# Access denied. Интерактивные юниты (PostgreSQL, воркеры, beat, VK-бот,
# радар) поднимаются и из обычной сессии.

param(
    [int]$WaitSeconds = 90
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

& (Join-Path $PSScriptRoot "watchdog.ps1") -Force -WaitSeconds $WaitSeconds
