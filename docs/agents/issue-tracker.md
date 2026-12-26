# Issue tracker: КАРМАН + docs/PENDING_FOLLOWUPS

> Конфигурация для навыков Matt Pocock. Канонические правила проекта — `AGENTS.md`; порядок приёма заданий — `docs/INTAKE.md`. Этот файл описывает только, где искать и куда писать задачи.

## Where tasks live

- **Промты владельца — раздел КАРМАНА «SARAFAN»** (шаг 0.7 стартовой процедуры): `scripts/prompts_fetch.py`. План рядом с промтом — задание, а не готовое решение: сверять с кодом и уточнять у себя.
- **Другие источники заданий** — письма brain_matrica (mailbox + GitHub API), замечание владельца в сессии, записи `P<NNN>` в `docs/pending/` (см. `docs/INTAKE.md` §1).
- **Внутренний backlog** — `docs/PENDING_FOLLOWUPS.md` (индекс) и `docs/pending/<id>-<slug>.md` (тела записей). Закрытые записи — `docs/pending/CLOSED.md`.
- **GitHub Issues не используются как трекер.** Не создавать их без отдельного решения владельца.
- **PR как поверхность запросов: нет.**

## When a skill says

- **publish to the issue tracker** — добавить пункт в `docs/PENDING_FOLLOWUPS.md` и создать `docs/pending/<id>-<slug>.md` по правилам `AGENTS.md`. Если задача пришла промтом владельца — работать через раздел КАРМАНА `SARAFAN`/`scripts/prompts_fetch.py`, а не выдумывать GitHub issue.
- **fetch the relevant ticket** — прочитать промт КАРМАНА по id или файл в `docs/pending/`, который назвал пользователь.
- **apply a triage label** — сопоставление ролей и меток смотри в `docs/agents/triage-labels.md`; в КАРМАНЕ/PENDING используй статусы из `docs/PENDING_FOLLOWUPS.md`, не создавай GitHub-метки.

## Wayfinding

Карта усилия — запись в `docs/PENDING_FOLLOWUPS.md` с телом в `docs/pending/<id>-<slug>.md`; дочерние тикеты — отдельные файлы в `docs/pending/`, связанные ссылками. Если владелец ведёт усилие через КАРМАН, картой служит промт раздела КАРМАНА.
