# Разбор задания: вся сортировка на ZernoSP — движок, выборочная проверка, дообучение (2026-12-31)

**Промт:** владелец 31.12.2026 (после чистки меток): «я все время соглашаюсь с
мнением нейронки ЗерноСП в тех вердиктах где ее мнение расходится с мнением
старой нейросети или сортировщика, поэтому думаю надо всю сортировку уже можно
переключить на ЗерноСП, она фильтрует правильно. Ну обучение всетаки оставить,
давать владельцу выборочно проверять вердикты постов которые сортирует ЗерноСП
чтобы удостоверяться что она правильно фильтрует, а если я вношу правки то при
наличии какого то количества правок владельца доучивать нейросеть.»
**Маршрут:** сложная задача (меняет движок классификатора, контракт вердиктов и
обучение): координатор → разведчик → совет → программист → критик → тестер →
приёмка.

## Разбор (координатор)

- **Суть:** перевести сортировку постов с большой нейросети (MiniMax) на
  локальную ZernoSP; сохранить обучение, дать владельцу выборочно проверять
  вердикты ZernoSP и переобучать сеть после накопления правок.
- **Что должно измениться:**
  * волна (`prepublish`) и фоновая классификация (`classify_pending_posts`)
    выносят вердикт ZernoSP (действие + тема) при `ZERNE_ENGINE_ENABLED=1`;
  * вердикты пишутся с `source="zerne"` и не дообучают сеть на себе;
  * в ленте `/classifier` — режим «проверка ZernoSP»: неуверенные + случайная
    выборка;
  * внеплановое переобучение после 100 правок владельца (с кулдауном);
  * недельное переобучение и онлайн-хук остаются.
- **Критерии приёмки (из промта):** сортировка идёт через ZernoSP; владелец
  видит выборочную выборку её вердиктов; правки владельца накапливаются и
  запускают дообучение при пороге 100.
- **Границы:** `modules/classifier/zerne/engine.py`,
  `modules/classifier/zerne/retrain.py`, `modules/classifier/prepublish.py`,
  `modules/classifier/service.py`, `tasks/celery_app.py`,
  `web/api/classifier_review.py`, `web/templates/classifier.html`, тесты,
  ADR-0038, линза, P300.
- **Что НЕ делаем:** не меняем схему БД; не отключаем enforce/selection; не
  удаляем старые вердикты; не трогаем публикацию и фильтр ZernoSP.
- **Риски:** тема ZernoSP слабее большой модели (73,6 % на holdout) —
  компенсируется выборочной проверкой и правками; модель обучена до 27.12 —
  первое переобучение по правкам или в недельный слот; откат —
  `ZERNE_ENGINE_ENABLED=0`.

## Что уже знаем по теме (опыт проекта)

* ADR-0034/0035/0036/0037 — ZernoSP, онлайн-обучение, фильтр, чистка меток.
* P300 — история режимов ввода; P295/P296 — пул MiniMax пуст с 27.12.
* `record_verdicts` учит ZernoSP только на `source="headless"` — свои вердикты
  в обучение не идут.

## Факты (разведчик)

* [разведчик] Волна: `tasks/parsing_scheduler_tasks.py` → `prepublish_candidates`
  → `headless.classify_posts`; `enforce`/`selection` читают
  `content_classifications` без фильтра по `source`.
* [разведчик] `ContentClassification.lip` уникален глобально; повторный вердикт
  по lip не пишется (`skipped_existing`).
* [разведчик] `ZernoSP.assess` возвращает действие, тему, уверенность; для
  delete/hold тема — «мусор». Классы действия: publish/delete/hold; темы — 9
  канонических. Контекст: район, сообщество (owner из lip), lip.
* [разведчик] Лента: `service.review_feed` + API `sort` + переключатели в
  `web/templates/classifier.html`; `classify_pending_posts` — beat раз в час,
  гейт `CLASSIFIER_HEADLESS_ENABLED` (по умолчанию выкл).
* [разведчик] Переобучение: `retrain_zerne` (недельное, вс 04:50), заменяет
  модель только без регрессии на holdout; `model.stats["retrained_at"]` пишется
  при успехе; в текущей модели его нет.

## Совет

* [нужность] Нужно: большая модель стоит (пул пуст), а ZernoSP уже работает и
  владелец с ней соглашается; переключение возвращает сортировку в строй.
* [эффективность] Переиспользуем существующие пути: вердикты пишутся тем же
  `record_verdicts` (source=zerne), enforce/selection не трогаем; новый код —
  только движок и сторож переобучения; проверка — тот же `review_feed`.
* [антропогенез] В ленте — один переключатель «проверка ZernoSP»; неуверенные
  сверху, остальное случайно, чтобы владелец видел и сомнения, и уверенные
  решения.
* Решение совета: `ZERNE_ENGINE_ENABLED=1` → ZernoSP-движок (действие+тема,
  source=zerne, fail-open, без самообучения); выборочная проверка
  `sort=zerne_check` (неуверенные <0.8 + случайная выборка); порог 100 правок
  → `zerne_retrain_watch` → `retrain_zerne`, кулдаун 6 ч; недельное и онлайн
  обучение остаются.

## Стоимость совета

Роли: разведка + три роли совета в одной сессии. Время: ~15 минут. Аккаунты
движка: не занимались (решения на локальной модели).

## План

1. `modules/classifier/zerne/engine.py`: гейт, `verdicts_from_net`,
   `classify_posts` в форме `headless`.
2. `prepublish.py`: при гейте — ZernoSP вместо headless, `source="zerne"`.
3. `tasks/celery_app.py`: `classify_pending_posts` через ZernoSP при гейте;
   таска `zerne_retrain_watch` + beat :03/:33; `mark_retrained` при успехе
   `retrain_zerne`.
4. `modules/classifier/zerne/retrain.py`: состояние, подсчёт правок, кулдаун.
5. `service.review_feed(sort="zerne_check")` + API + переключатель в шаблоне.
6. Тесты: движок, prepublish, сторож, лента; полный прогон; pre-commit; CI.
7. ADR-0038, P300, линза, разбор.

## Что сделал программист

- `modules/classifier/zerne/engine.py` — новый движок ZernoSP.
- `modules/classifier/zerne/retrain.py` — сторож дообучения по правкам.
- `modules/classifier/prepublish.py` — ветка ZernoSP при гейте.
- `tasks/celery_app.py` — `classify_pending_posts` через ZernoSP,
  `zerne_retrain_watch`, beat, `mark_retrained` в `retrain_zerne`.
- `modules/classifier/service.py` — `sort="zerne_check"` (неуверенные + случайная
  выборка).
- `web/api/classifier_review.py`, `web/templates/classifier.html` — переключатель
  «проверка ZernoSP».
- Тесты: `test_zerne_engine.py` (6), `test_zerne_retrain.py` (5),
  `test_prepublish.py` (+1), `test_service.py` (+1).
- `docs/adr/0038-zerne-global-sort.md`, P300, линза, этот разбор.

**Догон после первого выката:** порог `CLASSIFIER_PREPUBLISH_MIN_CANDIDATES`
оставлял мелкие волны без вердикта (в smoke-волне 3 кандидата < 5). Порог —
про стоимость вызова большой модели, у локальной ZernoSP его нет: в режиме
ZernoSP порог не действует, добавлен тест
`test_zerne_engine_ignores_min_candidates_floor`.

## Вердикт критика

* По коду: [критик] гейт выключен по умолчанию — поведение без env не
  меняется; ZernoSP-вердикты не дообучают сеть на себе; fail-open при
  отсутствии модели; enforce/selection читают вердикты без source-фильтра;
  откат — env-флагом. **Блокеров нет.**
* По плану: план выполнен.

## Стенд (тестер)

| Проверка | Результат | Примечание |
|---|---|---|
| `pytest` целевых тестов классификатора | **137 passed** | движок, сторож, prepublish, service, API, фильтр, чистка, selection, enforce |
| `pytest tests/test_classifier/test_prepublish.py tests/test_classifier/test_zerne_engine.py -q` | **31 passed** | после снятия порога min_candidates в режиме ZernoSP |
| Полный `pytest tests/ -q` | **5963 passed, 37 skipped, 1 known local fail** | падение — WSL `test_daemon_local_mode_runs_command_without_ssh`, не связано с правкой |
| Живой стенд после выката | **31.12 14:35–14:43**: воркеры/beat/веб перезапущены, `ZERNE_ENGINE_ENABLED=1`, health 200 `healthy`, smoke OK; первый вердикт `source=zerne` (publish, «кругозор», 56 %); `/api/classifier-review/feed?sort=zerne_check` — 200; `zerne_retrain_watch` в beat, состояние инициализировано (порог 100) | выкатка `2d14954` |

## Приёмка

-- PR: #1480 · гейт: pre-commit / pytest (5963 passed, 37 skipped, 1 known local fail — WSL) / CI
  `test (3.12)`.
- Что ушло в опыт проекта: ADR-0038, P300, линза.
- Решение, которое осталось за человеком: включение `ZERNE_ENGINE_ENABLED=1` на
  боевой машине (выкатка) и дальнейшая настройка порогов.
