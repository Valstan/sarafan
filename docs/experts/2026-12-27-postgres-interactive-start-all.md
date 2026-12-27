# Разбор задания: PostgreSQL — Interactive-автозапуск и ручной подъём контура (2026-12-27)

**Промт:** сообщение владельца 27.12 после разбора простоя: «надо оба варианта, чтобы и при входе в систему все поднималось, и чтобы просто не перезагружая винду можно было поднять все рабочие процессы».
**Маршрут:** простая задача

## Разбор (координатор)

- Суть: 26.12 в 18:30 MSK упал PostgreSQL на 5433; публикации встали на ~14 ч. Задача `setka-postgres` была S4U — для администратора S4U даёт elevated-токен, а PostgreSQL под администратором не стартует. База держалась сиротой с 25.12 и упала вместе с породившей её сессией.
- Что должно измениться: `setka-postgres` регистрируется как Interactive (как воркеры); сторож считает его интерактивным; появляется команда ручного подъёма всех недостающих юнитов без перезагрузки.
- Границы: `infra/windows/register-scheduled-tasks.ps1`, `infra/windows/watchdog.ps1`, `infra/windows/stop-unit.ps1`, `infra/windows/start-all.ps1`, `tests/test_infra/test_stand_autostart.py`, docs/OPERATIONS/START_HERE/README.
- Что НЕ делаем: не переводим веб/Redis/туннель на Interactive (их S4U работает); не заводим отдельного non-admin пользователя — это отдельное решение, если понадобится no-login для БД.

## Совет

Совет не собирался: простая задача по `docs/INTAKE.md` §2 — правка регистрации задачи, сторожа и тестов, без схемы данных и нового контракта; маршрут координатор → программист → критик.

## План

1. `register-scheduled-tasks.ps1`: снять `NoLogin` с `setka-postgres`, объяснить причину в комментарии.
2. `watchdog.ps1`: `Logon = $true` для PostgreSQL; добавить `-Force` для обхода паузы.
3. `start-all.ps1`: обёртка над `watchdog.ps1 -Force` — поднять всё недостающее без перезагрузки.
4. Тесты: PostgreSQL не S4U; сторож считает его интерактивным; `start-all` вызывает сторож с `-Force`.
5. Документация: OPERATIONS/START_HERE/README; после перерегистрации задач на машине — закрыть/обновить P274.

## Что сделал программист

- `infra/windows/register-scheduled-tasks.ps1`: у `setka-postgres` убран `NoLogin`; добавлен комментарий про S4U/elevated-токен и отказ PostgreSQL.
- `infra/windows/watchdog.ps1`: PostgreSQL помечен `Logon = $true`; добавлен `-Force`, `Test-Cooldown` его учитывает.
- `infra/windows/start-all.ps1`: новая обёртка, вызывает `watchdog.ps1 -Force -WaitSeconds`.
- `infra/windows/stop-unit.ps1`: из подсказки про S4U убран PostgreSQL.
- `tests/test_infra/test_stand_autostart.py`: PostgreSQL добавлен в `LOGIN_UNITS`; добавлены тесты на отсутствие S4U и на `start-all`.
- `docs/OPERATIONS.md`, `docs/START_HERE.md`, `infra/windows/README.md`: описаны Interactive-статус PostgreSQL и команда ручного подъёма.

## Вердикт критика

[критик] Правка бьёт в причину: PostgreSQL не может работать под S4U-админ-токеном, поэтому Interactive — корректный и минимальный выбор; no-login для одной БД ничего не даёт, пока воркеры и beat ждут входа. `start-all.ps1` не изобретает вторую логику, а переиспользует проверенный сторож с обходом паузы; живые юниты не трогает. Замечаний, блокирующих приёмку, нет.

## Стенд (тестер)

| Ситуация | Результат | Примечание |
|---|---|---|
| `pytest tests/test_infra/test_stand_autostart.py -q` | см. приёмку | проверка тестов после правки |
| `watchdog.ps1 -CheckOnly` | см. приёмку | живой контур после правки |
| Ручной подъём без перезагрузки | `start-all.ps1` | проверить после перерегистрации задач |

## Приёмка (координатор, тестер)

- [координатор] Правка в ветке `fix/postgres-interactive-autostart`; после зелёных проверок — PR и squash-merge.
- [тестер] Целевые тесты и полный `pytest` — после правки; результат фиксируется в PR.
- [координатор] Перерегистрация задач на машине требует повышенного PowerShell: `apply-autostart.ps1`; после неё временная `setka-postgres-interactive` снимается.
- [координатор] 27.12 09:57: `apply-autostart.ps1` выполнен от администратора; `setka-postgres` — Interactive/Limited/Running, временная задача снята, `start-all.ps1` поднял все юниты, health `healthy`. P274 закрыт.
