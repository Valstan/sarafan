# Разбор задания: ZernoCV — локальная микросеть LLM-стадии конвейера сайтов (2027-01-01)

**Промт:** замечание владельца в чате (01.01.2027): «давай начинай проектировать и создавать следующую нейросеть для следующего модуля Сарафана который обрабатывался нейронкой минимаксом или дипсиком а теперь не работает, что у нас там по списку следующую дыру в работе Сарафана закрыть новой нейронкой локальной нашей.»
**Маршрут:** сложная задача

## Разбор (координатор)
- [координатор] Суть: после ZernoSP (сортировка) и ZernoDC (Discovery) закрыть следующую дыру — LLM-стадию конвейера сайтов, которая молчит с 31.12.2026 (MiniMax исчерпан, DeepSeek 402).
- [координатор] Что должно измениться: локальная микросеть ZernoCV классифицирует пост для сайта (accept/reject + рубрика); интеграция в `modules/conveyor/classify.py`; обучение на вердиктах конвейера; тесты и документация.
- [координатор] Критерии приёмки (из промта): локальная модель вместо MiniMax/DeepSeek для классификационной части конвейера; измеримое качество на holdout; возможность отката.
- [координатор] Границы: `modules/classifier/zerne/conveyor.py`, `modules/conveyor/section_hints.py`, `modules/conveyor/classify.py`, `modules/conveyor/runner.py`, `scripts/zerne_conveyor_train.py`, тесты, docs. НЕ делаем: переписывание текста/генерацию заголовка (генерация не для линейной сети), изменение `content_conveyor.py`-рубрик, миграции БД.
- [координатор] Риски: мало данных у «Культуры» (112 accept на 31 рубрику) → рубрики плохо; заголовок/текст без редактуры LLM; откат — `CONVEYOR_ENGINE=minimax`.

## Что уже знаем по теме (опыт проекта)
- `docs/SESSION_HANDOFF.md`: LLM-стадия конвейера — 157 failed ждут вердикта; `AD_NETWORK_ENGINE=algo` работает; rewriter/digest/черновики — генерация.
- `modules/conveyor/classify.py`: LLM решает три вещи (accept/reject, рубрика, заголовок+лёгкая редактура); `parse_verdict` — гейты; `_DECISION_PREFIXES` отличает решение от сбоя.
- `conveyor_deliveries`: 946 вердиктов, 1080 rejected; `content_classifications`/`collected_post_audit` дают тексты (1683 пригодных примера).
- ZernoSP/ZernoDC: линейные микросети с хешированными признаками, stdlib, int16-веса, `zernosp/1`/`zernodc/1`; обучение из БД, время-разрез.

## Факты (разведчик)
- [разведчик] Бэклог: `conveyor_deliveries` status=failed — 200; verdict IS NULL — 166 (vmalmyzhe 142, kultura 56, kazanskaya 2); причины network/http_402/no_key. `retry_failed` досылает только failed с вердиктом; failed без вердикта переподбирается `_requeueable_lips` по backoff.
- [разведчик] Данные: 1683 поста с текстом и меткой: vmalmyzhe accept 787/reject 609, kultura accept 112/reject 168, kazanskaya 1/3, sabantuy 1/2. Рубрики vmalmyzhe — 7 slug, kultura — 31 (+ `__none__`).
- [разведчик] Интеграция: `runner._process_one` зовёт `classify_mod.classify` в потоке; `classify` сейчас выбирает minimax/deepseek; `delivery.build_payload` берёт title/text/section из вердикта; `check_invariant` требует непустой title и текст ≥80 символов.

## Совет
- [нужность] Да: это следующая живая дыра — 166 постов ждут движка, сайты не получают контент; судья рекламных заявок выключен (`AD_NEURAL_MODE` off) и алгоритм работает, поэтому не он; rewriter/digest — генерация.
- [эффективность] Одна линейная модель на все сайты с признаком `site` и рубриками `<site>:<slug>`; подсказки рубрик — отдельным признаком, не второй правдой; один скрипт обучения; откат одной переменной.
- [шут] Идеи → применимое: «сеть не должна сочинять заголовок» — fallback первая строка; «Культура — это не одна рубрика» — признак владельца/локалитета и подсказки; «сайт без рубрики лучше, чем сайт с чужой» — оставить `__none__` классом.
- [координатор] Решение совета: сделать ZernoCV (action + section), обучить на 1683 постах, измерить holdout, интегрировать через `CONVEYOR_ENGINE=zerne`, заголовок/текст — детерминированный fallback; рубрики «Культуры» — известное ограничение (P308).

## Стоимость совета
- Роли и форма: переключение ролей в одной сессии (координатор, разведчик, критик, тестер, совет — 3 роли).
- Время: один заход 01.01.2027.
- Аккаунты движка: не заняты (локальная модель, stdlib).

## План
- [координатор] 1. `modules/classifier/zerne/conveyor.py`: `ConveyorFeatureSpace`, `ConveyorNet` (action + section, формат `zernocnv/1`).
- [координатор] 2. `modules/conveyor/section_hints.py`: подсказки рубрик по местным названиям/учреждениям.
- [координатор] 3. `scripts/zerne_conveyor_train.py`: сбор корпуса, время-разрез, веса классов, отчёт.
- [координатор] 4. `modules/conveyor/classify.py`: ветка `CONVEYOR_ENGINE=zerne`, `fallback_title`, `zerne_reject`; `runner.py`: site в вызов и префикс в `_DECISION_PREFIXES`.
- [координатор] 5. Тесты `tests/test_classifier/test_zerne_conveyor.py`; полный `pytest tests/ -q`.
- [координатор] 6. Документы: `docs/ZERNO.md` §14, `docs/PROJECT_LENS.md`, P308, разбор.

## Что сделал программист
- [программист] Созданы `modules/classifier/zerne/conveyor.py`, `modules/conveyor/section_hints.py`, `scripts/zerne_conveyor_train.py`; изменены `modules/conveyor/classify.py`, `modules/conveyor/runner.py`, тесты конвейера; добавлены тесты ZernoCV.
- [программист] Модель обучена на 1683 постах (время-разрез 80/20), веса `--reject-weight 1.5`, `--site-accept-weight kultura=2.0`, 10 эпох, 2^18 корзин; файл `classifier_run/zerne/conveyor.zrn` (~0,95 МБ).

## Вердикт критика
- [критик] По коду: блокеров нет; откат одной переменной, fail-open в `failed` (не в `rejected`), решение модели отделено от сбоя префиксом `zerne_reject`; `parse_verdict`-гейты сохранены (заголовок, длина текста, плейсхолдеры).
- [критик] По плану: план выполнен; известные ограничения — рубрики «Культуры» и отсутствие редактуры текста (P308).

## Стенд (тестер)
| Ситуация | Результат | Примечание |
|---|---|---|
| Holdout 337 постов | action 81,0 % (vmalmyzhe 85,3 %, kultura 71,6 %) | section 54 % (vmalmyzhe 61 %, kultura 14 %) |
| 166 failed без вердикта | vmalmyzhe accept 47 / reject 58; kultura accept 21 / reject 26; kazanskaya reject 1 | прогноз локальной модели на бэклоге |
| `CONVEYOR_ENGINE=zerne`, модель есть | accept → title/text/section; reject → `zerne_reject:` | тесты `test_zerne_conveyor.py` |
| Модели нет | `zerne:no_model` → failed (не rejected) | откат/повтор |

## Приёмка
- [координатор] PR: #1492 (ветка `feat/zernocv-conveyor`) · гейт: pre-commit зелёный / pytest — 5994 passed, 37 skipped, 1 известный локальный fail (WSL) / CI `test (3.12)`.
- Что ушло в опыт проекта: `docs/ZERNO.md` §14, `docs/PROJECT_LENS.md`, P308, этот разбор.
- Решение, которое осталось за человеком: включать ли `CONVEYOR_ENGINE=zerne` в прод с учётом качества рубрик «Культуры» (или сначала наблюдать/откатить).
