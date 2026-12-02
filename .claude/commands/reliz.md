---
description: Релиз САРАФАН на боевой контур (локальная Windows-машина) — PENDING → commit + PR → merge → код → миграции → перезапуск задач планировщика → health → замер.
argument-hint: [короткое описание релиза, опционально]
allowed-tools: Read, Edit, Write, Bash, Glob, Grep, AskUserQuestion, mcp__ccd_session__mark_chapter
---

# /reliz — релиз правок на боевой контур САРАФАН

Ведёт через все шаги один за другим. На каждом значимом шаге останавливается и
проверяет с пользователем.

> **Боевой контур — локальная Windows-машина владельца.** Не VPS: боевой бокс
> удалён 30.11, его технический домен больше не резолвится. «Прод» здесь —
> машина владельца, а выкатка идёт **в локальную рабочую копию репозитория**
> и перезапуском задач планировщика Windows. Правило «прод только по SSH»
> ([`docs/REMOTE_ACCESS.md`](../../docs/REMOTE_ACCESS.md)) остаётся в силе для
> **будущего** прода — здесь оно не применяется.

**Порядок шагов (контракт, его держит гейт
[`scripts/stand_canon_gate.py`](../../scripts/stand_canon_gate.py)):**

> код → миграции → перезапуск → health → замер

Каждый шаг — командой и с ожидаемым выводом. Шаг, ожидаемый вывод которого не
совпал, — это стоп: дальше не идём.

---

## Шаг 0. Pre-flight check

```bash
git status --short --branch                 # что меняется
git diff --stat HEAD                        # объём
git log --oneline main..HEAD 2>/dev/null    # что в текущей ветке, если не main
git log --oneline -5                        # последние коммиты
```

Если рабочее дерево чистое и нет несмердженых коммитов в feature-ветке — сказать
«коммитить нечего», выйти.

**Отдельно — рабочая копия на боевой машине.** Выкатка идёт в ту же папку, из
которой запущены задачи планировщика. Если в этой папке идёт чужая работа —
попросить владельца, где выкатывать; тянуть `main` поверх чужой ветки нельзя.

## Шаг 1. Качественные ворота

Гейты безусловны (канон `AGENTS.md` §Автономия под гейтами) — без вопроса и без
варианта «пропустить»:

```bash
.\venv\Scripts\python.exe -m pytest tests/ -q --basetemp=temp\pytest_win
pre-commit run --all-files
```

> На Windows pytest падает на финальной уборке временных каталогов
> (`PermissionError: [WinError 5]` в `%TEMP%`) — **не тесты проекта, а pytest на
> этой машине**. Обход: `--basetemp` внутри репозитория.

Если что-то падает — стоп, показать вывод, спросить как поступить. **Не
использовать** `--no-verify` / `pytest -k` для обхода без явного запроса
пользователя.

**Счёт собранных тестов — тоже проверка.** «12 passed» вместо ~5300 — это не
зелёный прогон, а не тот путь или сломанный сбор.

## Шаг 2. Подготовить описательный commit message + PENDING_FOLLOWUPS

С 2026-05-24 хронология ведётся через git ([ADR-0001](../../docs/adr/0001-archive-dev-history.md), `docs/DEV_HISTORY.md` упразднена). Описательное тело коммита + PR-description заменяют старую запись. **Это критично — не пропускать.**

1. **Commit message** должен включать:

```
<type>(scope): <subject под 70 символов>

Что меняли (файлы, поведение).
Почему (контекст, мотивация).
Какие тесты прошли (N/N зелёных).
Как применять на проде (миграция? restart? pip install -e .? ничего?).
Какие хвосты остаются — ссылка на PENDING_FOLLOWUPS.

Co-Authored-By: <агент и его фактическая версия> <noreply@anthropic.com>
```

2. **`docs/PENDING_FOLLOWUPS.md`**: `Read`, и если что-то из закрываемой задачи висело в ⏳/🟡/🟢 — `Edit` убрать (или пометить `~~strikethrough~~` с пометкой «закрыто в PR #N»). Если в процессе вылезли новые техдолги — `Edit` добавить.

Делать это **до** коммита, чтобы попало в тот же коммит.

## Шаг 3. Commit + ветка

**PR-only flow** — direct push в `main` запрещён ([ADR-0002](../../../brain_matrica/adr/0002-pr-only-flow-no-direct-push.md), [POSTULUTES §VI](../../../brain_matrica/docs/POSTULUTES.md)). Исключение — hot-fix аварии (см. ниже §Hot-fix).

Если сейчас на `main` — создать feature-ветку **до** коммита:

```bash
# Slug — kebab-case, описательный. Префикс — по сути правки.
git checkout -b <type>/<slug>   # feat/, fix/, chore/, docs/, refactor/
```

Сообщение коммита составить самому по `git diff --stat` и содержанию правки (описательное, без вопроса пользователю). Conventional-commits prefix:

- `feat(scope):` — новая фича
- `fix(scope):` — баг-фикс
- `refactor(scope):` — рефакторинг без смены поведения
- `docs:` — только документация
- `chore:` — обслуживание (deps, configs)
- `test:` — только тесты

```bash
# Конкретные пути, НЕ git add -A
git add docs/PENDING_FOLLOWUPS.md <other-paths>

git commit -F <scratchpad>/commitmsg.txt
```

Сообщение **написать файлом** (`Write` в scratchpad), а команде отдать путь — heredoc
и `-m` с переносами запрещены каноном (`AGENTS.md` §«Локальная разработка», заказ
владельца 2026-08-25). Содержимое `commitmsg.txt`:

```text
feat(scope): краткое описание

Опционально — тело с подробностями (что и почему).

Co-Authored-By: <агент и его фактическая версия> <noreply@anthropic.com>
```

После коммита проверить `git log -1 --format='%s'` — subject не должен быть `@` или
первой строкой тела (G190 мозга).

Покажи пользователю `git log -1 --stat` для подтверждения.

## Шаг 4. Push + PR

```bash
git push -u origin <type>/<slug>

gh pr create --title "<short subject, под 70 символов>" --body-file <scratchpad>/prbody.md
```

Содержимое `prbody.md` (тоже файлом, не heredoc'ом):

```markdown
## Summary
- bullet 1
- bullet 2

## Test plan
- [ ] pytest tests/ -q — N/N зелёных
- [ ] pre-commit run --all-files
- [ ] /check skill после merge

Промт КАРМАНА #430 (релизная процедура и канон под живой контур).

🤖 Generated with [Claude Code](https://claude.com/claude-code)
```

Покажи пользователю URL созданного PR и `gh pr diff` для финального review. **Без явного OK пользователя на diff — не мержить.**

После OK — сначала дождаться **обязательной** проверки, потом мержить:

```bash
# Защита main требует ровно `test (3.12)` (директива brain 2026-08-17, сверено с
# сервером 2026-08-20). Merge отклоняет СЕРВЕР, а не интерфейс, и правило
# действует на владельца тоже (enforce_admins: true).
gh pr checks --required --watch --interval 15 \
  && gh pr merge --squash --delete-branch \
  && git checkout main && git pull --ff-only
```

Проверка красная — **релиз останавливается здесь**. Не `--admin` (при `enforce_admins: true`
отклоняется и у владельца), не `--auto` (в репозитории `allow_auto_merge: false`), не перезапуск CI
руками. Красный гейт значит «чинить причину», и до её устранения на прод не выкатываем ничего:
непрошедший CI — это ровно тот случай, ради которого гейт и ставили.

Merge-стратегия по умолчанию `--squash` (для коротких PR в 1-3 коммита). Длинные линейки коммитов, где история ценна — `--merge` вместо `--squash` (спросить пользователя).

### Hot-fix исключение

Прод упал, нужно зафиксить в течение часа? Допустим direct push в `main` ([ADR-0002 §8](../../../brain_matrica/adr/0002-pr-only-flow-no-direct-push.md)), **но обязательный follow-up PR постфактум** с описанием инцидента (для audit trail). Спросить пользователя через `AskUserQuestion`: «Это hot-fix аварии прода? (иначе — через PR)».

## Шаг 5. Боевой контур: получить код

**Это и есть выкатка.** VPS нет — код берётся из origin в локальную рабочую
копию, из которой запущены задачи планировщика.

```bash
cd D:\valstan\REPO\sarafan
git fetch origin
git log --oneline HEAD..origin/main       # что приедет
git checkout main
git pull --ff-only origin main
git log --oneline -3
```

**Ожидаемый вывод:** `git pull` — `Already up to date.` либо `Updating <old>..<new>` со
списком файлов; `git log --oneline -3` — три свежих коммита, верхний из них
коммит выкатки.

⚠️ **Рабочее дерево должно быть чистым.** `git pull` поверх незакоммиченной
правки переписывает файлы — а в этой папке запущены живые воркеры и веб.

Если в выкатываемом коммите менялись зависимости:

```bash
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

Если менялся `pyproject.toml` — переустановить пакет:

```bash
.\venv\Scripts\python.exe -m pip install -e .
```

## Шаг 6. Миграции БД (если есть)

**Раннер `scripts/migrate.py` на этой машине нерабочий:** он зовёт
`sudo -u postgres psql -d setka` (Linux-стиль), а здесь база называется
`sarafan` и лежит на 5433. Книжку `applied_migrations` ведём **вручную**.

Проверить, есть ли неприменённые миграции:

```bash
git diff --name-only HEAD~1 HEAD -- database/migrations
```

Появились `.sql` — применить их **в этом порядке** (по номеру файла):

```powershell
$env:PGPASSWORD = "<пароль из config\local-stand.env>"; $env:PGCLIENTENCODING = "UTF8"
& "C:\Program Files\PostgreSQL\17\bin\psql.exe" -h 127.0.0.1 -p 5433 -U setka `
  -d sarafan -v ON_ERROR_STOP=1 -f database\migrations\NNN_имя.sql
```

**Ожидаемый вывод:** `psql` печатает `CREATE TABLE` / `INSERT 0 1` и т. п. и
заканчивается без `ERROR`. Ошибка → миграция не применена (при `ON_ERROR_STOP=1`
psql останавливается на первой ошибке), состояние может быть частичным.

Затем — запись в журнал применённых миграций:

```sql
INSERT INTO applied_migrations (filename, sha256) VALUES
  ('NNN_имя.sql', '<sha256 файла>')
ON CONFLICT (filename) DO UPDATE
  SET sha256 = EXCLUDED.sha256, applied_at = CURRENT_TIMESTAMP;
```

sha256 файла:

```bash
Get-FileHash database\migrations\NNN_имя.sql -Algorithm SHA256
```

**Ожидаемый вывод:** `Algorithm  Hash` и 64 hex-символа; в `psql` — `INSERT 0 1`.

Готовый пример с sha256 и командами отката — §4
[`docs/regions/mari-el-batch1-inventory.md`](../../docs/regions/mari-el-batch1-inventory.md).

⚠️ **Миграции с данными — только по слову владельца** (гейт #025). Перед
применением: `AskUserQuestion` «Применить миграцию <файл> на боевой базе?» с
опциями «да / dry-run / отмена».

## Шаг 7. Перезапуск задач планировщика

Юнитов на этой машине нет — есть **задачи планировщика Windows**:

| Задача | Что поднимает |
|---|---|
| `setka` | веб (uvicorn на `127.0.0.1:8000`) |
| `setka-celery-worker` | воркер очереди `celery` |
| `setka-celery-worker-wave` | воркер очередей `wave,digest` |
| `setka-celery-beat` | beat (расписание) |
| `setka-vk-bot` | демон VK-бота |
| `setka-radar-intake` | приём радара |

Перезапускать **только те, что затронуты правкой**: код/шаблоны → `setka`;
tasks/modules → воркеры; расписание → `setka-celery-beat`; бот → `setka-vk-bot`.
Только тесты/доки — перезапусков нет.

> ⚠️ **`Stop-ScheduledTask` + `Start-ScheduledTask` НЕ перезапускают юнит — они
> его размножают.** Задача поднимает цепочку wscript → cmd → powershell →
> python; остановка задачи снимает только верхушку, а python-потомок переживает
> её и остаётся сиротой. Следующий старт поднимает **второй** экземпляр рядом
> (замер 26.11: на веб накопилось 11 экземпляров — P255).
>
> Правильный порядок — **снять задачу → снять процессы → поднять задачу**.
> Это делает [`infra/windows/stop-unit.ps1`](../../infra/windows/stop-unit.ps1):

```powershell
powershell -ExecutionPolicy Bypass -File infra\windows\stop-unit.ps1 -TaskName setka -Start
```

**Ожидаемый вывод:** `[setka] задача остановлена` → `[setka] снято процессов: N` →
`[setka] задача запущена, жду процессы…` → `[setka] живой pid=… start=…`.
Скрипт падает с ненулевым кодом, если процессы не снялись или не поднялись.

Сухой прогон (что будет снято — ничего не трогая):

```powershell
powershell -ExecutionPolicy Bypass -File infra\windows\stop-unit.ps1 -TaskName setka -WhatIfOnly
```

⚠️ **Шаг «снять процессы» гасит процессы боевого контура**: публикация стоит на
паузе, пока юнит не поднят снова. Это боевой контур, а не локальный стенд.

⚠️ **Жёсткая остановка оставляет задачи в `unacked`.** Убитый воркер не
подтверждает задачу, и сообщение пропадает из очереди, оставаясь в хеше
`unacked`; вернёт его компоновщик — но по таймауту видимости (P256). Возврат —
[`scripts/restore_unacked.py`](../../scripts/restore_unacked.py) (по умолчанию
сухой прогон, запись — с `--apply`).

## Шаг 7.5. Smoke-прогон пайплайна (dry-run)

За один шаг убедиться, что пайплайн **живой** (токены валидны, VK отвечает,
разбор → фильтр → сборка сводки проходят), **ничего не публикуя**: скрипт
ставит `parse_and_publish_theme(dry_run=True)` прямо в Celery и опрашивает
результат.

Пропускать, если деплой был **без рестарта worker/beat** (только доки,
статика, тесты) — тогда пайплайн не затронут. Рестартили worker/beat —
прогонять:

```powershell
$env:SETKA_ENV_FILES = "D:\valstan\REPO\sarafan\config\local-stand.env"
.\venv\Scripts\python.exe scripts\smoke_test.py --region mi --theme novost
```

> ⚠️ **`SETKA_ENV_FILES` обязателен.** Без него процесс стартует с пустым
> окружением: `DATABASE_URL` и `REDIS_URL` теряются, а `bootstrap_secrets`
> пишет «локальная копия env потеряна … восстановление из vault невозможно».
> На боевом контуре этот файл читает сам процесс (переменная окружения), а
> из обычной консоли её нет — это шаг Windows вместо `EnvironmentFile=` из
> systemd.

**Ожидаемый вывод:** `[smoke] dry-run пайплайна region=mi theme=novost` →
`[smoke] задача поставлена: task_id=…` → `[smoke] OK` с `posts_parsed=…`,
`would_publish=…`. Exit 0 — пайплайн жив. Exit 1 — провал (показать вывод и
разбираться). Exit 2 — ошибка постановки задачи. Exit 3 — **не доказано**:
diagnostics-задача ещё стоит в очереди (очередь глубже таймаута), но воркер
жив и задачи выполняет. Это **не провал деплоя и не пройденная проверка**:
читать строку `[smoke] НЕ ДОКАЗАНО…` — если там «воркер выполнил N задач
`parse_and_publish_theme`», шов пайплайна отработал на этом же коде, и деплой
можно принимать; если «ни одной `parse_and_publish_theme`» — шов не
подтверждён, смотреть живые волны глазами.

Эталон по умолчанию — `mi`/`novost` (регион с активным пулом); другой —
`--region <code> --theme <theme>`.

## Шаг 8. Health

```bash
.\venv\Scripts\python.exe scripts\wait_for_health.py --url http://127.0.0.1:8000/api/health/full --timeout 90 --interval 3
```

**Ожидаемый вывод:** `health OK: 200 за N попыт., X.Xs (http://127.0.0.1:8000/api/health/full)`.

Или напрямую:

```powershell
(Invoke-WebRequest http://127.0.0.1:8000/api/health/full -UseBasicParsing -TimeoutSec 30).StatusCode
```

**Ожидаемый вывод:** `200`, а в теле JSON — `"status":"healthy"` и
`"database":{"status":"healthy"}`.

Таймаут (exit 1) — веб не поднялся: смотреть журнал (Шаг 9 / откат), а не
перезапускать вслепую.

## Шаг 9. Замер: очереди и расход движка

```bash
.\venv\Scripts\python.exe scripts\local_status.py
```

**Ожидаемый вывод** — блок «СОСТОЯНИЕ САРАФАНА»: память машины, длины очередей
(`celery`, `wave`, `digest`, `agent`, …), волны в работе, посты без вердикта,
публикации за 24 ч и за 2 ч, кандидаты групп, конвейер сайтов, пул движка
MiniMax и ошибки в хвосте логов воркеров.

```bash
.\venv\Scripts\python.exe scripts\minimax_renew_check.py
```

**Ожидаемый вывод** — «АККАУНТ В РАБОТЕ» (пул и его состояние), «ВХОД
(access-токен)» (срок и состояние сессии CLI), «РАСХОД (окно 24 ч)» (вызовы,
успешные, отказы по причинам) и вердикт одним из: `продление сработало`,
`Карман отклонил продление`, `вход не продлили`, `не проверено`.

Если перезапускались воркеры — сверить, что в логах нет свежих ошибок:

```powershell
Get-Content logs\setka-worker.err.log -Tail 50 | Select-String -Pattern 'ERROR|CRITICAL|Traceback'
Get-Content logs\setka-wave-worker.err.log -Tail 50 | Select-String -Pattern 'ERROR|CRITICAL|Traceback'
```

**Ожидаемый вывод:** пусто (ни одной строки с ошибкой). Непусто — разбираться
до закрытия сессии.

## Шаг 9.5. Зеркало секретов в комнату КАРМАНА (P038)

Только если этот релиз **выпускал или ротировал секрет** (VK-токены, COMM-ключи,
секреты ESA-клиентов, гранты): тем же ходом положить копию в свою комнату
bulk-upsert'ом — иначе зеркало отстаёт молча, а восстанавливает старое тоже
молча. Ротаций не было — пропустить молча, шаг ничего не делает.

Рецепт — шаг 4 из `brain_matrica/docs/KARMAN_ROOM.md` (читать там, адрес и
токен — только с прод-бокса, в репо им не место). После — сверить чтением:
запросить обратно перечислением всех ожидаемых имён (промах любого — 404
с именами). Значения секретов — никогда в чат, лог и коммит.

## Шаг 10. Финальный отчёт

- Что коммитнули (`git log -1 --stat`)
- Что выкачено (на боевом контуре новый коммит `<hash> <subject>`)
- Какие миграции применены (если были)
- Какие задачи перезапущены
- Результаты health-проверок и замеров (Шаги 8–9)
- Если в `PENDING_FOLLOWUPS.md` остались хвосты — напомнить какие

## Если что-то упало

- **Тесты упали** → стоп до коммита, разобраться. **Никогда не** обходить через `--no-verify`.
- **psql упал на миграции** → откатить если можно (`BEGIN; ... ROLLBACK;` либо обратная миграция). Зафиксировать в `PENDING_FOLLOWUPS.md` как 🔴.
- **Задача не поднялась после рестарта** → `logs\setka-<юнит>.err.log` и `logs\setka-web-supervisor.log`. Чаще всего — синтаксис/импорт ошибка от свежего коммита. Откатить код на предыдущий коммит (`git checkout <prev-sha>` + перезапуск) — **только с явным «да» пользователя через AskUserQuestion**.
- **`/api/health/full` отвечает 500** → тоже самое: журнал, откат.
- **Воркер поднялся, но код старый** → задача поднята до `git pull`. Перезапустить задачу ещё раз.

Никогда не оставляй боевой контур в сломанном виде. Если не можешь починить за 5 минут — спроси «откатываемся?», и при «да» выполни откат.
