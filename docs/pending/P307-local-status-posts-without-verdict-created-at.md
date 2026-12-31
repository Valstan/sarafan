# P307 — local_status.py: бэклог постов без вердикта падает на несуществующей `a.created_at`

**Статус:** 🟡 открыто 2027-01-01, найдено при `/start` 31.12.2026.

## Что произошло

`scripts/local_status.py --json` в блоке `posts_without_verdict` выполняет запрос с условием
`a.created_at > now() at time zone 'utc' - interval '3 days'` по `collected_post_audit a`.
В таблице `collected_post_audit` колонки `created_at` нет (есть `collected_at`, `published_at`),
поэтому PostgreSQL отдаёт `ProgrammingError: column a.created_at does not exist`;
поле `posts_without_verdict` в срезе отсутствует (в JSON — `posts_without_verdict_error`),
остальные поля считаются.

## Что сделать

- Использовать существующую колонку времени сбора (`a.collected_at`) или согласованное окно
  по `published_at`; проверить смысл окна «3 суток».
- Добавить тест на запрос/прогресс (или smoke на `--json` без `posts_without_verdict_error`).
- Прогнать `scripts/local_status.py --json` на стенде и убедиться, что поле считается.
