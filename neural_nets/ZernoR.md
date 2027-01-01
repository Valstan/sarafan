# ZernoR — рейтинговая микросеть (эксперимент)

**Версия:** 0.1.0 · **Статус:** experimental · **Формат модели:** `zerne-rating/2`

## Назначение

Экспериментальная оценка поста по признакам (views, likes, comments, reposts, age, media, text_len, engagement_rate); в боевой контур не введена (P300).

## Модель и версия

- файл: `classifier_run/zerne/rating.json` (476 Б, sha256 `5c683a66c7f7de9e22485d36a837f9d3d5a175ec5875d3650116f81f753c3729`);
- исходники: `modules/classifier/zerne/rating.py`, `net.py`, `scripts/zerne_rating_train.py`, `tests/test_classifier/test_zerne.py`.

## Обучение

Команда: `.\venv\Scripts\python.exe scripts\zerne_rating_train.py`. Holdout Spearman 0,6925 против baseline 0,3705, bucket accuracy 46,4 %; признаки включают те же метрики, что и цель — не предсказатель будущего рейтинга.

## Развёртывание

Не развёрнута в контуре; эксперимент (P300). Запуск только вручную/скриптом.

## Обновление и версии

После правок `rating.py`/`scripts/zerne_rating_train.py` — `neural_catalog.py bump zernor ...` + `hash`; при вводе в контур — статус `prod` и отдельный ADR/разбор.

## Ограничения

В контур не введена; признаки пересекаются с целью; для будущего рейтинга нужны признаки, известные до публикации.
