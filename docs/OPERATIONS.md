# Ops / эксплуатация САРАФАН

> **Боевой контур — локальная Windows-машина владельца.** Не VPS: боевой бокс
> удалён 30.11, его технический домен больше не резолвится. Всё ниже описано
> для машины владельца. Правило «прод только по SSH» ([`REMOTE_ACCESS.md`](REMOTE_ACCESS.md))
> остаётся в силе для **будущего** прода.

## 1) Что где работает

| Что | Где | Порт / адрес |
|---|---|---|
| Веб (FastAPI/uvicorn) | задача планировщика `setka` | `127.0.0.1:8000` |
| Воркер очереди `celery` | задача `setka-celery-worker` | — |
| Воркер очередей `wave,digest` | задача `setka-celery-worker-wave` | — |
| Воркер очереди `ads` (скан входящих ЛС рекламного кабинета) | задача `setka-celery-worker-ads` | — |
| Beat (расписание) | задача `setka-celery-beat` | — |
| VK-бот (Bots Long Poll) | задача `setka-vk-bot` | — |
| Приём радара | задача `setka-radar-intake` | — |
| Redis (брокер и кеш) | задача `setka-redis` | `127.0.0.1:6379` |
| PostgreSQL 17.6 | portable-сборка, кластер `downloads\pgdata` | `127.0.0.1:5433` |
| Обратный SSH-туннель (витрина) | задача `setka-public-tunnel` | `127.0.0.1:18000` → портал |

Публичная часть (витрина и визитка) обслуживается **боксом портала**; витрина
приходит к нам обратным SSH-туннелем с машины владельца. Карта доменов —
[`docs/ops/HOSTS.md`](ops/HOSTS.md).

**База боевого контура — `sarafan` на 5433**, пользователь `setka`. На этой
машине есть и *чужой* PostgreSQL на 5432 (служба `postgresql-x64-17`) — он не
наш и в боевой контур не входит; **трогать 5432 нельзя**.

## 2) Задачи планировщика (вместо юнитов systemd)

Юнитов systemd здесь нет. Есть **задачи планировщика Windows**; реестр —
[`infra/windows/register-scheduled-tasks.ps1`](../infra/windows/register-scheduled-tasks.ps1),
описание и подводные камни — [`infra/windows/README.md`](../infra/windows/README.md).

Посмотреть состояние:

```powershell
Get-ScheduledTask -TaskName "setka*" | Select-Object TaskName, State
```

**Ожидаемый вывод:** `setka` — Running, `setka-celery-worker` — Running,
`setka-celery-worker-wave` — Running, `setka-celery-worker-ads` — Running,
`setka-celery-beat` — Running,
`setka-vk-bot` — Running, `setka-radar-intake` — Running, `setka-redis` — Ready,
`setka-public-tunnel` — Running (туннель держит наша задача; с 02.12.2026 —
снова наша, см. `docs/ops/HOSTS.md`).

> **Задачи без входа в систему.** Веб (`setka`), Redis (`setka-redis`) и туннель
> (`setka-public-tunnel`) поднимаются при старте ОС по триггеру «при загрузке»
> с входом S4U — то есть сайт живой после перезагрузки компьютера, даже если
> владелец не входил в систему. Воркеры, beat и демоны остались на «при входе
> в систему»: им нужна интерактивная сессия для CLI-движка MiniMax.
>
> **PostgreSQL — тоже «при входе» (Interactive).** S4U-вход администратора даёт
> elevated-токен, а PostgreSQL под администратором не стартует (`logs\pg-stand.log`).
> Публикация всё равно начинается только после входа владельца, поэтому
> отдельный no-login для БД смысла не добавляет; для него нужен отдельный
> non-admin пользователь.

> **Адаптивное расписание (пилот).** Метрики наших публикаций собираются в
> `published_post_metrics` (таска `refresh_published_post_metrics`, раз в сутки в 00:20),
> план лучших часов — в `adaptive_schedule_plans` (`compute_adaptive_schedule`, 03:35).
> Включается env: `PUBLISHED_METRICS_ENABLED=1`, `ADAPTIVE_SCHEDULE_ENABLED=1`,
> `ADAPTIVE_SCHEDULE_REGIONS=mi`, `ADAPTIVE_SCHEDULE_THEMES=novost`. Статическая
> волна исключает пилотные регионы; диспетчер `dispatch_adaptive_waves` идёт каждые
> 5 минут. Смотреть — `/publications` (блок «Адаптивное расписание») и `/pipeline`;
> детали — [P304](pending/P304-adaptivnoe-raspisanie-pilot.md).

Поднять все недостающие юниты **без перезагрузки** (живые не трогает, идёт по
зависимостям, обходит паузу сторожа):

```powershell
powershell -ExecutionPolicy Bypass -File infra\windows\start-all.ps1
```

### Перезапуск задачи

```powershell
powershell -ExecutionPolicy Bypass -File infra\windows\stop-unit.ps1 -TaskName setka -Start
```

**Ожидаемый вывод:** `[setka] задача остановлена` → `[setka] снято процессов: N`
→ `[setka] задача запущена, жду процессы…` → `[setka] живой pid=… start=…`.

> ⚠️ **`Stop-ScheduledTask` + `Start-ScheduledTask` НЕ перезапускают юнит — они
> его размножают.** Задача поднимает цепочку wscript → cmd → powershell →
> python; остановка снимает только верхушку, а python-потомок переживает её и
> остаётся сиротой — следующий старт поднимает **второй** экземпляр рядом.
> Живой замер 26.11: на веб накопилось 11 экземпляров (P255).
>
> Правильный порядок — **снять задачу → снять процессы → поднять задачу** —
> и это делает `stop-unit.ps1` (процессы снимаются по сигнатуре командной
> строки, а не по PID).

Сухой прогон (показать, что будет снято, ничего не трогая):

```powershell
powershell -ExecutionPolicy Bypass -File infra\windows\stop-unit.ps1 -TaskName setka -WhatIfOnly
```

⚠️ Шаг «снять процессы» гасит **боевые** процессы: публикация стоит на паузе,
пока задача не поднята снова.

⚠️ **Жёсткая остановка оставляет задачи в `unacked`** — убитый воркер не
подтверждает задачу, сообщение пропадает из очереди и остаётся в хеше
`unacked`; компоновщик вернёт его по таймауту видимости (P256). Возврат —
[`scripts/restore_unacked.py`](../scripts/restore_unacked.py) (по умолчанию
сухой прогон, запись — `--apply`).

### Прочее, что стоит знать про контур

- **Redis запускается только через `RedisService.exe run --foreground`.** Прямой
  `redis-server.exe` форкается: задача теряет управление и перезапускается раз
  в минуту, а новый redis падает с «Address already in use».
- **Пул Celery — `threads`, не `solo`.** Prefork на Windows падает с
  `PermissionError [WinError 5]`; при `solo` ETA-задачу (веер волны, веер
  сводки) исполняет поток таймера celery, а обычные задачи — главный поток, оба
  зовут общий event-loop, и он оказывается занят другим потоком (P253).
- **env-файл читает сам процесс** через `SETKA_ENV_FILES` (на Windows нет
  `EnvironmentFile=`). Файл — `config\local-stand.env`, в git не едет.
- **Публикация идёт по `127.0.0.1:8000`**, наружу — через бокс портала и
  туннель. Слушать что-то кроме `127.0.0.1` нельзя: машина в домашней сети.

## 3) Логи

Все логи — в `logs/` рядом с репозиторием, отдельный файл на юнит.

| Юнит | stdout | stderr |
|---|---|---|
| веб | `logs\setka-web.log` | `logs\setka-web.err.log` |
| супервизор веба | `logs\setka-web-supervisor.log` | — |
| воркер `celery` | `logs\celery-worker.log` | `logs\setka-worker.err.log` |
| воркер `wave,digest` | `logs\celery-wave.log` | `logs\setka-wave-worker.err.log` |
| воркер `ads` | `logs\celery-ads.log` | `logs\setka-ads-worker.err.log` |
| beat | `logs\celery-beat.log` | `logs\setka-beat.err.log` |
| VK-бот | `logs\vk-bot.log` | `logs\setka-vk-bot.err.log` |
| приём радара | `logs\radar-intake.log` | `logs\setka-radar-intake.err.log` |
| Redis | `logs\setka-redis.log` | `logs\setka-redis.err.log` |
| бэкап БД | `logs\backup.log` | — |

> **Смотреть stderr, а не stdout.** Celery пишет журнал в stderr: свежие
> сообщения воркера лежат в `logs\setka-*.err.log`, а stdout-файл давно не
> менялся. Проба состояния ([`scripts/local_status.py`](../scripts/local_status.py))
> читает stdout-файлы — поэтому её «0 ошибок» означает «в старых файлах ошибок
> нет», а не «в воркере всё чисто» (P254).

Свежие ошибки воркеров:

```powershell
Get-Content logs\setka-worker.err.log -Tail 50 | Select-String -Pattern 'ERROR|CRITICAL|Traceback'
```

**Ожидаемый вывод:** пусто.

## 4) Конфигурация и env

Принцип: секреты не в репозитории. Читаются из env (см. `config/runtime.py`,
`database/connection.py`). Правило целиком в
[`AGENTS.md` §«Что не публикуется»](../AGENTS.md#что-не-публикуется-секреты-и-инфра-детали) (копии здесь нет — ADR-0011).

env-файл боевого контура — `config\local-stand.env` (машинный, под gitignore;
значения в репозиторий не попадают).

Обязательные переменные:

- `DATABASE_URL` (async SQLAlchemy) — `127.0.0.1:5433`, база `sarafan`
- `REDIS_URL` — `127.0.0.1:6379`

Часто используемые:

- `VK_TOKEN_<NAME>`
- `TELEGRAM_TOKEN_<NAME>`
- `TELEGRAM_ALERT_CHAT_ID`
- `CLASSIFIER_ENGINE` — движок классификатора (`minimax` — локальный CLI)
- `CLASSIFIER_PAID_FALLBACK` — платная страховка (DeepSeek) при отказах движка
- `MINIMAX_ACCOUNTS_DIR` — каталог пула аккаунтов движка
- `MINIMAX_CLI_CAPACITY_ENABLED`, `MINIMAX_MIN_AVAILABLE_MB` — ограничения движка
- `SERVER_HOST`, `SERVER_PORT`
- `LOG_LEVEL` (по умолчанию `INFO`)
- `POST_REWRITE_ENABLED` (пересказ и заголовок; `0` — выключить, откат ADR-0010/0011)
- `DAILY_DIGEST_ENABLED` (вечерняя сводка «Короткой строкой» в 21:40; `0` — выключить)
- `NEIGHBOR_FOOTER_MAX_PER_DAY` (футер «Ленты соседей»: сколько раз в сутки, дефолт 3)
- `NEIGHBOR_FOOTER_MIN_GAP_HOURS` (пауза между показами футера, дефолт 4)

## 4.5) Правило sudo: разработчику — полный, движку — никакого

> ⚠️ **Правило пережило контур.** 06.11 движок OpenCode с бокса снят, и его
> песочница **обязана вернуться вместе с контуром**: если движок вернётся, он
> снова должен работать под отдельным пользователем без sudo. Правило в силе,
> даже пока контура нет.

Граница изоляции проходит **по пользователю**, а не по перечню команд:

| Пользователь | Что под ним работает | sudo |
|---|---|---|
| `valstan` | воркер Celery, релизная процедура, агент-разработчик | `NOPASSWD: ALL` |
| `opencode` | нейро-движок `opencode-web` (контур выведен 06.11, ADR-0014; правило остаётся на случай возврата) | нет вообще; юнит держит `NoNewPrivileges=yes` |

Канон правила — [`infra/sudoers/valstan-dev`](../infra/sudoers/valstan-dev),
инструкция и границы — [`infra/sudoers/README.md`](../infra/sudoers/README.md).

**Почему не белый список.** До 21.10 здесь лежал перечень разрешённых команд для
`valstan`. Он ограничивал разработчика, а не прод-нейросеть: движок работал под
отдельным пользователем `opencode`, у которого sudo нет ни в одной строке, а
юнит и так запечатан `NoNewPrivileges=yes`. Песочница движка существует без
белого списка; цена же платилась настоящая — каждая новая привилегированная
команда в релизе требовала правки sudoers в том же PR, иначе на боксе
`sudo: a password is required`, и это выглядело как поломка прода.

Сторож — [`tests/test_infra/test_sudo_policy.py`](../tests/test_infra/test_sudo_policy.py):
он падает, если для `valstan` снова заведут перечень команд, если права получит
`opencode`, если из юнита движка пропадёт `NoNewPrivileges=yes` или сменится
`User`, и если это описание исчезнет из документа.

⚠️ **Полный sudo — не разрешение.** Гейт на destructive-операциях с боевыми
данными (`ALTER`, `DROP`, `DELETE`, `UPDATE`, остановка боевых задач, ротация
токенов) остаётся человеческим: `NOPASSWD` снимает вопрос «дадут ли пароль»,
а не вопрос «стоит ли это делать» (см.
[`AGENTS.md`](../AGENTS.md) §«Автономия под гейтами»).

## 5) Миграции БД

Раннер [`scripts/migrate.py`](../scripts/migrate.py) **на этой машине
нерабочий**: он зовёт `sudo -u postgres psql -d setka` (Linux-стиль), а база
здесь называется `sarafan` и лежит на 5433. Книжку `applied_migrations` ведём
**вручную**, через `psql -f`.

```powershell
$env:PGPASSWORD = "<пароль из config\local-stand.env>"; $env:PGCLIENTENCODING = "UTF8"
& "C:\Program Files\PostgreSQL\17\bin\psql.exe" -h 127.0.0.1 -p 5433 -U setka `
  -d sarafan -v ON_ERROR_STOP=1 -f database\migrations\NNN_имя.sql
```

Запись в журнал применённых миграций:

```sql
INSERT INTO applied_migrations (filename, sha256) VALUES
  ('NNN_имя.sql', '<sha256 файла>')
ON CONFLICT (filename) DO UPDATE
  SET sha256 = EXCLUDED.sha256, applied_at = CURRENT_TIMESTAMP;
```

sha256 файла: `Get-FileHash database\migrations\NNN_имя.sql -Algorithm SHA256`.

Готовый пример с sha256 и командами отката — §4
[`docs/regions/mari-el-batch1-inventory.md`](regions/mari-el-batch1-inventory.md).

⚠️ Миграции с данными — только по слову владельца (гейт #025).

## 6) Мониторинг

- Метрики: `GET http://127.0.0.1:8000/metrics` (Prometheus-формат, без изменений).
- Внешнего сбора на этой машине нет: Prometheus на боксе не переносился. Если
  нужна история — Prometheus поднимается отдельно (контейнер).
- **`PROMETHEUS_MULTIPROC_DIR`** — `logs\prom_multiproc` (см. `config\local-stand.env`).
  Каталог чистится кодом при старте веба (`prune_stale_multiproc_files` в
  `monitoring/metrics.py`): сироты мёртвых процессов иначе агрегируются в
  экспозицию навсегда.
- Проба состояния одной командой (только чтение): очередь, бэклоги, публикации,
  пул движка, ошибки в логах, память машины:

```powershell
.\venv\Scripts\python.exe scripts\local_status.py
```

- Журнал расхода движка и состояние его входа:

```powershell
.\venv\Scripts\python.exe scripts\minimax_renew_check.py
```

## 7) Бэкап боевой базы

Ежедневно в 03:00 — задача планировщика `sarafan-db-backup`
([`infra/windows/backup_db.ps1`](../infra/windows/backup_db.ps1)).

- Дампы — в `%LOCALAPPDATA%\sarafan-backups` (вне репозитория: это данные, а
  не код), формат custom, хранятся последние 7.
- **Пустой дамп бэкапом не считается**: скрипт проверяет размер и на малый
  файл не трогает прошлый дамп. Именно на этом боевой бокс полгода оставлял
  пустые файлы (P242).

Проверить свежесть:

```powershell
Get-ChildItem "$env:LOCALAPPDATA\sarafan-backups" | Sort-Object LastWriteTime -Descending | Select-Object -First 3 Name, Length, LastWriteTime
```

## 8) Troubleshooting (коротко)

Состояние одной пробой:

```powershell
.\venv\Scripts\python.exe scripts\local_status.py
```

Веб не отвечает:

```powershell
Get-ScheduledTask -TaskName setka | Select-Object TaskName, State
Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -eq 8000 }
Get-Content logs\setka-web.err.log -Tail 100
Get-Content logs\setka-web-supervisor.log -Tail 50
```

> Порт может держать **живой** процесс, который не отвечает: супервизор тогда
> не поднимает второй экземпляр (P255). Сокет живёт дольше ответа — сначала
> смотри порт, потом health.

Воркер молчит:

```powershell
Get-Content logs\setka-worker.err.log -Tail 100
.\venv\Scripts\python.exe scripts\local_status.py
```

В очередях зависло (сообщения в `unacked`):

```powershell
.\venv\Scripts\python.exe scripts\restore_unacked.py            # сухой прогон
.\venv\Scripts\python.exe scripts\restore_unacked.py --apply     # запись
```

`pytest` падает локально:

```powershell
.\venv\Scripts\python.exe -m pytest tests\ -q --basetemp=temp\pytest_win
```

> На Windows pytest падает на финальной уборке временных каталогов
> (`PermissionError: [WinError 5]` в `%TEMP%`) — **не тесты проекта, а pytest на
> этой машине**. Обход: `--basetemp` внутри репозитория.

## 9) Защита `main` и hot-fix

С 2026-05-23 на `main` GitHub-репозитория включена branch protection
([ADR-0002](../../brain_matrica/adr/0002-pr-only-flow-no-direct-push.md) §D):

- PR required (0 approvals; self-merge OK)
- CI `test (3.12)` required + strict (ветка должна быть свежей)
- force-push в `main` запрещён
- удаление `main` запрещено
- enforce_admins = true (даже owner не может обходить случайно)

**Обычный flow никогда не упирается в защиту** — feature-ветка → PR → CI зелёный → squash-merge.

### Если боевой контур упал и нужен срочный hot-fix без CI

ADR-0002 §8 даёт лазейку для аварий: разово снять protection, запушить fix,
**сразу** вернуть protection и завести follow-up PR постфактум для audit trail.

```bash
# 1. Снять protection (требует gh + admin token)
gh api -X DELETE repos/Valstan/sarafan/branches/main/protection

# 2. Зафиксировать и запушить напрямую в main
git checkout main
# ... правка ...
git commit -m "hotfix: ..."
git push origin main

# 3. Сразу вернуть protection (тот же JSON, что был при включении)
gh api -X PUT repos/Valstan/sarafan/branches/main/protection --input scripts/branch-protection.json

# 4. Завести follow-up PR с описанием инцидента
gh issue create --title "post-mortem: <инцидент>" --body "..."
```

Шаг 3 — **не забыть**. Если protection не вернётся, защита будет потеряна молча.

JSON конфиг лежит в `scripts/branch-protection.json` (см. репо). Проверить текущее
состояние: `gh api repos/Valstan/sarafan/branches/main/protection`.

> ⚠️ **Этот файл — источник ВОССТАНОВЛЕНИЯ, а не пожелание.** Шаг 3 подаёт его
> в `PUT`, поэтому любое расхождение с сервером не «останется на бумаге», а
> молча **применится** при ближайшем hot-fix. Расхождение уже случалось: до
> 2026-08-20 в файле стояло `"strict": true`, тогда как на сервере
> `strict: false` — и это **сознательное** решение brain (при одном мержащем
> `strict` даёт лишний цикл пересборки без выигрыша). Восстановление после
> hot-fix включило бы strict, которого никто не просил. **Правило: правя защиту
> на сервере, правь и файл; расходятся — сверяй с сервером, он ground truth.**
>
> Текущее состояние (сверено 2026-08-20): обязательная проверка ровно
> `test (3.12)`, `enforce_admins: true`, `strict: false`, `allow_auto_merge: false`.

**Обойти обязательную проверку через `gh pr merge --admin` нельзя** — при `enforce_admins: true`
сервер отклоняет его и у владельца. Единственный путь мимо неё — hot-fix runbook выше, то есть
временно снять саму защиту, и это осознанная процедура с follow-up PR, а не «флажок в команде».

### Если CI красный из-за стороннего фейла (не своего кода)

Например, упал GitHub Actions runner, флакающий тест, временный 502 при `pip install`. Варианты:

1. **Перегнать CI** — в PR кнопка «Re-run failed jobs». Самый частый случай.
2. **Дождаться** и попробовать ещё раз через 5-10 минут.
3. **В крайнем случае** — то же что hot-fix runbook, но обязательно follow-up PR с описанием «почему обошли CI».

Если флакающий тест повторяется — это уже техдолг, в `PENDING_FOLLOWUPS.md`.
