# P264 — Календарь публикационных слотов размазан по 17 местам: нужен общий модуль

> Запись `P264` реестра [PENDING_FOLLOWUPS](../PENDING_FOLLOWUPS.md). Индекс грепается, запись читается целиком, реестр целиком не читается никогда ([D-097](../../AGENTS.md)).

**Статус:** ⏱ 2026-11-29 · snooze 0 · fresh · **заведено 29.11 (обкатка системы мозга, разбор [docs/experts/2026-11-29-svet-a-publikacii.md](../experts/2026-11-29-svet-a-publikacii.md))**

## Суть

Находка роли «эффективность и дублям» на обкатке совета 29.11: правила
публикационных слотов написаны **в пяти-шести местах каждый**, и в одном ответе
`/pipeline` живут **две разные «занятости»**, посчитанные по разным данным.
Пока это так, любая правка расписания или очереди разъезжается молча — а ночь
28.11→29.11 как раз и разъехалась: сводка съела 10,2 из 14,7 слот-часа, и
никто этого не видел, потому что **считать слоты было нечем**.

Рекомендация роли: **общий модуль «календаря публикационных слотов»**
(кандидат — `modules/scheduler/`, куда реестр уже отводит место), которому
 принадлежат четыре вещи:

1. разведение регионов по слотам;
2. формула `expires`;
3. выбор очереди;
4. чтение занятости (кто сколько занял).

## Дубли (со ссылками)

**А. «Развести регионы по слотам/окну» — 5 мест**

1. `config/runtime.py:589-601` (`get_digest_region_spread_seconds`) и
   `:640-654` (`get_wave_region_spread_seconds`) — тело идентично, различается
   только env-ключ; дефолт у обоих 3000.
2. `tasks/parsing_scheduler_tasks.py:1327-1334` (`_wave_region_spread_seconds`) —
   третья обёртка со своим `try/except`; у сводки её нет (`tasks/digest_tasks.py:108`
   зовёт runtime напрямую).
3. Формула слота — дословно дважды: `tasks/digest_tasks.py:126-129` и
   `tasks/parsing_scheduler_tasks.py:1301-1304`
   (`int(round(index * spread / float(total - 1)))`).
4. `scripts/stand_night_cut.py` — жёсткая копия дефолта `3000`; **исправлено
   29.11** (читается из env), но остальные копии живы.
5. `modules/scheduler/smart_scheduler.py:339-370` (`find_next_available_slot`) и
   `:372-390` (`get_publication_calendar`) — «слоты/календарь», но по вовлечённости
   контента; `find_next_available_slot` — мёртвый код
   (`scripts/deadcode_known.txt:125`).

**Б. «Посчитать, сколько слотов занято» — 5-6 мест, разные данные**

6. `modules/task_timings.py` — прибор поимённых длительностей (Redis, 60 последних
   прогонов, TTL 14 дней) + сигналы `tasks/celery_app.py:367-393`.
7. `modules/pipeline_map.py:446-476` `periodic_table` и `:479-489`
   `periodic_totals` — по прибору.
8. `web/api/pipeline.py:218` — **вторая, независимая** оценка занятости:
   `sum(parsing_stats.seconds)/days/3600`, по БД. В одном ответе `/pipeline` живут
   две разные «занятости».
9. Глубина очередей — три места со своими списками: `web/api/pipeline.py:154`
   (только `celery`, зашито строкой), `scripts/local_status.py:46-47` (6 очередей),
   `scripts/stand_night_cut.py` (4). `wave`/`digest` в карте `/pipeline` не видны.
10. `modules/wave_lock.py:123-129` (`snapshot` — кто держит районные слоты).
11. `modules/minimax_capacity.py` — третий «учёт слотов», для движка (Redis-слот
    CLI), не для публикации.
12. **Метрик занятости слотов в `monitoring/` нет вообще** — в Prometheus эта ночь
    не видна.

**В. «Разделить очереди/пулы» — 3 места**

13. `config/runtime.py:550-570` (`get_wave_queue`) и `:573-586`
    (`get_digest_queue`) — две почти одинаковые функции.
14. Маршрутизация в двух местах: `config/celery_config.py:167-172` (`task_routes`)
    **и** явный `queue=` в `apply_async` (`tasks/parsing_scheduler_tasks.py:1315`,
    `tasks/digest_tasks.py:140`). Для сводки маршрута в `task_routes` нет вовсе.
    Сторож от расхождения один: `tests/test_tasks/test_celery_slot_routing.py:61-71`.
15. Списки очередей в обслуживающих местах: `infra/windows/start-wave-worker.ps1:31`,
    `infra/windows/start-worker.ps1`, `scripts/local_status.py:46-47`,
    `scripts/stand_night_cut.py`, `web/api/pipeline.py:154`.

**Г. «Учёт времени задач» — 2 независимых источника**

16. `modules/task_timings.py` — поимённые длительности (Redis), пригодны для
    ночного бюджета.
17. `parsing_stats` в БД — средняя длительность волны (`modules/pipeline_map.py:290`,
    `web/api/pipeline.py:218`) — агрегирована по волне, для бюджета слотов не годится.

## Что уже сделано «строкой env», а что требует кода

**Env, без кода:** `DAILY_DIGEST_PHOTO_THROTTLE` (`config/runtime.py:604-637`),
`DAILY_DIGEST_PHOTOS` (`tasks/digest_tasks.py:174-181`),
`DAILY_DIGEST_REGION_SPREAD_SECONDS`, `CLASSIFIER_WAVE_REGION_SPREAD_SECONDS`,
`SETKA_WAVE_QUEUE` / `SETKA_DIGEST_QUEUE` (откат одной строкой — ADR-0022),
`WAVE_LOCK_*`, `TASK_TIMINGS_ENABLED`. На стенде **ни один слотовый ключ не
задан** (`config/local-stand.env`) — действуют дефолты: `wave`, `digest`,
3000/3000, `wait`.

**Требует кода/конфига/операций:** разведение слотов сводки и волн по разным
юнитам (регистрация задач + тесты `tests/test_infra/test_stand_unit_stop.py`);
сроки задач — они константы в коде, а не env (`expires=countdown+3600`,
`DIGEST_TASK_EXPIRES_SEC = 4*3600`, `expires: 1800` у ленты); метрики занятости
в `monitoring/`; общий модуль календаря слотов.

## Границы

- `config/runtime.py` — файл-энциклопедия env: общий модуль не должен размазывать
  читаемые откатные ключи (ADR-0022).
- `config/celery_config.py` + beat-расписание — смена имени очереди/юнита задевает
  `tests/test_tasks/test_celery_slot_routing.py` и `tests/test_infra/test_stand_unit_stop.py`
  (юниты различаются по `--queues`).
- `modules/publisher/photo_processing.py` — `_throttle_until` глобален **на
  процесс**: смена режима меняет вид сборников (продукт) и поведение всех, кто
  грузит фото в этом процессе.
- `modules/wave_lock.py` — общий календарь нельзя скрещивать с районным замком
  так, чтобы волны и сводка начали ждать друг друга (риск нового класса отказа
  вместо лечения старого).
- `modules/minimax_capacity.py` — готовый образец регулятора ёмкости: общий
  модуль должен использовать его приём, а не завести третий способ «занять слот».
- `modules/task_timings.py` — прибор держит 60 последних прогонов и протухает за
  14 дней: бюджет надо считать по среднему/максу, а не по «последнему».
- `tasks/digest_tasks.py:120-122` — день закреплён в задании в момент постановки
  веера: сдвиг окна меняет семантику «сборника за вчера» для хвоста после
  полуночи.
- Наблюдаемость — три места читают очереди по своим спискам: новая очередь
  без их правки станет невидимой.

## Связанное

- [P253](P253-lenta-khaba-i-chast-publikaciy-padayut-s-event-loop.md) — ночь
  переполнена: сводка съедает места публикации, волны истекают по сроку.
- [P234](P234-vecherniy-sbornik-derzhit-slot-4-chasa.md) — сон на троттлинге фото
  внутри задачи сводки (74 % её времени).
- [ADR-0022](../adr/0022-publikacionnye-sloty-v-ocheredi-wave.md) — публикационные
  слоты в очереди `wave`; откат одной строкой.
- [ADR-0020](../adr/0020-ochered-volny-i-periodika.md) — разделение очередей.
- [docs/experts/2026-11-29-svet-a-publikacii.md](../experts/2026-11-29-svet-a-publikacii.md) —
  разбор обкатки, где находка и сделана.
