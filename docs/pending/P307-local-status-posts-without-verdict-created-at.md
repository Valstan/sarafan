# P307 — local_status.py: бэклог постов без вердикта падает на несуществующей `a.created_at`

**Статус:** 🟡 открыто 2027-01-01, найдено при `/start` 31.12.2026 · ⏱ 2027-01-01 · snooze 0 · parked — ждёт решения владельца: заводить ли `scripts/local_status.py` в git.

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

## Состояние на 01.01.2027

- **Файл вне git.** `scripts/local_status.py` стоит в `.gitignore` (строки 145–149) с комментарием, что включать ли его в репо — решение владельца. Поэтому правка не может уехать PR-ом, а тест на неё не может попасть в CI без этого решения.
- **Локальная правка применена** (рабочая копия стенда, не git): `a.created_at` → `a.collected_at`, запрос вынесен в `POSTS_WITHOUT_VERDICT_SQL`.
- **Проверено:** `local_status.py --json` → `posts_without_verdict=5808`, `posts_without_verdict_error` отсутствует.
- **Чтобы закрыть в репо:** снять `scripts/local_status.py` со строки `.gitignore` (145–149) и закоммитить скрипт + тест `tests/test_scripts/test_local_status.py` (запрос использует `collected_at`, а не `created_at`) + разбор; либо владелец решает оставить пробу локальной — тогда P307 закрывается как «локально исправлено».
