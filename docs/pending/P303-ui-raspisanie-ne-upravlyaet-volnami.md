# P303 — UI «Расписание» не управляет волнами: `publish_schedules` не читает ни один таск

**Статус:** открыто 2026-12-27.

## Симптом

Страница `/schedule` читает и пишет таблицу `publish_schedules` (126 строк), но фактическое
расписание волн — статический `app.conf.beat_schedule` в `tasks/celery_app.py`. Ни один
воркер не читает `publish_schedules`, поэтому правки в UI не меняют выходы постов.

## Где смотреть

- `web/api/schedule_management.py` — API таблицы.
- `web/templates/schedule.html` — страница.
- `tasks/celery_app.py` — фактический `beat_schedule`.
- `/pipeline` (`web/api/pipeline.py`) — показывает живое `app.conf.beat_schedule`.

## Что сделать

1. Либо подключить `publish_schedules` к планировщику (динамический beat), либо
2. Переделать `/schedule` в read-only просмотр фактического beat-расписания и убрать ложную
   редактируемость; таблицу `publish_schedules` пометить legacy/удалить.

## Правило

UI, который пишет в таблицу, не читаемую исполнителем, — это не управление, а самообман.
