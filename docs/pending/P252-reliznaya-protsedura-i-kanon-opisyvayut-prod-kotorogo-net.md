# P252 — Релизная процедура и часть канона описывают прод, которого больше нет

**Приоритет:** 🟡 техдолг (канон врёт; выкатка на стенд идёт руками)
**Открыто:** 2026-11-26 · `⏱ 2026-11-26 · snooze 0 · fresh`

## Симптом

После переезда (26.11) боевой контур — локальная Windows-машина, а процедура
выкатки и часть канона всё ещё описывают выкатку на VPS по SSH:

- [`.claude/commands/reliz.md`](../../.claude/commands/reliz.md) — «PR → merge →
  SSH `git pull` → миграции → `systemctl restart` → health»;
- `docs/REMOTE_ACCESS.md`, `docs/OPERATIONS.md`, `docs/START_HERE.md` —
  прод-доступ, systemd-юниты, каталог `~/SETKA`;
- `AGENTS.md` §«Состояние проекта» — до 26.11 утверждал, что «прод не остановлен
  и остаётся страховкой». Поправлено 26.11 (PR #1300), остальные документы —
  нет.

Бокса нет: `systemctl` там нечего делать, SSH-алиас `sarafan` ведёт в никуда.
Значит, релиз на стенд сегодня — руками: `git pull` в `D:\valstan\REPO\sarafan`,
рестарт задач планировщика (`setka-web`, `setka-celery-worker`,
`setka-celery-worker-wave`, `setka-celery-beat`, `setka-vk-bot`, приём радара),
health `http://127.0.0.1:8000/api/health/full`.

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

## Что делать

1. **Переписать `.claude/commands/reliz.md` под стенд:** `git pull` → (миграции,
   если есть) → `Stop-ScheduledTask`/`Start-ScheduledTask` для шести задач →
   health `http://127.0.0.1:8000/api/health/full` → замер очередей и журнала
   расхода (`scripts/local_status.py`, `scripts/minimax_renew_check.py`).
2. **Переписать `docs/OPERATIONS.md` и `docs/START_HERE.md`** под локальный
   контур: PostgreSQL 5433, Redis 6379, логи в `logs/`, планировщик вместо
   systemd, `infra/windows/*.ps1` вместо юнитов.
3. **`docs/REMOTE_ACCESS.md` не трогать** — правило «прод только по SSH» останется
   верным для будущего прода; достаточно пометить, что текущего прода нет.
4. **Решить, кто катит.** Стенд теперь и есть прод, значит релизная процедура
   нужна как никогда — иначе каждое обновление остаётся ручной операцией в
   темноте.

## Связанное

- [P249](P249-fizicheskie-shagi-posle-pereezda-udalit-vps-dns-sosedi.md) —
  удаление VPS, DNS-записи, соседи.
- [P251](P251-lokalnyj-stend-ne-sbiraetsya-iz-repo.md) — стенд не собирается
  из репозитория.
- `docs/MIGRATION_TO_WINDOWS.md`, `infra/windows/README.md` — что уже есть по
  локальному запуску.
- [ADR-0023](../../docs/adr/0023-pereezd-boevogo-kontura-na-lokalnuyu-mashinu.md) —
  переезд боевого контура на локальную машину.
