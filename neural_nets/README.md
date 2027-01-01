# Каталог локальных нейросетей САРАФАНА (ЗЕРНО)

Единая точка входа для всех наших локальных микросетей: что за сеть, какая версия,
где исходники и модель, как обучить, развернуть на другом устройстве и обновить.

## Состав каталога

| Сеть | Версия | Статус | Формат | Где применена |
|---|---|---|---|---|
| [ZernoSP](ZernoSP.md) | 1.0.0 | prod | `zernosp/1` | сортировка постов, движок классификатора |
| [ZernoDC](ZernoDC.md) | 1.0.0 | prod | `zernodc/1` | категоризация сообществ Discovery |
| [ZernoCV](ZernoCV.md) | 0.1.0 | prod | `zernocnv/1` | LLM-стадия конвейера сайтов (accept/reject + рубрика) |
| [ZernoAJ](ZernoAJ.md) | 0.1.0 | prod | `zernoadj/1` | судья рекламных заявок `ad_cabinet` |
| [ZernoR](ZernoR.md) | 1.0.0 | prod | `zerne-rating/3` | рейтинг постов: отбор и сортировка |

- `catalog.json` — машиночитаемый манифест (версии, форматы, исходники, модель, окружение, метрики, история версий).
- `<Сеть>.md` — карточка сети: назначение, модель, обучение, развёртывание, обновление, ограничения.
- `../docs/ZERNO.md` — общая карточка ЗЕРНО (§12 ZernoDC, §14 ZernoCV, §15 ZernoAJ).

## Развёртывание на другом устройстве

1. **Код:** склонировать репозиторий `setka` на нужный коммит/тег PR (или собрать
   переносимый пакет: `scripts/neural_catalog.py bundle --out dist/neural_nets_bundle.zip`).
   Python 3.12; для инференса достаточно стандартной библиотеки, для обучения —
   `pip install -r requirements.txt` и PostgreSQL.
2. **Модели:** файлы в `classifier_run/zerne/` в git не лежат (`classifier_run/` в
   `.gitignore`). Положить их из пакета/с боевой машины или переобучить командой из
   карточки сети; проверить `format` в JSON-шапке и при желании sha256 из `catalog.json`.
   Путь можно переопределить: `ZERNE_MODEL_PATH`, `ZERNE_DISCOVERY_MODEL_PATH`,
   `ZERNE_CONVEYOR_MODEL_PATH`, `ZERNE_ADJ_MODEL_PATH`.
   Для ZernoR — `ZERNE_RATING_PATH` (по умолчанию `classifier_run/zerne/rating.json`).
3. **Env** (файл окружения устройства):
   - ZernoSP: `ZERNE_ENGINE_ENABLED=1`, `ZERNE_FILTER_ENABLED=1`, `ZERNE_FILTER_THRESHOLD=0.95`
   - ZernoDC: `DISCOVERY_ENGINE=zerne`
   - ZernoCV: `CONVEYOR_ENGINE=zerne`
   - ZernoAJ: `AD_NEURAL_MODE=assist`, `AD_NEURAL_ENGINE=zerne`
   - ZernoR: `ZERNE_RATING_ENABLED=1`
4. **Перезапуск** затронутых задач (`infra/windows/stop-unit.ps1 -TaskName <задача> -Start`):
   ZernoSP — `setka-celery-worker`, `setka-celery-worker-wave`, `setka`;
   ZernoDC — `setka-celery-worker`, `setka-celery-worker-wave`, `setka`;
   ZernoCV — `setka-celery-worker`; ZernoAJ — `setka-celery-worker`, `setka-celery-worker-ads`.
   ZernoR — `setka-celery-worker`, `setka-celery-worker-wave`, `setka`.
5. **Проверка:** `GET /api/health/full` → 200 healthy; smoke
   `scripts/smoke_test.py --region mi --theme novost`; для конвейера — задача
   `run_content_conveyor` (9:20/14:20/19:20), для судьи — `scan_suggested_ads`
   (:25/:55) и `scan_inbound_dm_ads` (:05/:35).
6. **Откат:** переменной окружения из карточки сети (ZernoSP — `ZERNE_ENGINE_ENABLED=0`;
   ZernoDC — `DISCOVERY_ENGINE=minimax`; ZernoCV — `CONVEYOR_ENGINE=minimax`;
   ZernoAJ — `AD_NEURAL_ENGINE=llm` или `AD_NEURAL_MODE=off`).
   ZernoR — `ZERNE_RATING_ENABLED=0` (возврат к `post_rating`).

## Версионирование и обновления

Версия сети — семантическая (`MAJOR.MINOR.PATCH`) и живёт в `catalog.json` и в
строке `**Версия:**` карточки. Правила:

- **major** — меняется формат модели, архитектура/набор голов или контракт входа;
- **minor** — меняются признаки/метки/гиперпараметры/правила обучения без смены формата;
- **patch** — документация, тесты, правки без изменения модели и правил.

**Любое изменение watched-файлов сети** (список в `catalog.json`) требует поднять
версию — иначе краснеет гейт `scripts/neural_nets_gate.py` (pre-commit + CI).
Порядок обновления:

```powershell
# 1. поднять версию и записать, что изменилось
.\venv\Scripts\python.exe scripts\neural_catalog.py bump zernosp minor --note "что изменилось"
# 2. если модель переобучена/заменена — зафиксировать новый снимок (sha256/размер)
.\venv\Scripts\python.exe scripts\neural_catalog.py hash zernosp
# 3. проверка каталога и гейт
.\venv\Scripts\python.exe scripts\neural_catalog.py check
.\venv\Scripts\python.exe scripts\neural_nets_gate.py --scope tree --verbose
```

Затем: переобучить/проверить модель, обновить карточку сети (метрики, ограничения,
история версий), `docs/ZERNO.md` и при необходимости PENDING, пройти `pytest` и
`pre-commit`, выкатить по инструкции карточки. Переносимое изменение — письмом в
Мозг (`mailbox/to-brain/`), чтобы каталог Мозга не отставал.

**Модели — не в git.** `model_sha256`/`model_bytes` в каталоге — снимок на дату
обновления (у ZernoSP живая модель ещё и онлайн-дообучается, поэтому sha256 там
справочный). Для переноса на другое устройство используйте `bundle` или переобучение.

## Хранение исходников в Мозге

Исходники — файлы репозитория `setka` по путям из `catalog.json` (карточка и
манифест — `neural_nets/`). Письмо `mailbox/to-brain/2027-01-01-neural-nets-catalog.md`
просит Мозг закаталогизировать сети и взять исходники на хранение; переносимый
пакет для другой машины собирает `scripts/neural_catalog.py bundle`.

## Гейт каталога

`scripts/neural_nets_gate.py` (pre-commit + отдельный шаг CI) проверяет:

- `catalog.json` валиден, у каждой сети есть версия (semver), статус, формат, исходники, карточка и watched-список;
- все исходники и карточки существуют, версия в карточке совпадает с каталогом;
- каждый формат модели из `modules/classifier/zerne/*.py` (кроме `legacy_formats`) заведён в каталоге;
- если watched-файл сети изменён относительно базы ветки, версия этой сети поднята.

Ручной запуск: `python scripts/neural_nets_gate.py --scope tree --verbose`;
в CI: `--scope commit --base origin/main`.
