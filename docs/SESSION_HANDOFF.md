# Session Handoff

> Sticky-note для непрерывности между сессиями разработки SETKA. Перезаписывается через [`/close_session`](../.claude/commands/close_session.md) — историю смотри через `git log --follow -- docs/SESSION_HANDOFF.md`.

**Status:** ACTIVE
**Updated:** 2027-01-01
**Branch:** `main`
**Last release in prod:** `fb65cf3` — ZernoAJ (судья рекламных заявок, assist) 01.01.2027 20:59; до этого `2df16ee` — ZernoCV (конвейер сайтов) 17:41, `eba8d55` — правило донора «Первый Малмыжский»; `4b9d867` — каталог нейросетей (docs).

---

## Текущая нитка

**ЗЕРНО: локальные нейросети вместо мёртвых LLM-узлов + каталог.** Сессия 01.01.2027: (1) правило донора «Первый Малмыжский» (только Малмыжский район) — `modules/donor_local_only.py`; (2) **ZernoCV** — локальная микросеть LLM-стадии конвейера сайтов (`CONVEYOR_ENGINE=zerne`); (3) **ZernoAJ** — локальный судья рекламных заявок `ad_cabinet` (`AD_NEURAL_ENGINE=zerne`, `AD_NEURAL_MODE=assist`); (4) каталог `neural_nets/` с версиями, карточками, гейтом `scripts/neural_nets_gate.py` и письмом Мозгу `mailbox/to-brain/2027-01-01-neural-nets-catalog.md`.

- **ZernoSP** — движок сортировки (`ZERNE_ENGINE_ENABLED=1`), активная модель после правила донора (модель 01.01, 30 982 471 Б; прежняя `model.zrn.bak`), недельное переобучение 03.01 04:50.
- **ZernoDC** — Discovery (`DISCOVERY_ENGINE=zerne`), модель 1,25 МБ.
- **ZernoCV** — `classifier_run/zerne/conveyor.zrn` (0,95 МБ), holdout 337: action 81,0 % (vmalmyzhe 85,3 %, kultura 71,6 %), section 54 %; заголовок — первая строка поста, текст исходный; P308.
- **ZernoAJ** — `classifier_run/zerne/adjudge.zrn` (0,09 МБ), holdout 176: accuracy 90,3 %, precision 47,8 %, recall 68,8 %; серая зона 21: tp 3/tn 16/fp 0/fn 2; P309.
- **Каталог:** `neural_nets/catalog.json` (5 сетей), карточки `neural_nets/*.md`, README с развёртыванием; версии — semver; `scripts/neural_catalog.py` (list/check/bump/hash/bundle); гейт — pre-commit + отдельный шаг CI. Модели в git не лежат (`classifier_run/` в `.gitignore`).
- **Мозг:** письмо о каталогизации/хранении исходников отправлено 01.01; ответа пока нет.

## Следующий шаг

1. Наблюдать **ZernoCV** в прогонах `run_content_conveyor` (09:20/14:20/19:20): `logs/celery-worker.log`, `conveyor_deliveries` (failed с вердиктом/без); рубрики «Культуры» — P308.
2. Наблюдать **ZernoAJ** (`AD_NEURAL_MODE=assist`): сканы `scan_suggested_ads` (:25/:55) и `scan_inbound_dm_ads` (:05/:35) — точность серой зоны, ложные заявки; P309.
3. Проверить недельное переобучение **ZernoSP** 03.01 04:50 (`logs/zerne_retrain_status.json`, `logs/zerne_retrain_report.json`); при регрессии — `model.zrn.bak`; P307 (`local_status.py`).
4. Дождаться ответа **Мозга** на `mailbox/to-brain/2027-01-01-neural-nets-catalog.md`; если попросит — прислать `scripts/neural_catalog.py bundle` (zip ~25 МБ с моделями) или исходники файлами.
5. Открытый **MANDATE** — P305 (единый канонический список тем); план `docs/experts/2026-12-28-edinyy-spisok-tem.md`.

## Контекст

- **Знание:** `docs/ZERNO.md` §10 (ссылки), §12 ZernoDC, §13 донор, §14 ZernoCV, §15 ZernoAJ; `neural_nets/README.md` + `catalog.json`; разборы `docs/experts/2027-01-01-*.md`; P308/P309/P307/P305/P300.
- **Связанные коммиты сессии:** `eba8d55` (#1491 — правило донора), `2df16ee` (#1492 — ZernoCV), `fb65cf3` (#1493 — ZernoAJ), `4b9d867` (#1494 — каталог нейросетей + письмо Мозгу).
- **Прод:** локальная машина владельца; задачи `setka*` Running (watchdog Ready); `/api/health/full` 200; env: `ZERNE_ENGINE_ENABLED=1`, `DISCOVERY_ENGINE=zerne`, `CONVEYOR_ENGINE=zerne`, `AD_NEURAL_MODE=assist`, `AD_NEURAL_ENGINE=zerne`.
- **Тесты:** 6006 passed, 37 skipped, 1 known local fail (WSL `test_daemon_local_mode_runs_command_without_ssh`); CI `test (3.12)` зелёный; pre-commit зелёный.
- **Открытых PR:** нет.

## Failed approaches (этой нитки)

- **ZernoCV: учить на `--limit 60000` и сравнивать на свежем holdout** — 85,3 % против активной 91,8 %; полный корпус 381k дал 90,06 %, а на чистом старом окне 10–17.12 новая 95,55 % против 95,45 %. **Не делать вывод «новая хуже» по свежему holdout без учёта онлайн-обучения активной и без полного корпуса.**
- **ZernoCV: рубрики «Культуры» через `section_hints`** — подсказки по названиям не подняли section (14 %); лечится данными/отдельной логикой, вынесено в P308. **Не считать подсказку второй правдой.**
- **ZernoAJ: считать `route` inbound_dm золотой меткой** — это решение алгоритма, а не оператора; latest `ad_network_verdicts` меняет исход (69 ad_request → 16 в latest). **Брать latest по ad_request_id, hold исключать, P309.**
- **ZernoSP: онлайн-обучение шагом 0.1 без L2** — модель ушла 84,7→81,9 %; только на ошибке, шаг 0.01 (ADR-0035).
- **Ручной `run_content_conveyor` из `python -c`** — доставка падает `network` по 3 попыткам (http_status 0), сайты обрабатываются последовательно; 2 поста за 5 мин — это не модель. Штатное расписание 9:20/14:20/19:20.

## Открытые вопросы для пользователя

1. P305: как мапить спорные legacy-ключи (`union`, `setka`, `oblast`, `neighbors`, `addons`, `promyshlennost`) на 9 канонических тем и где источник правды — модуль-контракт + БД-зеркало или только БД?
2. P308/P309: устраивает ли качество ZernoCV (рубрики «Культуры») и ZernoAJ (серая зона) для боя или наблюдать/откатить `CONVEYOR_ENGINE=minimax` / `AD_NEURAL_ENGINE=llm`?
3. Пул MiniMax (P295/P296) — судьба оставшихся генеративных узлов (rewriter/daily_digest/черновики) за владельцем.
4. ZernoSP: принять 84,7 % (модель 20–27.12) как текущий уровень и как двигаться к 90 %?

## Не забыть (low-priority)

- **P307** — `local_status.py` `created_at`; **P305** — единый список тем; **P308/P309** — качество ZernoCV/ZernoAJ; **P300** — ЗЕРНО/решения; **P304** — адаптивный пилот; **P214** — медиа в вечерней сводке; **P249/P294** — туннель витрины/DNS; **P286** — токен раздела КАРМАНА.

---

> Если читаешь это в начале новой сессии — обнови через `/close_session` в конце. **Не аккумулируй history тут** — она в `git log --follow -- docs/SESSION_HANDOFF.md`.
