---
description: Health-check одной кнопкой — pytest локально + юниты стенда (задачи планировщика) + health веба + сводный замер.
argument-hint: [--quick — без pytest, --no-prod — только локально]
allowed-tools: Bash, Glob, Grep, AskUserQuestion
---

# /check — быстрая диагностика SETKA

Запускает параллельные проверки и собирает короткий отчёт-таблицу.

## Шаг 1. Локальные проверки (параллельно)

```bash
echo '=== git ==='
git status --short --branch
git fetch --all --prune 2>&1 | tail -1
git log --oneline -3

echo '=== local venv ==='
ls venv/Scripts/python.exe 2>/dev/null && echo 'venv: ok (windows)' || ls venv/bin/python 2>/dev/null && echo 'venv: ok (linux)' || echo 'venv: MISSING'
```

Если `$ARGUMENTS != *--quick*` И venv есть — прогнать тесты:

```bash
# Windows
.\venv\Scripts\python.exe -m pytest tests/ -q 2>&1 | tail -10
# или Linux
./venv/bin/python -m pytest tests/ -q 2>&1 | tail -10
```

## Шаг 2. Проба боевого контура (если не `--no-prod`)

⚠️ Боевой контур — **локальная Windows-машина владельца**: юниты это задачи
планировщика Windows, а не юниты systemd; боевого VPS больше нет (бокс удалён
30.11). Проба read-only и локальная — **подтверждения не требует** (никакого
`AskUserQuestion`: спрашивать разрешение на чтение своего же контура — шум).

```powershell
# Юниты стенда: задачи планировщика (Running = живы)
Get-ScheduledTask -TaskName 'setka*' | Select-Object TaskName, State

# Health веба
(Invoke-WebRequest http://127.0.0.1:8000/api/health/full -UseBasicParsing -TimeoutSec 30).StatusCode

# Очереди, движок, ошибки юнитов — сводный замер
$env:SETKA_ENV_FILES = "D:\valstan\REPO\sarafan\config\local-stand.env"
.\venv\Scripts\python.exe scripts\local_status.py

# Живой код в рабочем дереве
git log --oneline -3
git status --short

# ВК-бот: heartbeat демона (unix-ts, Redis db 1) и текущее время — разница = возраст, порог 15 мин
.\venv\Scripts\python.exe -c "import os,redis,time; r=redis.Redis.from_url(os.environ['REDIS_URL']); hb=r.execute_command('GET','setka:vkbot:heartbeat'); print('heartbeat age s:', int(time.time())-int(hb) if hb else 'нет ключа')"

# ВК-бот: ошибки в логе демона («нет файла» ≠ «нет ошибок»)
if (Test-Path logs\vk-bot.log) { Get-Content logs\vk-bot.log -Tail 200 | Select-String -Pattern 'error|critical|exception|traceback' | Select-Object -Last 5 } else { Write-Output 'vk-bot.log: MISSING' }

# Гейт env ↔ БД по значениям VK-токенов (P288): значения одноимённых токенов
# env и БД разошлись? exit 0 — расхождений нет, 1 — расхождение, 2 — не смог проверить
.\venv\Scripts\python.exe scripts\check_vk_tokens_sync.py
Write-Output "check_vk_tokens_sync exit=$LASTEXITCODE"

# Ошибки в воркере (логи юнита в logs\, журналы systemd тут нет)
Get-Content logs\setka-wave-worker.err.log -Tail 100 | Select-String -Pattern 'error|critical|exception|traceback' | Select-Object -Last 5
```

> ⚠️ Логи юнитов **обнуляются на каждом старте** (P257): «0 ошибок» в свежем логе
> значит «лог ещё не наполнился», а не «ошибок не было».

## Шаг 3. Формат отчёта (таблица)

| Что | Статус |
|---|---|
| локально / git | clean / N ahead / M behind |
| локально / venv | ✅ есть / ❌ нет |
| локально / pytest | ✅ N passed / ❌ N failed |
| стенд / задача setka | ✅ Running / ❌ не Running |
| стенд / задача setka-celery-worker | ✅ Running / ❌ ... |
| стенд / задача setka-celery-worker-wave | ✅ Running / ❌ ... |
| стенд / задача setka-celery-beat | ✅ Running / ❌ ... |
| стенд / задача setka-vk-bot | ✅ Running / ❌ ... |
| vk-bot / heartbeat | N с назад (порог 15 мин) / ключа нет |
| env ↔ БД / VK-токены | ✅ расхождений нет (exit 0) / ❌ расхождение (exit 1) / ⚠️ не смог проверить (exit 2) |
| стенд / /api/health/full | ✅ 200 / ❌ ... |
| стенд / git HEAD | `<hash> <subject>` |
| очереди | celery=N, wave=N, digest=N |
| worker / ошибок в логе | 0 / N (показать последние) |
| vk-bot / ошибок в логе | 0 / N (показать последние) / лога нет |

В конце — короткое summary: «всё ок» или «проблема в X, посмотри».

Если pytest упал — показать **последние ~10 строк** вывода (имя теста, traceback-haed). Не диагностировать без запроса.
