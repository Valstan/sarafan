# Разбор задания: гонка profile.json сжигала аккаунты MiniMax (2026-12-23)

**Промт:** владелец: «видимо неправильно идет забор или выдача аккаунтов… там еще много аккаунтов с 3 и 4 тысячами очков кредитов на счету, надо проверить и исправить работу с аккаунтами, там есть еще что использовать».
**Маршрут:** простая задача (координатор → программист → критик → тестер).

## Разбор (координатор)

**Факты на живой базе.** 22.12 все 333 карточки пула получили `used_on=2026-12-22`;
из них **70 — с остатком ≥3000 очков** (например, 4395, 3428, 3990, 4384).
У всех этих 70 `last_used_reason="выдан Сарафаном"` — то есть их выбрали, на
них был один успешный вызов, после чего движок взял следующий аккаунт, хотя
вендор не говорил «пусто». После сброса суток 23.12 в работе снова 330
пригодных, и один аккаунт `f7n…` использован 315 раз без ротации — значит,
проблема не в «очки кончились», а в потере привязки к текущему аккаунту.

**Корень.** `profile.json` рабочей области хранит и общее состояние пула, и
привязку `account_source / pool_account_id / pool_file`. Его пишут несколько
воркеров (`celery` и `wave`) через `Path.write_text`: файл сначала
обрезается, потом пишется. Читатель в этот момент получает пустой/частичный
JSON → `_read_profile_meta` возвращает `{}` → `_current_pool_card()` = None
→ `_chat_local_pool` берёт **следующий** аккаунт и помечает его
`mark_used(«выдан Сарафаном»)`. Так аккаунт с 3–4 тыс. очков сгорал за один
успешный вызов. Гонка воспроизведена: 2000 записей / 4598 чтений → 1512
чтений без `pool_account_id`; в тесте на Windows чтение также ловит
`PermissionError` во время `os.replace`.

## План

1. Атомарная запись `profile.json`: уникальный temp + `os.replace`.
2. Межпроцессный замок на read-modify-write (`_profile_meta_lock`, O_EXCL-файл
   со stale-снятием) и общий `_update_profile_meta`.
3. Перевести все писатели `profile.json` на замок/атомарную запись:
   `materialize_pool_profile`, `_write_shared_meta`, `_clear_current_pool_account`,
   `_remember_exhausted`, `_remember_activation_day/attempt`,
   `materialize_leased_profile`.
4. `_read_profile_meta`: до 5 попыток при `OSError`/`ValueError` (Windows
   `PermissionError` во время replace и частичный JSON), `FileNotFoundError` —
   сразу `{}`.
5. Регресс-тесты: повторный успешный вызов не меняет аккаунт; частичный JSON
   не стирает привязку; конкурентные писатели/читатели не теряют
   `pool_account_id`.
6. Не менять правило «сегодняшний аккаунт повторно не берём» и не трогать
   `used_on` задним числом; не менять схему данных.

## Что сделал программист

- `modules/minimax_engine.py`: `_write_profile_meta` (unique temp +
  `os.replace`), `_profile_meta_lock` (O_EXCL, stale 30 с), `_update_profile_meta`,
  retry-чтение `_read_profile_meta`; все писатели `profile.json` переведены на
  новые helpers.
- `tests/test_classifier/test_local_pool_source.py`: +3 теста
  (повторный успех на том же аккаунте; частичный JSON + `_write_shared_meta`;
  конкурентные потоки writer/reader).
- Живой замер после полуночи: 23.12 один аккаунт `f7n…` используется 315+
  раз, 381 вызов за сутки — `used_today=1`, ротации нет; вчерашние 70
  высокоочковых аккаунтов снова в числе ~330 пригодных.

## Совет

Совет не собирался — простая задача по docs/INTAKE.md §2: правка одного модуля и тестов, без изменения схемы данных и внешних контрактов.

## Вердикт критика

[критик] Правка бьёт в корень: потеря привязки возникала из-за неатомарного
`profile.json` под несколькими воркерами. Замечания закрыты до приёмки:

1. `os.replace` на Windows может на миг дать `PermissionError` читателю —
   `_read_profile_meta` теперь повторяет и `OSError`, и `ValueError`
   (до 5 попыток, 20 мс), `FileNotFoundError` сразу `{}`.
2. Все писатели `profile.json` используют один замок и атомарную запись;
   read-modify-write не теряет соседние поля (`account_source/pool_account_id`).
3. Тест конкурентных потоков теперь читает через production-`_read_profile_meta`,
   а не голый `Path.read_text`, и не роняет поток `PermissionError`.
4. Правило «сегодняшний аккаунт не берём» и `used_on` не тронуты — это
   отдельное решение владельца; правка только про гонку записи.

## Стенд (тестер)

| Проверка | Результат |
|---|---|
| `pytest tests/test_classifier/test_local_pool_source.py -q` | **28 passed** |
| связанные: `test_minimax_account_source.py`, `test_minimax_session_renew.py`, `test_karman_lease.py`, `test_neural_usage.py` | **82 passed** |
| воспроизведение гонки до правки (2000 writes / 4598 reads) | **1512** чтений без `pool_account_id` |
| конкурентный тест после правки | без потерь привязки |
| живой замер 23.12 | `f7n…` 315+ успешных вызовов подряд, `used_today=1`, 330 пригодных |

## Приёмка

- `pre-commit run --all-files` — **Passed** (black, isort, flake8, secret scan,
  pending layout, brain consistency, expert review, memory ceilings, stand canon).
- `pytest tests/test_classifier/test_local_pool_source.py -q` — **28 passed**.
- Связанные: `test_minimax_account_source.py`, `test_minimax_session_renew.py`,
  `test_karman_lease.py`, `test_neural_usage.py` — **82 passed**.
- Полный `pytest tests/ -q` — **5865 passed, 1 failed, 61 skipped**; единственное
  падение — известный окруженческий `tests/test_classifier/test_local_engine.py::test_daemon_local_mode_runs_command_without_ssh`
  (на машине нет WSL), к правке не относится.
- PR: #PRNUM · CI `test (3.12)` — см. гейт PR.
- После merge: `git pull` и перезапуск воркеров `setka-celery-worker` и
  `setka-celery-worker-wave` (человеческий гейт #025) — только тогда новый код
  начнёт работать в бою.
- Исторические `used_on` не переписываются; после сброса суток аккаунты с
  оставшимися очками снова доступны (23.12 — 330 пригодных, `used_today=1`).
