# Разбор задания: ZernoDC — категоризация сообществ-доноров (2027-01-01)

**Промт:** владелец 31.12.2026: «Хорошо, давай Discovery-категоризация» → «да, начинай» — после инвентаризации узлов на мёртвых MiniMax/DeepSeek.
**Маршрут:** простая задача (координатор → программист → критик → тестер).

## Разбор (координатор)

**Суть.** Discovery-категоризация (AI-часть) сейчас мертва: MiniMax-пул исчерпан, DeepSeek отвечает 402. Она нужна для (1) категоризации новых сообществ-кандидатов (rolling discovery выключен с 02.06.2026) и (2) еженедельного recheck активных доноров — сравнения категории по последним постам и `changed_category` (57 флагов в истории). ZernoSP эту функцию не закрывает: он судит пост (действие + тема), а не сообщество (категория).

**Что должно измениться:**
* локальная модель ZernoDC — softmax-логистика над хешированными признаками карточки сообщества (название + описание + до 10 последних постов + район);
* модель категорий — 17 классов (`admin`, `novost`, `reklama`, `sosed`, `kultura`, `sport`, `detsad`, `proisshestviya`, `molodezh`, `nauka`, `promyshlennost`, `selhoz`, `zdorovie`, `zhkh`, `priroda`, `union`, `other`; `union` добавлен в `ALLOWED_CATEGORIES`);
* `DISCOVERY_ENGINE=zerne` в `ai_categorizer` (одиночный и партийный вызовы), fail-open при отсутствии модели;
* уверенность — по калибровке отрыва `top1 - top2`; для `changed_category` у ZernoDC отдельный консервативный порог `ZERNE_DISCOVERY_DRIFT_THRESHOLD` (90);
* скрипт обучения, тесты, документация; модель сохраняется в `classifier_run/zerne/discovery.zrn` (вне git).

**Критерии приёмки:**
* целевые тесты и полный прогон зелёные, pre-commit и CI `test (3.12)` зелёные;
* обучение на живом корпусе даёт отчёт с holdout-точностью и калибровкой;
* при `DISCOVERY_ENGINE=zerne` `categorize_candidate`/`categorize_candidates_bulk` возвращают `engine=zerne`, `model=ZernoDC`; без модели — `success=False`;
* MiniMax/DeepSeek остаются доступными движками;
* документация (`docs/ZERNO.md`, `docs/paths.md`, `docs/PROJECT_LENS.md`) обновлена.

**Границы:** `modules/classifier/zerne/discovery.py`, `modules/discovery/ai_categorizer.py`, `modules/discovery/health_check.py`, `scripts/zerne_discovery_train.py`, `tests/test_classifier/test_zerne_discovery.py`, документация. **Не делаем:** не включаем запись в БД (заполнение 762 кандидатов — отдельным шагом с подтверждением), не перезапускаем discovery-подбор, не меняем P305.

**Риски:** метки `communities.category` шумные/legacy (школы, ДК, союзы пересекаются), поэтому точность ~71 % на 17 классах — подсказка модератору, а не автозамена; `is_info_page` не предсказывается (меток нет); без модели/ошибке — fail-open как раньше; для recheck дрейф только по высокому порогу.

## Что уже знаем по теме (опыт проекта)

* Discovery: `modules/discovery/ai_categorizer.py`, `health_check.py`; beat `discovery-recheck-nightly` (ежедневно 04:00, срезы `DISCOVERY_RECHECK_SLICES=14`); rolling discovery выключен с 02.06.2026.
* Корпус: 3807 сообществ (3395 активных), 3110 с постами в `content_classifications`; метки `communities.category`; 762 из 814 кандидатов без `ai_category`.
* Прототип ZERNO-класса на этом корпусе: ~74 % на 17 классах; верхние 20 % по отрыву — ~97 %; softmax переуверен → нужна калибровка по отрыву.
* Онлайн/переобучение ZernoSP и ZernoR — ADR-0034/0035; формат и `FeatureSpace`/`LinearHead` переиспользуются.

## Совет

Совет не собирался: простая задача (координатор → программист → критик → тестер).

## Стоимость совета

Не собирался.

## План

1. `modules/classifier/zerne/discovery.py`: `ZernoDC` (формат `zernodc/1`), `build_text`, калибровка отрыва, `load_cached`.
2. `scripts/zerne_discovery_train.py`: корпус сообществ, стратифицированный разрез fit/calib/holdout, отчёт, сохранение.
3. `modules/discovery/ai_categorizer.py`: `DISCOVERY_ENGINE=zerne` в одиночном и партийном вызовах; `union` в `ALLOWED_CATEGORIES`; `health_check.py` — порог дрейфа для ZernoDC.
4. Тесты: модель, калибровка, сохранение/чтение, интеграция, fail-open.
5. Документация и этот разбор.

## Что сделал программист

* `modules/classifier/zerne/discovery.py`: `ZernoDC` — `FeatureSpace` + `grain_ids` (вес 0.5) в 2^17 корзин, одна softmax-голова на 17 классов, `int16`-веса, формат `zernodc/1`, атомарное сохранение, `load_cached` по mtime, `fit_margin_calibration`.
* `scripts/zerne_discovery_train.py`: корпус из `communities` + `content_classifications` (до 10 постов), legacy-маппинг, стратифицированный разрез, обучение, калибровка, holdout-отчёт.
* `modules/discovery/ai_categorizer.py`: `_categorize_with_zerne`, ветка `zerne` в `categorize_candidate` и `categorize_candidates_bulk`, `union` в `ALLOWED_CATEGORIES` и промпте.
* `modules/discovery/health_check.py`: до 10 текстов постов, `_changed_category_threshold` (ZernoDC — `ZERNE_DISCOVERY_DRIFT_THRESHOLD`, по умолчанию 90).
* `tests/test_classifier/test_zerne_discovery.py`: 10 тестов (модель, сохранение, калибровка, интеграция, fail-open).
* Документация: `docs/ZERNO.md` (§12, семейство, пакет, скрипты), `docs/paths.md`, `docs/PROJECT_LENS.md`.

## Вердикт критика

* [критик] Модель не заменяет решение человека: `changed_category` остаётся подсказкой модератору, `is_info_page` не предсказывается; при `zerne` без модели вызов возвращает `success=False`, вызывающий код сохраняет прежний fail-safe. Консервативный порог дрейфа (90) снижает ложные срабатывания; добавление `union` в `ALLOWED_CATEGORIES` согласовано с фактическими `communities.category`. **Блокеров нет.**

## Стенд (тестер)

| Проверка | Результат | Примечание |
|---|---|---|
| `pytest tests/test_classifier/test_zerne_discovery.py tests/test_discovery -q` | **227 passed** | целевой набор |
| `scripts/zerne_discovery_train.py --no-save` | OK | holdout 622: accuracy **0.6913**; top 10 % margin 96.8 %, 20 % 98.4 %, 50 % 90.0 %; модель 1.25 МБ |
| `pytest tests/ -q` | **5973 passed, 37 skipped, 1 known local fail** | 335,14 с; известное `test_daemon_local_mode_runs_command_without_ssh` (нет `wsl.exe`) |
| `pre-commit run --all-files` | **Passed** | black/isort/flake8 + гейты |
| CI `test (3.12)` | **pass** | PR #1488 |

## Приёмка

- PR: #1488 (ветка `feat/zerne-discovery-categorizer`); гейт pre-commit / pytest / CI `test (3.12)` зелёные.
- Что ушло в опыт проекта: `docs/ZERNO.md` §12, этот разбор.
- Решение, которое осталось за владельцем: заполнение 762 кандидатов (`UPDATE` — отдельным шагом с подтверждением) и включение `DISCOVERY_ENGINE=zerne` в боевом env.
