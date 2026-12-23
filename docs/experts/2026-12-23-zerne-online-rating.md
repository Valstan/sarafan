# Разбор задания: ЗЕРНО — онлайн-обучение на вердиктах MiniMax и рейтинг по всем метрикам ВК (2026-12-23)

**Промт:** владелец: «надо сделать параллельно чтобы наша нейросеть "Зерно" обучалась на этих выборках вердиктах новых которые обрабатывает нейросеть минимакса на новых. Проводить оценку работы Зерна и дорабатывать ее чтобы ее точность и скорость обработки была еще выше. Ну или по крайней мере чтобы совпадала с вердиктами нейросети минимакса. Ну и рейтинговую нейросеть доделать, переделать, доработать. И чо она там только по просмотрам оценивает? надо комплексно чтобы умела рейтинг классифицировать на основе просмотров, лайков, репостов и количества комментариев, и какие там еще есть у постов в ВК критерии "успеха".»
**Маршрут:** простая задача (координатор → программист → критик → тестер).

## Разбор (координатор)

Две связанные задачи:

1. **ЗЕРНО должно учиться на новых вердиктах MiniMax, а не только на правках
   оператора.** До этого `hook.learn_from_reaction` вызывался только из
   `set_reaction` (оператор), а модель в `classifier_run/zerne/model.zrn` на
   боевой машине отсутствовала — то есть онлайн-обучение фактически не шло.
   Новые вердикты приходят через `service.record_verdicts(source="headless")`
   (headless-классификатор MiniMax). Нужно после commit передавать их в ЗЕРНО
   пачкой (не по одному посту: save/prune на каждый вызов — дорого), не
   блокируя запись вердикта и не роняя её ошибками сети.
2. **Рейтинговая сеть.** `RatingFeatures` видел только `views`, возраст, медиа
   и длину текста, а цель — только `likes + 2*comments + 3*reposts`. Нужно
   переделать её на комплексный успех по всем доступным метрикам ВК:
   просмотры, лайки, комментарии, репосты, плюс возраст/медиа/длина и
   производная вовлечённость (ER на 1000 просмотров). Цель —
   `post_rating(views, likes, comments, reposts, alpha=0.25)` (действующая
   формула проекта), классы успеха — квартили обучающей выборки.

## План

1. `modules/classifier/zerne/hook.py`: `online_enabled()` (переменная
   `ZERNE_ONLINE_LEARN_ENABLED`, по умолчанию 1) и батчевый
   `learn_from_verdicts(samples, weight=1)` — загрузка модели, наблюдение
   action/theme, prune, atomic save; `_LEARN_LOCK` для сериализации.
2. `modules/classifier/service.py`: в `record_verdicts` после commit при
   `source=="headless"` — `await asyncio.to_thread(zerne_hook.learn_from_verdicts,
   samples)`; ошибки только логируются. В `tests/conftest.py` — тестовый
   выключатель `ZERNE_ONLINE_LEARN_ENABLED=0`, чтобы тесты не меняли боевую
   модель.
3. `scripts/zerne_train.py`: `--margin` (по умолчанию 6.0) — поднят запас
   между створками; `margin` пишется в отчёт. Полный retrain остаётся ручным
   (модель в `classifier_run/zerne/model.zrn`), онлайн-дообучение идёт от
   `record_verdicts`.
4. `modules/classifier/zerne/rating.py`: `RatingFeatures` + `likes/comments/
   reposts` и `engagement_rate`; `success_score`/`success_bucket` (квартили);
   `RatingNet` хранит `cutoffs`, формат `zerne-rating/2`, `classify()`.
5. `scripts/zerne_rating_train.py`: метрики ВК в признаки; цель — композитный
   успех; квартильные `cutoffs`; `--epochs` (по умолчанию 3); оценка
   Spearman и `bucket_accuracy_net` против baseline «только просмотры».
6. Тесты: онлайн-хук (батч, выключатель), сервис (headless → хук), рейтинг
   (все метрики, success bucket, round-trip cutoffs).

## Что сделал программист

- `modules/classifier/zerne/hook.py`: `learn_from_verdicts` (батч, вес 1,
  `_LEARN_LOCK`), `online_enabled`; использует `_counts`.
- `modules/classifier/service.py`: `learn_samples` только для
  `source="headless"`; `asyncio.to_thread` после commit; fail-soft.
- `tests/conftest.py`: `ZERNE_ONLINE_LEARN_ENABLED=0` по умолчанию в тестах.
- `modules/classifier/zerne/rating.py`: новые признаки (views, likes, comments,
  reposts, age, media, text_len, engagement_rate), `success_score` =
  `post_rating(alpha=0.25)`, `success_bucket` по квартилям, `RatingNet.cutoffs`,
  `classify`, формат 2.
- `scripts/zerne_train.py`: `--margin` (default 6.0); модель пересобрана на
  живом корпусе (29 632 вердикта), сохранена в `classifier_run/zerne/model.zrn`.
- `scripts/zerne_rating_train.py`: признаки ВК, композитный успех, `--epochs`
  (3), отчёт с baseline; модель сохранена в `classifier_run/zerne/rating.json`.
- `tests/test_classifier/test_zerne.py` и `test_service.py`: +5 тестов.

## Вердикт критика

[критик] Обе задачи решены в одном PR: онлайн-дообучение вызывается из точки
записи новых вердиктов (не из UI оператора), батчем и в отдельном потоке,
ошибки сети не ломают запись. Рейтинг теперь действительно использует все
доступные метрики ВК и оценивает комплексный успех, а не только просмотры.

Замечания до приёмки:
1. Онлайн-хук не должен стрелять при отсутствии модели — `load_cached` → None,
   это no-op; тесты не должны менять боевую модель — добавлен выключатель в
   `tests/conftest.py`.
2. `learn_from_verdicts` использует `_counts` (не импортированный `grains`),
   иначе падал NameError — исправлено и покрыто тестом.
3. `RatingNet` старый формат несовместим по раскладке признаков — формат
   поднят до `zerne-rating/2`, `cutoffs` сохраняются.
4. Точность ЗЕРНО поднята ценой покрытия: было 78.3% при 35.5% решаемых, стало
   85.4% при 19.5% (margin 6). Это честный компромисс: нерешаемые уходят
   большой модели; тема — 87.5% при 4.9% покрытия. Рейтинг: Spearman 0.6925
   против baseline только по просмотрам 0.3705; bucket accuracy 46.4% против
   случайных 25%.

## Совет

Совет не собирался — простая задача по docs/INTAKE.md §2: два модуля и два
скрипта без изменения схемы БД и внешних контрактов; маршрут координатор →
программист → критик → тестер.

## Стенд (тестер)

| Проверка | Результат |
|---|---|
| `pytest tests/test_classifier/test_zerne.py tests/test_classifier/test_service.py -q` | **77 passed** |
| `scripts/zerne_train.py --limit 30000 --margin 6.0` | OK; action acc **85.41%** при coverage 19.52%, theme acc **87.5%** при 4.89%; `ms_per_post 2.155` |
| `scripts/zerne_rating_train.py --limit 20000` | OK; holdout Spearman **0.6925** vs views baseline 0.3705; bucket accuracy **0.4644**; 476 байт |
| живой корпус | 29 632 вердикта; модель `classifier_run/zerne/model.zrn` 71 968 байт; rating.json 476 байт |

## Приёмка

- PR: #PRNUM · CI `test (3.12)` — см. гейт PR.
- `pre-commit run --all-files` — Passed; полный `pytest` — см. CI.
- После merge: перезапустить `setka-celery-worker` (там `record_verdicts` и
  онлайн-хук) и `setka-celery-worker-wave` (там переписывание/сводки); модели
  уже обучены на боевой машине.
- Ограничения: VK-поля «сохранения/скрытия/дочитывания» в `collected_post_audit`
  не собираются; используем доступные views/likes/comments/reposts + media/age/
  text_len. ЗЕРНО по-прежнему в тени; режим ввода — решение владельца (P300).
