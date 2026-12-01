# P252 — Релизная процедура и часть канона описывают прод, которого больше нет

**Приоритет:** 🟡 техдолг (релизная процедура и два кано-документа переписаны
под живой контур; осталось — прочие мемочки и решение владельца «кто катит»)
**Открыто:** 2026-11-26 · `⏱ 2026-11-26 · snooze 0 · fresh`

## Статус на 2026-12-01 (промт КАРМАНА #430)

**Пункт 4 записи («Решить, кто катит») — не входил в это задание** и остаётся
за владельцем: по AGENTS.md §«Автономия под гейтами» деплой не-схемных правок
идёт авто под гейтом, но *кто и когда катит* в новом контуре (машина владельца
живёт и работает, релиз на ней — это рестарт боевых задач) — решение человека.
Ниже — что сделано по пунктам 1–3 и что проверено.

## Симптом

После переезда (26.11) боевой контур — локальная Windows-машина, а процедура
выкатки и часть канона всё ещё описывают выкатку на VPS по SSH:
`systemctl restart`, каталог `~/SETKA`, SSH-алиас `sarafan`.

- [`.claude/commands/reliz.md`](../../.claude/commands/reliz.md) — «PR → merge →
  SSH `git pull` → миграции → `systemctl restart` → health»;
- `docs/REMOTE_ACCESS.md`, `docs/OPERATIONS.md`, `docs/START_HERE.md` —
  прод-доступ, systemd-юниты, каталог `~/SETKA`;
- `AGENTS.md` §«Состояние проекта» — до 26.11 утверждал, что «прод не остановлен
  и остаётся страховкой». Поправлено 26.11 (PR #1300), остальные документы — нет.

Бокса нет: `systemctl` там нечего делать, SSH-алиас `sarafan` ведёт в никуда.

## Чем это грозит

1. **Агент выполнит `/reliz` по инструкции** — команды упираются в отсутствующий
   сервер, ход потрачен; хуже — агент решит, что «прод не трогаем», и оставит
   стенд на старом коде, а переезд в этом смысле и есть.
2. **Канон врёт читателю.** Чем больше документов описывают несуществующий прод,
   тем выше шанс, что следующий агент примет неверную картину за факт.
3. **Обкатки нет:** как на стенде катить миграции, что делать, если веб-экземпляр
   упал (супервизор поднимает его сам — замер 26.11 17:26:43→17:26:47), как
   проверить, что новый код действительно в воркерах (регрессия движка, PR
   #1297, встаёт только после рестарта).

## Миграции на этой машине (уточнение 30.11)

`scripts/migrate.py` на локальной Windows-машине **нерабочий**: его раннер —
`sudo -u postgres psql -d setka` (Linux-стиль, и база тут называется `sarafan`,
а не `setka`). Поэтому книжку `applied_migrations` ведём **вручную**: саму миграцию —
`psql -v ON_ERROR_STOP=1 -f database\migrations\<файл>.sql`, запись в журнал —
`INSERT INTO applied_migrations (filename, sha256) VALUES (...) ON CONFLICT
(filename) DO UPDATE SET sha256 = EXCLUDED.sha256, applied_at = CURRENT_TIMESTAMP`.
Готовый пример с sha256 и командами отката — §4
[`docs/regions/mari-el-batch1-inventory.md`](../regions/mari-el-batch1-inventory.md)
(миграция 120, порция Марий Эла).

## Что сделано (промт КАРМАНА #430, 01.12.2026)

### 1. Релизная процедура переписана под живой контур

[`.claude/commands/reliz.md`](../../.claude/commands/reliz.md) — порядок шагов
стал «**код → миграции → перезапуск → health → замер**», и каждый шаг написан
командой с ожидаемым выводом:

- **код** — `git fetch` / `git checkout main` / `git pull --ff-only origin main`
  в рабочую копию боевой машины (`D:\valstan\REPO\sarafan` — она же корень
  живого приложения);
- **миграции** — вручную через `psql -f` (раннер `migrate.py` нерабочий), с
  записью в журнал `applied_migrations` и sha256 файла;
- **перезапуск** — шесть задач планировщика (`setka`, `setka-celery-worker`,
  `setka-celery-worker-wave`, `setka-celery-beat`, `setka-vk-bot`,
  `setka-radar-intake`) через `infra/windows/stop-unit.ps1`;
- **health** — `scripts/wait_for_health.py` и `http://127.0.0.1:8000/api/health/full`;
- **замер** — `scripts/local_status.py` и `scripts/minimax_renew_check.py`.

⚠️ **Важная поправка к формулировке задания:** шаг «перезапуск» описан как
`Stop-ScheduledTask`/`Start-ScheduledTask`, но на живой машине **эта пара не
перезапускает юнит, а размножает его**: задача поднимает цепочку
wscript → cmd → powershell → python, остановка снимает только верхушку, а
python-потомок переживает её сиротой (замер 26.11: на вебе накопилось 11
экземпляров — P255). Правильный порядок «снять задачу → снять процессы → поднять
задачу» реализует `infra/windows/stop-unit.ps1` — он и указан в процедуре.
Отдельной памяткой об этом сказано в `infra/windows/README.md` и
`docs/OPERATIONS.md` §2.

### 2. Канон переписан под локальный контур

- [`docs/OPERATIONS.md`](../OPERATIONS.md) — что где работает (порты **5433** /
  **6379** / **8000**, задачи планировщика, логи в **`logs/`**), перезапуск через
  `infra/windows/*.ps1`, миграции вручную, бэкап, мониторинг, troubleshooting.
  Юниты systemd и каталог `~/SETKA` из документа убраны.
- [`docs/START_HERE.md`](../START_HERE.md) — быстрый старт под живой контур:
  окружение, health, перезапуск задач, тесты, чек-лист.
- [`docs/REMOTE_ACCESS.md`](../REMOTE_ACCESS.md) — **не переписан**: добавлена
  пометка, что текущего боевого VPS нет (бокс удалён 30.11), а правило «прод
  только по SSH» остаётся в силе для будущего прода. Текст правила не выброшен
  и не ослаблен.
- `AGENTS.md` — точечно: цепочка релиза в §«Жизненный цикл задачи», строка
  деплоя в §«Автономия под гейтами», «Полезные ad-hoc команды» и «Когда что-то
  идёт не так», строка про `OPERATIONS.md`/`REMOTE_ACCESS.md` в §«Источники
  правды». Раздел «Прод-доступ — только SSH» **не тронут** — это правило для
  будущего прода.
- `.claude/commands/close_session.md` — две строки, где описывался релиз по
  SSH и `systemctl restart`.

### 3. Гейт на возврат устаревшего канона

[`scripts/stand_canon_gate.py`](../../scripts/stand_canon_gate.py) — сканер
живых памяток выкатки (`.claude/commands/reliz.md`,
`.claude/commands/close_session.md`, `docs/OPERATIONS.md`,
`docs/START_HERE.md`). Ловит: `systemctl`, каталог `~/SETKA`, `ssh … sarafan`,
`git pull` по SSH. Плюс **белый список** — памятка обязана содержать следы
живого контура (порты, `logs/`, `infra/windows`, шаги выкатки) и соблюдать их
порядок: чёрный список без белого проходит вырезанный живой контур.

Гейт подключён к pre-commit (`stand-canon`) и покрыт тестом
[`tests/test_infra/test_stand_canon_gate.py`](../../tests/test_infra/test_stand_canon_gate.py)
(13 тестов).

**Проверка на подставленном устаревшем фрагменте (факт):** в копию
`.claude/commands/reliz.md` подставлена строка
`ssh sarafan "cd ~/SETKA && git pull --ff-only origin main"` — гейт покраснел
(exit 1) с тремя срабатываниями на строке 392: `vps-deploy-root`,
`ssh-to-vps`, `git-pull-over-ssh`. На текущем каноне — exit 0.

### Побочная правка гейта sudo (01.12.2026)

Полный прогон тестов вскрыл ложное срабатывание сторожа
[`tests/test_infra/test_sudo_policy.py`](../../tests/test_infra/test_sudo_policy.py):
он запрещал в `docs/OPERATIONS.md` **голую подстроку** `setka-worker` — имя
снятого белого списка sudoers (`infra/sudoers/setka-worker`, удалён 21.10).
Но на боевой машине stderr-лог воркера очереди `celery` действительно
называется `logs\setka-worker.err.log` (имя задаёт
`Start-StandProcess -Name "setka-worker"` в `infra/windows/start-worker.ps1`),
и корректная таблица логов в OPERATIONS.md попадала под запрет.

Проверка переведена с подстроки на **артефакт**: запрещено упоминание любого
файла белого списка в каталоге sudoers (кроме канона правила `valstan-dev` и
его README), а не любое упоминание подстроки. Проверено мутацией: и
`infra/sudoers/setka-worker`, и переименованный `infra/sudoers/worker-allowlist`
краснеют — защита не ослаблена, а стала точной.

## Сверка с живой машиной (замер 01.12.2026, только чтение)

Источник истины — живая машина; расхождения с записью проекта приведены по
живому.

| Что | Запись проекта | Живая машина (01.12.2026) | Расхождение |
|---|---|---|---|
| PostgreSQL | 5433, база `sarafan` | **5433**, база `sarafan`, кластер `downloads\pgdata`, 17.6 | нет |
| Redis | 6379 | **6379** (`setka-redis`, живой процесс `redis-server`) | нет |
| Веб | `127.0.0.1:8000` | **8000**, health `/api/health/full` → 200 | нет |
| Задача веба | в записи названа `setka-web` | **`setka`** (лог-файл при этом `setka-web.log`) | **есть**: имя задачи в записи неверное |
| Очереди | `celery`, `wave`/`digest` | `celery`, `wave,digest` (пул `threads`) | нет |
| Логи | — | `logs\`: stdout (`celery-worker.log`, `celery-wave.log`, `celery-beat.log`, `vk-bot.log`, `radar-intake.log`, `setka-web.log`) + stderr (`setka-worker.err.log`, `setka-wave-worker.err.log`, `setka-beat.err.log`, `setka-vk-bot.err.log`, `setka-radar-intake.err.log`, `setka-web.err.log`) | **есть**: в записи разницы stdout/stderr не было, а ошибки celery лежат в stderr |
| Бэкап | ежедневно 03:00 | задача `sarafan-db-backup`, каталог `%LOCALAPPDATA%\sarafan-backups` | нет |
| Туннель | — | задача `setka-public-tunnel` **отключена**, туннель держит лаунчер мозга | **есть**: наша задача выключена |
| Проба состояния | `scripts/local_status.py` | работает, читает **stdout**-логи | **есть**: из-за этого её «0 ошибок» пустое (P254) |

## Что НЕ делалось (след нулевой)

- **Релиз не выполнялся.** Ни `git pull` в боевой рабочей копии, ни миграций, ни
  рестарта задач планировщика, ни выкатки. Проверка инструкции — **только
  чтением**: `http://127.0.0.1:8000/api/health/full` → 200 (`status: healthy`,
  база healthy, 85 регионов, 3415 сообществ), `scripts/local_status.py`
  (очереди пусты, 1095 публикаций за 24 ч, 0 ошибок в хвосте логов),
  `scripts/minimax_renew_check.py` (вход аккаунта продлён до 13:03, 928 вызовов
  за 24 ч). Боевой контур не тронут.
- **Пункт 4 записи не выполнялся** — «кто и когда катит» (за владельцем).
- **Секреты не читались и не печатались**; env-файл стенда использовался только
  для чтения портов и имён задач.
- **Полный прогон тестов:** 5522 passed, 37 skipped. Один падающий тест
  (`test_pick_healthy_read_token_skips_dead_and_cooldowns_it`) — **не связан с
  правкой**: контрольный прогон на **чистом `origin/main`** (worktree) упал на
  трёх других тестах того же класса (счётчики Prometheus в
  `test_digest_metrics.py`), а каждый из них поодиночке проходит. Значит, это
  **флака порядка тестов на Windows-машине** (та же грабля, что зафиксирована в
  handoff: «контрольный прогон на чистом `origin/main` даёт красные, авторитетный
  гейт — CI `test (3.12)`»), а не регрессия. Моя правка не трогает ни `modules/`,
  ни эти тесты (`git diff --cached -- modules/ tests/test_vk_token_router/
  tests/test_monitoring/ monitoring/` — пусто).

## Что осталось за рамками (на будущее)

- Прочие мемочки `.claude/commands/` (`check.md`, `celery.md`, `logs.md`,
  `sql.md`, `curate.md`, `distill.md`, `discover_communities.md`, `sites.md`,
  `progon.md`, `start.md`) и `docs/DEPLOY.md` ещё описывают SSH-выкатку на
  удалённый бокс. Это отдельная работа: правило «прод только по SSH» и
  содержимое этих файлов связаны с **будущим** продом, и переписывать их надо
  вместе с ним, а не по одной.
- `docs/REMOTE_ACCESS.md` и раздел «Прод-доступ — только SSH» в `AGENTS.md`
  намеренно оставлены как есть (правило для будущего прода) — они вне области
  гейта, и это зафиксировано в самом сканере.
- `AGENTS.md` §«Состояние проекта» — дата и числа тестов требуют сверки с
  фактом после мержа (в записи стояло «5312 тестов», в handoff — 5518).

## Связанное

- [P249](P249-fizicheskie-shagi-posle-pereezda-udalit-vps-dns-sosedi.md) —
  удаление VPS, DNS-записи, соседи.
- [P251](P251-lokalnyj-stend-ne-sbiraetsya-iz-repo.md) — стенд не собирается
  из репозитория.
- [P254](P254-proba-stenda-chitaet-ne-te-logi.md) — проба состояния читает не те
  логи (следствие найдено при сверке 01.12).
- [P255](P255-veb-stenda-lezhit-supervizor-plodit-ekzemplyary.md) — шторм
  экземпляров веба (почему `Stop-ScheduledTask` не перезапускает, а размножает).
- `docs/MIGRATION_TO_WINDOWS.md`, `infra/windows/README.md` — что уже есть по
  локальному запуску.
- [ADR-0023](../../docs/adr/0023-pereezd-boevogo-kontura-na-lokalnuyu-mashinu.md) —
  переезд боевого контура на локальную машину.
