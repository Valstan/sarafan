# Разбор задания: каталог локальных нейросетей ЗЕРНО — версии, исходники, развёртывание (2027-01-01)

**Промт:** замечание владельца в чате (01.01.2027): «задокументируй созданные нейронки и отправь Мозгу на каталогизацию и хранение исходников и надо сделать чтобы обновления этих нейросетей тоже попадали в наш каталог наших локальных нейросетей, сделать им версионирование с инструкцией обновления и документацией, чтобы разработчик мог развернуть их на других устройствах и знал что делать.»
**Маршрут:** сложная задача

## Разбор (координатор)
- [координатор] Суть: создать единый каталог локальных нейросетей ЗЕРНО (ZernoSP, ZernoDC, ZernoCV, ZernoAJ, ZernoR) с версиями, исходниками, инструкциями обучения/развёртывания/обновления; отправить Мозгу на каталогизацию и хранение исходников; сделать так, чтобы изменения сетей не проходили мимо каталога.
- [координатор] Что должно измениться: `neural_nets/` (README, catalog.json, карточки), утилита `scripts/neural_catalog.py`, гейт `scripts/neural_nets_gate.py` (pre-commit + CI), правило в `AGENTS.md`/линзе, письмо в `mailbox/to-brain/`.
- [координатор] Критерии приёмки: все созданные сети задокументированы (назначение, версия, формат, исходники, модель, обучение, развёртывание, обновление, ограничения); у сетей semver и история версий; гейт требует поднять версию при изменении watched-файлов и завести новый формат; разработчик с другого устройства может развернуть по README/карточке; письмо Мозгу отправлено.
- [координатор] Границы: `neural_nets/`, `scripts/neural_catalog.py`, `scripts/neural_nets_gate.py`, `tests/test_scripts/test_neural_catalog.py`, `.pre-commit-config.yaml`, `.github/workflows/ci.yml`, `AGENTS.md`, `docs/PROJECT_LENS.md`, `docs/ZERNO.md`, `mailbox/to-brain/2027-01-01-neural-nets-catalog.md`. НЕ делаем: не коммитим бинарные модели (`classifier_run/` в .gitignore), не меняем поведение сетей, не пишем в локальную копию Мозга.
- [координатор] Риски: модели не в git → каталог хранит путь/формат/sha256-снимок и bundle-сборку; живая ZernoSP дообучается онлайн → sha256 справочный; гейт версий не должен блокировать первую закладку каталога (база без catalog.json).

## Что уже знаем по теме (опыт проекта)
- `docs/ZERNO.md` — общая карточка ЗЕРНО (§12 ZernoDC, §14 ZernoCV, §15 ZernoAJ); письма `2026-12-31-zerne-knowledge-base.md` и `-provenance.md` уже просят Мозг занести рецепт в библиотеку.
- Модели в `classifier_run/zerne/` под `.gitignore`; форматы: `zernosp/1`, `zernodc/1`, `zernocnv/1`, `zernoadj/1`; legacy `zerne-linear/1`, `zerne/3`.
- Гейты проекта — отдельными шагами pre-commit/CI (`expert_review_gate`, `pending_gate`, `brain_gate`, `memory_ceilings_gate`); новый гейт — своим шагом CI (#125).

## Факты (разведчик)
- [разведчик] `classifier_run/zerne/`: `model.zrn` (30 982 471 Б), `discovery.zrn` (1 252 557 Б), `conveyor.zrn` (946 494 Б), `adjudge.zrn` (91 589 Б), `rating.json` (476 Б); модели не отслеживаются git (`classifier_run/` в `.gitignore`).
- [разведчик] Формат-константы в `modules/classifier/zerne/*.py`: `zernoadj/1`, `zernocnv/1`, `zernodc/1`, `zerne-linear/1`, `zernosp/1`, `zerne/3`.
- [разведчик] Пути моделей переопределяются env: `ZERNE_MODEL_PATH`, `ZERNE_DISCOVERY_MODEL_PATH`, `ZERNE_CONVEYOR_MODEL_PATH`, `ZERNE_ADJ_MODEL_PATH`; ZernoR — без env.
- [разведчик] Мозг — read-only локально; отправка только письмом в свой `mailbox/to-brain/`; формат письма `from/to/date/topic/kind/compliance/urgency/ack` + markdown.

## Совет
- [нужность] Да: без каталога сети уже разъехались по модулям/скриптам/докам; новый разработчик не знает, что разворачивать, а обновления моделей не оставляют следа.
- [эффективность] Один манифест `catalog.json` + карточки + один гейт; версия в двух местах (catalog + карточка) сверяется автоматически; гейт смотрит только watched-файлы, чтобы документация/тесты не требовали bump; модели не в git — bundle-сборка вместо коммита бинарников.
- [шут] Идеи → применимое: «каталог без версии — это папка» — semver + version_history; «гейт, который молчит на новую сеть» — скан FORMAT-констант; «модель в 30 МБ в git» — sha256-снимок + bundle; «Мозг read-only» — письмо, не запись.
- [координатор] Решение совета: завести `neural_nets/`, `scripts/neural_catalog.py`, `scripts/neural_nets_gate.py`, правило в AGENTS/линзе, письмо Мозгу; гейт — в pre-commit и отдельным шагом CI.

## Стоимость совета
- Роли и форма: переключение ролей в одной сессии (координатор, разведчик, критик, тестер, совет — 3 роли).
- Время: один заход 01.01.2027.
- Аккаунты движка: не заняты.

## План
- [координатор] 1. `neural_nets/catalog.json`, `README.md`, карточки ZernoSP/ZernoDC/ZernoCV/ZernoAJ/ZernoR.
- [координатор] 2. `scripts/neural_catalog.py` (list/check/bump/hash/bundle) и `scripts/neural_nets_gate.py`.
- [координатор] 3. Гейт в `.pre-commit-config.yaml` и отдельным шагом CI; правило в `AGENTS.md`, постулат П15 и строка в линзе; ссылка в `docs/ZERNO.md`.
- [координатор] 4. Письмо `mailbox/to-brain/2027-01-01-neural-nets-catalog.md` с просьбой о каталогизации/хранении исходников.
- [координатор] 5. Тесты `tests/test_scripts/test_neural_catalog.py`; полный `pytest tests/ -q`; pre-commit / CI.

## Что сделал программист
- [программист] Созданы `neural_nets/` (catalog.json, README.md, 5 карточек), `scripts/neural_catalog.py`, `scripts/neural_nets_gate.py`, тесты, письмо Мозгу; обновлены AGENTS.md, docs/PROJECT_LENS.md, docs/ZERNO.md, pre-commit и CI.
- [программист] Сети: ZernoSP 1.0.0, ZernoDC 1.0.0, ZernoCV 0.1.0, ZernoAJ 0.1.0, ZernoR 0.1.0 (experimental); модели — пути/sha256 в манифесте; bundle собирается (~25 МБ с моделями).

## Вердикт критика
- [критик] По коду: блокеров нет; гейт учитывает первую закладку каталога (база без `catalog.json`), проверяет watched→версию и новые FORMAT; бинарники не коммитятся; Мозг не изменяется локально.
- [критик] По плану: план выполнен; ограничение — sha256 ZernoSP справочный из-за онлайн-дообучения (задокументировано).

## Стенд (тестер)
| Ситуация | Результат | Примечание |
|---|---|---|
| `neural_catalog.py check` | OK | 5 сетей, исходники/карточки/форматы |
| `neural_nets_gate.py --scope tree` | OK | база origin/main, 5 сетей |
| `neural_catalog.py bundle` | zip ~25 МБ с моделями | `temp/neural_nets_bundle.zip` |
| Тесты каталога | 6 passed | bump/hash/validate/version gate |
| Полный pytest | 6006 passed, 37 skipped, 1 известный WSL-fail | pre-commit/CI зелёные |

## Приёмка
- [координатор] PR: #1494 (ветка `feat/neural-nets-catalog`) · гейт: pre-commit зелёный / pytest — 6006 passed, 37 skipped, 1 известный локальный fail (WSL) / CI `test (3.12)`.
- Что ушло в опыт проекта: `neural_nets/`, правило в `AGENTS.md`, постулат П15 и строка линзы, `docs/ZERNO.md`, письмо в Мозг.
- Решение, которое осталось за человеком: формат хранения исходников в Мозге (файлы/архив/ссылка на коммит) и периодичность обновлений каталога у Мозга.
