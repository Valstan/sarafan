# P284 — Дневная сводка звала движок MiniMax из корутины: сторож P253 отбивал пересказ, сборник уходил в механический фолбэк

> Запись `P284` реестра [PENDING_FOLLOWUPS](../PENDING_FOLLOWUPS.md). Индекс грепается, запись читается целиком, реестр целом не читается никогда ([D-097](../../AGENTS.md)).

**Статус:** ⏱ 2026-12-02 · snooze 0 · ⏳ В РАБОТЕ — код исправлен и проверен «красным», PR открыт; осталось merge, рестарт юнитов (повышенный PowerShell) и живая проверка

## Симптом

02.12 в 22:05:57 МСК в журнале вызовов движка (`logs/minimax_usage.jsonl`) — отказ
с меткой `daily_digest`:

```json
{"ts": "2026-12-02T19:05:57.785134+00:00", "account": "work", "ok": false, "reason": "runtime",
 "detail": "RuntimeError: minimax_capacity.lease: синхронный Redis из корутины запрещён — он блокирует поток event-loop (P253: коллизия «петля занята» растягивалась на секунды connect'а с ретраями). Зови из синхронного контекста (await asyncio.to_thread(...)) или используй redis.asyncio.",
 "duration_ms": 0, "label": "daily_digest"}
```

Это **единственный** вызов движка с меткой `daily_digest` за 02.12: остальные датированы
30.11, когда сторож ещё не стоял в живых процессах.

## Причина

`modules/publisher/daily_digest.py::build_digest_from_posts` — **async**-функция — звала
**синхронную** `summarize(posts, region=region_name)` (строка 561) прямо из корутины.
Дальше по цепочке:

```
tasks/digest_tasks.py::publish_daily_digest_region
  → run_coro(_publish_daily_digest(...))          # путь воркера
  → _digest_for_region (async)                    # tasks/digest_tasks.py:229
  → await daily_digest.build_digest_from_posts()  # tasks/digest_tasks.py:298
  → summarize(posts, region=region_name)          # modules/publisher/daily_digest.py:561  ← ДЕФЕКТ
  → rewriter._chat_call(label="daily_digest")     # modules/publisher/rewriter.py:200
  → headless.chat → modules/minimax_capacity.py::lease
  → forbid_sync_redis("minimax_capacity.lease")   # utils/redis_guard.py:51
  → RuntimeError
```

Движок берёт слот вызова **синхронным** Redis, а сторож P253 это запрещает: синхронный
connect держит поток петли (то же, что лечил PR #1349 «петля под владельцем»).

**Что из этого вышло наружу.** `summarize()` вернул пусто, и сборник собрался на
механическом фолбэке `fallback_item` (первое предложение источника): сводка вышла, но
**пересказа движка в ней нет** — деградация без ошибки. В логе воркера в 22:07:22:
`daily digest: регион=afanasyevo опубликовано=False пунктов=5 знаков=1203`, затем
`daily digest: регионов=1 опубликовано=0`.

## Почему статический гейт промолчал

Два независимых дефекта самого гейта (`tests/test_core/test_no_sync_redis_in_coroutines.py`):

1. **Правило R3 было мёртвым.** Оно сравнивало *строку* `"модуль.функция"` с набором
   **пар** `("модуль", "функция")` ⇒ сравнение не срабатывало никогда. Записи
   `BLOCKING_ENGINE_CALLS` (классификатор, `chat`, переписывание постов) не ловились
   этим правилом вообще — оно молчало с момента появления.
2. **Локальные функции своего модуля не проверялись.** Вызов по короткому имени
   (`summarize(...)` внутри `daily_digest.py`) в правила не попадал: `from_imports` для
   него пуст, модуль не помечен как sync-Redis.

Проверено вручную на живом коде: `_scan()` возвращал только остаток
`web/api/notifications.py`, то есть гейт был зелёным при живом отказе.

## Что сделано

* `modules/publisher/daily_digest.py`: `summarize(...)` уходит в поток —
  `await asyncio.to_thread(summarize, posts, region=region_name)`, ровно как в
  конвейере ([P281](P281-konveyer-zval-dvizhok-iz-korutiny.md)), классификаторе,
  discovery, ad_network. Механика и поведение фолбэка не меняются.
* `tests/test_core/test_no_sync_redis_in_coroutines.py`: R3 переведён на **пары**
  (модуль, функция) — правило ожило; добавлена проверка локальной функции того же
  модуля; в `BLOCKING_ENGINE_CALLS` добавлена пара
  `("modules.publisher.daily_digest", "summarize")`.
* `tests/test_publisher/test_daily_digest.py`: регресс-тест «пересказ идёт вне петли» —
  проверяет не «сработал ли сторож», а **где** шёл вызов: в потоке петли
  `asyncio.get_running_loop()` поднимается, в потоке-воркере — падает.

## Проверка «красным» (обязательна)

* На коде **до** правки гейт краснеет точно по дефекту:
  `modules/publisher/daily_digest.py: modules.publisher.daily_digest.summarize`.
* На коде **до** правки регресс-тест падает: `in_event_loop=True`.
* На исправленном коде: `pytest tests/test_publisher/test_daily_digest.py
  tests/test_core/test_no_sync_redis_in_coroutines.py` — **36 passed**; линты
  (black/isort/flake8 с параметрами репозитория) — чисто.

**Побочный плюс правки гейта:** с ожившим R3 весь проект просканирован заново — других
путей «корутина → движок» не осталось (в гейте остаётся только известный остаток
`web/api/notifications.py`, он в белом списке `KNOWN_REMAINING`).

## Осталось

1. Merge PR (обход гейта запрещён — ждём зелёного `test (3.12)`).
2. Перезапуск юнитов в **повышенном** PowerShell: код в памяти процессов, без
   рестарта фикс в бою не появится (порядок обязателен: снять задачу → снять
   процессы → поднять задачу, `infra/windows/stop-unit.ps1`).
3. Живая проверка: вызов движка с меткой `daily_digest` — `ok=true`, отказов
   `runtime` по этой метке нет, в сборнике есть пересказ, а не `fallback_item`.

## Связанное

- [P253](P253-lenta-khaba-i-chast-publikaciy-padayut-s-event-loop.md) — сторож, который это ловит.
- [P281](P281-konveyer-zval-dvizhok-iz-korutiny.md) — тот же класс в конвейере, закрыт 02.12.
- [P280](P280-dvizhok-otkaz-dialog-ne-sohranilsya.md) — отказ движка «диалог не сохранился».
- `modules/publisher/daily_digest.py`, `modules/publisher/rewriter.py`,
  `tasks/digest_tasks.py`, `utils/redis_guard.py`, `modules/minimax_capacity.py`.
