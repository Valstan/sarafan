# START HERE (AI / новая сессия)

Если что-то в документации расходится с кодом — приоритет у кода и реальных
конфигов машины.

> **Одно окружение.** Боевой контур — **локальная Windows-машина владельца**:
> PostgreSQL, Redis, веб, воркеры и beat живут на ней, в задачах планировщика
> Windows. Старый Ubuntu-VPS **удалён 30.11**, SSH-доступа к нему больше нет.
> Правило «прод только по SSH» ([`REMOTE_ACCESS.md`](REMOTE_ACCESS.md)) остаётся
> в силе для будущего прода. Порядок выкатки —
> [`/reliz`](../.claude/commands/reliz.md), эксплуатация —
> [`OPERATIONS.md`](OPERATIONS.md).

---

## ⚠️ ОБЯЗАТЕЛЬНО: Начало каждой сессии разработки

**Перед любой работой AI должен синхронизироваться:**

```bash
cd D:\valstan\REPO\sarafan
git status
git fetch origin
git pull origin $(git branch --show-current)
git log --oneline -5
```

Это гарантирует актуальность кода и предотвращает конфликты.

> ⚠️ Эта папка — она же рабочая копия **боевого контура**: отсюда запущены
> задачи планировщика. `git pull` поверх незакоммиченной правки переписывает
> файлы под живыми процессами, а рестарт задач после этого поднимает уже
> другой код. Перед выкаткой дерево должно быть чистым (см. `/reliz`, Шаг 5).

## 0) Окружение

| Что | Где | Порт / адрес |
|---|---|---|
| Репозиторий | `D:\valstan\REPO\sarafan` | — |
| Python 3.12 + venv | `venv\Scripts\python.exe` | — |
| PostgreSQL 17.6 (боевая база `sarafan`) | portable-сборка, кластер `downloads\pgdata` | `127.0.0.1:5433` |
| Redis (брокер и кеш) | задача `setka-redis` | `127.0.0.1:6379` |
| Веб (FastAPI/uvicorn) | задача `setka` | `127.0.0.1:8000` |
| Воркеры | задачи `setka-celery-worker` (`celery`), `setka-celery-worker-wave` (`wave,digest`), `setka-celery-worker-ads` (`ads`) | — |
| Beat | задача `setka-celery-beat` | — |
| VK-бот, приём радара | задачи `setka-vk-bot`, `setka-radar-intake` | — |
| env-файл | `config\local-stand.env` (машинный, в git не едет) | — |
| Логи | `logs\` (отдельный файл на юнит) | — |

> Порт PostgreSQL **5433** — не ошибка: на машине уже был чужой PostgreSQL на
> 5432, и свой кластер поднят на свободном порту, чтобы его не трогать.
> **5432 — не наш**, в боевой контур не входит.

Переменные окружения: env-файл приложения, `config\local-stand.env` — секреты
только там, не коммитить. На Windows его читает сам процесс (переменная
`SETKA_ENV_FILES`), потому что `EnvironmentFile=` из systemd здесь нет.

## 1) Источники истины в коде

- `main.py` — FastAPI приложение, подключение роутов, `/metrics`
- `web/api/*` — фактические API endpoints
- `tasks/celery_app.py` — расписания Celery (beat)
- `tasks/*.py` — фоновые задачи
- `database/models.py` — структура БД
- `database/connection.py`, `config/runtime.py` — конфиг и env

## 2) Быстрая проверка живости

```powershell
(Invoke-WebRequest http://127.0.0.1:8000/api/health/ -UseBasicParsing).StatusCode
(Invoke-WebRequest http://127.0.0.1:8000/api/health/full -UseBasicParsing).StatusCode
Get-ScheduledTask -TaskName "setka*" | Select-Object TaskName, State
```

Swagger: `http://127.0.0.1:8000/docs`

Подробный срез состояния (очереди, бэклоги, публикации, пул движка, ошибки в
логах, память машины) — одна команда, только чтение:

```powershell
.\venv\Scripts\python.exe scripts\local_status.py
```

## 3) Перезапуск задач

```powershell
powershell -ExecutionPolicy Bypass -File infra\windows\stop-unit.ps1 -TaskName setka -Start
```

Поднять всё, что не живёт, **без перезагрузки** (живые юниты не трогает):

```powershell
powershell -ExecutionPolicy Bypass -File infra\windows\start-all.ps1
```

> ⚠️ **`Stop-ScheduledTask` + `Start-ScheduledTask` НЕ перезапускают юнит — они
> его размножают** (останавливается только верхушка цепочки, python-потомок
> переживает её сиротой; замер 26.11: 11 веб-экземпляров за вечер — P255).
> Правильный порядок — снять задачу → снять процессы → поднять задачу; это
> делает `stop-unit.ps1`.

Подробности — [`OPERATIONS.md`](OPERATIONS.md) §2.

## 4) Dev/ручной запуск

FastAPI (для отладки; на бою работает задача `setka`):

```powershell
.\venv\Scripts\python.exe main.py
```

Celery — вручную (на бою работают задачи планировщика):

```powershell
.\venv\Scripts\python.exe -m celery -A celery_app worker --loglevel=info --queues=celery --concurrency=1 --pool=threads
```

> **Пул воркера — `threads`, не `solo`.** Prefork на Windows падает с
> `PermissionError [WinError 5]`; при `solo` ETA-задачу (веер волны, веер
> сводки) исполняет поток таймера celery, а обычные задачи — главный поток: оба
> зовут общий event-loop, и он оказывается занят другим потоком (P253).

## 5) "Ребилд" backend и модулей

Если менялись зависимости или окружение:

```powershell
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

Если менялся только код — достаточно перезапуска задач (Шаг 3).

> ⚠️ `pip install -r requirements.txt` на боевой машине меняет окружение
> **живых** процессов. Это выкатка: делать по слову владельца.

## 6) Тестирование

Проект использует pytest для unit-тестирования. **Все новые модули должны быть покрыты тестами.**

```powershell
# Все unit-тесты
.\venv\Scripts\python.exe -m pytest tests\ -q --basetemp=temp\pytest_win

# С покрытием
.\venv\Scripts\python.exe -m pytest tests\ --cov=modules --cov=tasks

# Конкретный модуль
.\venv\Scripts\python.exe -m pytest tests\test_filters\ -v
```

Подробнее: [`docs/TESTING.md`](TESTING.md)

> На Windows pytest падает на финальной уборке временных каталогов
> (`PermissionError: [WinError 5]` в `%TEMP%`) — **не тесты проекта, а pytest
> на этой машине**. Обход: `--basetemp` внутри репозитория.

### Pre-commit хуки

```powershell
# Установка
.\venv\Scripts\python.exe -m pip install pre-commit
pre-commit install

# Запуск вручную
pre-commit run --all-files
```

> `pre-commit run --all-files` идёт по `git ls-files` — **новые (untracked)
> файлы он не видит**. Перед прогоном их надо добавить в индекс (`git add`).

## 7) Рабочий процесс разработки

### При добавлении функциональности:
1. Изучить существующую архитектуру (`modules/`, `tasks/`, `web/api/`)
2. Создать модуль с типизацией и валидацией
3. **Написать тесты (обязательно!)**
4. Проверить self-review чек-лист (см. [`AI_DEV_GUIDE.md`](AI_DEV_GUIDE.md))
5. Обновить документацию если нужно
6. **Описательный commit message** (Conventional Commits — `feat(scope): ...` + тело с контекстом, тестами, применением на проде) — заменяет старую запись в DEV_HISTORY (см. [ADR-0001](adr/0001-archive-dev-history.md)).
7. Запустить тесты: `pytest tests/ -q`
8. Запустить pre-commit: `pre-commit run --all-files`
9. **Выкатка** — по процедуре [`/reliz`](../.claude/commands/reliz.md)

### При рефакторинге:
1. Убедиться что тесты проходят
2. Сохранить обратную совместимость
3. Актуализировать тесты под изменения
4. **Описательный commit message** — что было сломано, как починили, какие тесты прошли (Conventional Commits + body).

## 8) Быстрые ориентиры

- UI: `/`, `/regions`, `/posts`, `/communities`, `/notifications`, `/tokens`, `/publisher`, `/monitoring`, `/schedule`
- Метрики: `/metrics`
- Карта доменов и транспорта витрины: [`docs/ops/HOSTS.md`](ops/HOSTS.md)
- Миграции вручную (раннер `migrate.py` здесь нерабочий): [`OPERATIONS.md`](OPERATIONS.md) §5

## 9) Чек-лист завершения задачи

Перед коммитом AI должен проверить:

- [ ] Код соответствует требованиям типизации
- [ ] Написаны/обновлены тесты для новых/изменённых модулей
- [ ] `pytest tests/ -q` проходит (и **число собранных тестов** правдоподобно)
- [ ] `pre-commit run --all-files` проходит
- [ ] Секреты не захардкожены
- [ ] **Описательный commit message** (Conventional Commits + body с тестами и применением; см. [ADR-0001](adr/0001-archive-dev-history.md))
- [ ] Синхронизация с git: `git pull` → `git add` → `git commit` → `git push`
- [ ] Канон не описывает несуществующий контур: `python scripts/stand_canon_gate.py` — зелёный

---

## 10) Агентный слой

```powershell
.\venv\Scripts\python.exe -m gateway_mcp.bench --concurrency 1,4,8 --tasks 16 --latency 0.05
```

Каталог инструментов и профили агентов — в
[`AGENT_RUNTIME.md`](AGENT_RUNTIME.md).

### Локальный движок (MiniMax Code)

Движку MiniMax Code нужен пул аккаунтов (профиль CLI + токен-стор + состояние
сессии). На машине владельца он заводится один раз:

```powershell
.\venv\Scripts\python.exe infra\windows\setup_minimax_area.py
.\venv\Scripts\python.exe infra\windows\setup_minimax_area.py --check
```

Без этого движок отвечает `no_accounts` — то есть локальная машина не может
ни классифицировать посты, ни выполнять задания агентов. Подробности и
разбор про refresh-токен — в [`AGENT_RUNTIME.md`](AGENT_RUNTIME.md) §6.

Сверка локальных вердиктов с боевыми:

```powershell
$env:MINIMAX_ACCOUNTS_DIR = "$env:USERPROFILE\minimax-accounts"
$env:CLASSIFIER_ENGINE = "minimax"
$env:CLASSIFIER_PAID_FALLBACK = "0"
.\venv\Scripts\python.exe infra\windows\classifier_parity.py --limit 40 --env-file config\local-stand.env
```

Результат и разбор — в [`MIGRATION_TO_WINDOWS.md`](MIGRATION_TO_WINDOWS.md) §6.4.

---

*Последнее обновление: 2026-12-01*
