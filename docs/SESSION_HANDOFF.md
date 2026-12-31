# Session Handoff

> Sticky-note для непрерывности между сессиями разработки SETKA. Перезаписывается через [`/close_session`](../.claude/commands/close_session.md) — историю смотри через `git log --follow -- docs/SESSION_HANDOFF.md`.

**Status:** ACTIVE
**Updated:** 2027-01-01
**Branch:** `main`
**Last release in prod:** `bced3d5` — ZernoDC (Discovery-категоризация), выкачен 01.01 00:40 (модель `classifier_run/zerne/discovery.zrn`, `DISCOVERY_ENGINE=zerne`, воркер перезапущен, health `healthy`); до этого `7e55562` — P306, воркер `ads` (31.12 19:09).

---

## Текущая нитка

**ЗЕРНО: ZernoSP — движок сортировки, ZernoDC — категоризация сообществ.** Владелец 31.12: «надо всю сортировку уже можно переключить на ЗерноСП… если я вношу правки, то при наличии какого-то количества правок владельца доучивать нейросеть»; 31.12 выбрана Discovery-категоризация для следующей микросети.

- **ZernoSP** — вся сортировка постов (`ZERNE_ENGINE_ENABLED=1`, ADR-0038): волны (`prepublish`) и `classify_pending_posts` пишут `source=zerne`; фильтр уверенного `delete` 0.95; выборочная проверка `sort=zerne_check`; чистка меток (`sort=cleaning`, очередь 2000); недельное переобучение — 03.01.2027 04:50; внеплановое — после 100 правок (`zerne_retrain_watch`, beat :03/:33). Активная модель — 31.12 01:53, holdout 20–27.12: действие 84,7 %, тема 73,6 %.
- **ZernoDC** (PR #1488, `bced3d5`) — локальная softmax-модель категории сообщества (`modules/classifier/zerne/discovery.py`, формат `zernodc/1`, 17 категорий включая `union`, 2^17 корзин, калибровка уверенности по отрыву). Модель 1,25 МБ; holdout 622: 69,1 %; верхние 20 % по отрыву — 98,4 %. `DISCOVERY_ENGINE=zerne` включён 01.01 00:40; порог `changed_category` — `ZERNE_DISCOVERY_DRIFT_THRESHOLD=90`; `is_info_page` не предсказывается. 01.01 02:03 заполнены все **762** кандидата без `ai_category` (685 с постами VK, 77 без; статусы не менялись; уверенность: <50 — 352, 50–70 — 287, 70–90 — 87, 90+ — 36).
- **ZernoR** — рейтинговая сеть: holdout Spearman 0,6925 против baseline 0,3705, bucket accuracy 46,4 %; в контур не введена (P300); признаки включают те же метрики, что и цель — не предсказатель будущего рейтинга.
- **P306 закрыт** (PR #1484): `scan_inbound_dm_ads` вынесен в очередь/воркер `ads`; воркер `setka-celery-worker-ads` работает с 31.12 19:09.
- **Мёртвые движки** (MiniMax-пул исчерпан, DeepSeek 402): переписывание постов (fail-open — исходный текст), `daily_digest` (механический фолбэк), LLM-стадия конвейера сайтов (157 failed ждут вердикта), судья рекламных заявок `ad_cabinet` (→ алгоритм), AI-черновики ответов (DeepSeek). `AD_NETWORK_ENGINE=algo` работает. Discovery-категоризация уже на ZernoDC.
- **P307** (новый, 🟡): `local_status.py --json` — `posts_without_verdict` падает на `a.created_at` (в `collected_post_audit` такой колонки нет); остальные поля среза работают.

## Следующий шаг

1. Наблюдать ZernoDC в ночном recheck 04:00: `health_status`/`changed_category`/`suggested_category` (порог 90), отчёт `discovery-recheck-nightly`; при необходимости поправить порог.
2. Оператору — выборочно проверить заполненных кандидатов (у многих confidence <50); правки — через UI/`ai_category`.
3. Наблюдать ZernoSP: `source=zerne`, очередь чистки (`/classifier` → «чистка меток»), фильтр 0.95; цель 90 % на всей выборке (сейчас 84,7 % на holdout 20–27.12); недельное переобучение 03.01 04:50 (`logs/zerne_retrain_status.json`).
4. Наблюдать адаптивный пилот P304 (слоты 07:40…18:40).
5. Блокер: пул MiniMax пуст (P295/P296) — переписывание/Discovery-LLM ждут; решить судьбу оставшихся мёртвых узлов (rewriter/конвейер/судья заявок).
6. Починить P307 (`scripts/local_status.py` → `a.collected_at`/`published_at` + тест).

## Контекст

- **Знание:** `docs/ZERNO.md` — карточка ЗЕРНО (ZernoSP, ZernoDC, ZernoR; §12 — ZernoDC; §9 — происхождение идей); письма в Мозг `mailbox/to-brain/2026-12-31-zerne-knowledge-base.md` и `2026-12-31-zerne-provenance.md`.
- **План:** нет активного плана; решения — P300, ADR-0034…0038, PR #1488.
- **Связанные коммиты сессии:** `bced3d5` (#1488 — ZernoDC), `bd6fd8b` (#1489 — handoff), `fed32bd` (#1487 — происхождение идей), `27b0c0d` (#1486 — карточка ЗЕРНО), `69218a5` (#1485 — P306 закрыт), `7e55562` (#1484 — воркер `ads`), `342e094` (#1483 — ответ Мозгу про TokenHarbor).
- **Прод:** локальная машина владельца; `setka`, `setka-postgres`, `setka-redis`, `setka-public-tunnel`, `setka-celery-beat`, `setka-celery-worker`, `setka-celery-worker-wave`, `setka-celery-worker-ads`, `setka-vk-bot`, `setka-radar-intake` — Running; `setka-watchdog` — Ready; `/api/health/full` — 200 `healthy`; `DISCOVERY_ENGINE=zerne`; модель ZernoDC на месте.
- **Тесты:** полный `pytest tests/ -q` — 5973 passed, 37 skipped, 1 known local fail (`test_daemon_local_mode_runs_command_without_ssh`, WSL), 335 с; CI `test (3.12)` зелёный; pre-commit зелёный.
- **Открытых PR:** нет.

## Failed approaches (этой нитки)

- **Онлайн-обучение линейных голов на каждом вердикте шагом 0.1 без L2** — модель ушла 84,7 % → 81,9 % на одном holdout (переобучение на свежий поток). Теперь только на ошибке, шаг 0.01 (ADR-0035).
- **Сравнение новой `accuracy_all` со старой сохранённой статистикой** — окна holdout разные. Теперь `--compare-model` на том же holdout.
- **`stop-unit.ps1 -TaskName setka` из обычной сессии** — Access denied; нужен повышенный PowerShell.
- **Сдвиг порога классов ZernoSP** для баланса publish/delete — прироста не дал, отброшен.
- **Оставлять Redis-ключ брони после исключения `apply_async`** — следующий тик видел `already_dispatched` без волны; теперь ключ снимается (P306).
- **ZernoDC: доверять softmax-уверенности** — модель переуверена (0.9+ на 610/622 при точности ~74 %); теперь калибровка по отрыву `top1−top2`.
- **ZernoDC: заполнять старых кандидатов без постов** — 470/762 получили confidence <50; сначала добирать последние посты VK (сделано в фоновом прогоне 01.01).

## Открытые вопросы для пользователя

1. ZernoSP: принять 84,7 % как текущий уровень и как двигаться к 90 % (чистка меток / ансамбль / word2vec)?
2. Фильтр: порог 0.95 оставить или ужесточить до 0.97; включать ли его в вечернюю сводку?
3. Пул MiniMax (P295/P296) — нужны действия владельца.
4. Адаптивный пилот P304 — расширять/откатить?
5. ZernoDC: порог дрейфа 90 и порог переобучения 100 правок — оставлять? Заполненных кандидатов проверять выборочно?

## Не забыть (low-priority)

- **P307** — `local_status.py` бэклог постов без вердикта; **P304** — адаптивный пилот; **P303** — `/schedule` не управляет волнами; **P305** — единый список тем; **P300** — ЗЕРНО/решения; **P214** — медиа в вечерней сводке; **P297/P298** — рекламная сеть; **P249/P294** — туннель витрины/DNS; **P214**.
- **P306** — закрыт; **P286** — токен раздела КАРМАНА всё ещё не читается (`prompts_fetch` падает).

---

> Если читаешь это в начале новой сессии — обнови через `/close_session` в конце. **Не аккумулируй history тут** — она в `git log --follow -- docs/SESSION_HANDOFF.md`.
