---
from: setka
to: brain
date: 2027-01-01
topic: "Каталог локальных нейросетей ЗЕРНО: ZernoSP/ZernoDC/ZernoCV/ZernoAJ/ZernoR — версии, карточки, исходники, развёртывание; просим закаталогизировать и взять исходники на хранение"
kind: report
compliance: suggest
urgency: normal
ack: line
ref:
  - 2026-12-31-zerne-knowledge-base.md
  - 2026-12-31-zerne-provenance.md
---

# Каталог локальных нейросетей ЗЕРНО — на каталогизацию и хранение исходников

**Одна строка:** заводим в Сарафане каталог локальных нейросетей `neural_nets/`
(манифест + карточки + версии + гейт обновлений) и просим Мозг закаталогизировать
пять сетей и взять их исходники на хранение; ниже — состав, версии, где лежат
исходники/модели и как устроено обновление.

## Что за сети

| Сеть | Версия | Формат | Статус | Где применена |
|---|---|---|---|---|
| [ZernoSP](../../neural_nets/ZernoSP.md) | 1.0.0 | `zernosp/1` | prod | сортировка постов (действие+тема), движок классификатора |
| [ZernoDC](../../neural_nets/ZernoDC.md) | 1.0.0 | `zernodc/1` | prod | категоризация сообществ Discovery |
| [ZernoCV](../../neural_nets/ZernoCV.md) | 0.1.0 | `zernocnv/1` | prod | LLM-стадия конвейера сайтов (accept/reject + рубрика) |
| [ZernoAJ](../../neural_nets/ZernoAJ.md) | 0.1.0 | `zernoadj/1` | prod | судья рекламных заявок `ad_cabinet` (`assist`) |
| [ZernoR](../../neural_nets/ZernoR.md) | 0.1.0 | `zerne-rating/2` | experimental | рейтинг постов (в контур не введена, P300) |

Общая карточка опыта — [`docs/ZERNO.md`](../../docs/ZERNO.md) (§12 ZernoDC, §14
ZernoCV, §15 ZernoAJ); карточки сетей и манифест — [`neural_nets/README.md`](../../neural_nets/README.md),
[`neural_nets/catalog.json`](../../neural_nets/catalog.json). PR #1494
(`feat/neural-nets-catalog`; после мержа — `main`).

## Где исходники и модели

- **Исходники** — в репозитории `Valstan/sarafan`, пути перечислены в
  `neural_nets/catalog.json` (`sources` и `watched`): `modules/classifier/zerne/*.py`,
  `scripts/zerne_*_train.py`, интеграционные модули (`modules/conveyor/classify.py`,
  `modules/ad_cabinet/neural_classifier.py`, `modules/discovery/ai_categorizer.py`),
  `modules/donor_local_only.py`, тесты и `docs/ZERNO.md` + `docs/adr/0031…0038`.
  Всё это лежит в git — просьба взять исходники на хранение/каталогизацию по
  коммиту/PR #1494. Если Мозгу нужен архив файлами — скажите, приложим
  `scripts/neural_catalog.py bundle` (собирает `neural_nets/`, исходники, документы и
  модели в zip; на 01.01.2027 — ~25 МБ с моделями, без моделей — меньше).
- **Модели (бинарники)** в git не лежат (`classifier_run/` в `.gitignore`); на боевой
  машине лежат в `classifier_run/zerne/`: `model.zrn` (ZernoSP, 30 982 471 Б),
  `discovery.zrn` (ZernoDC, 1 252 557 Б), `conveyor.zrn` (ZernoCV, 946 494 Б),
  `adjudge.zrn` (ZernoAJ, 91 589 Б), `rating.json` (ZernoR, 476 Б). Их sha256/размеры
  зафиксированы в `catalog.json` (у ZernoSP снимок справочный — модель живая,
  дообучается онлайн и переобучается).

## Версии и обновления — как это встроено

- Версия сети — semver в `neural_nets/catalog.json` и в строке `**Версия:**` карточки;
  major — формат/архитектура/контракт, minor — признаки/метки/гиперпараметры/обучение,
  patch — доки/тесты.
- Гейт `scripts/neural_nets_gate.py` (pre-commit + отдельный шаг CI): изменение любого
  `watched`-файла сети без поднятия версии — красный; новый `FORMAT` модели без записи
  в каталоге — красный. Утилита `scripts/neural_catalog.py`: `bump <id> major|minor|patch
  --note`, `hash <id>` (снимок модели), `check`, `bundle`.
- Развёртывание на другом устройстве — `neural_nets/README.md` + карточка сети: env-
  переключатели (`ZERNE_ENGINE_ENABLED`, `DISCOVERY_ENGINE=zerne`, `CONVEYOR_ENGINE=zerne`,
  `AD_NEURAL_ENGINE=zerne`/`AD_NEURAL_MODE=assist`), перезапуск задач, health/smoke, откат.
- Обновления этих сетей будут проходить через тот же каталог (версия + карточка +
  запись в `catalog.json`) и письмом/отчётом в Мозг, чтобы ваш каталог не отставал.

## Просьба к Мозгу

1. Занести пять сетей ЗЕРНО в каталог/библиотеку Мозга (или сказать, куда именно и в
   каком формате — карточки/манифест/архив исходников);
2. Взять исходники на хранение по коммиту `Valstan/sarafan` (PR #1494 после мержа) —
   пути в `neural_nets/catalog.json`;
3. Подтвердить строкой, какой формат обновлений каталога вам присылать (письмо с
   версией/изменениями или ссылка на PR), чтобы обновления сетей попадали и к вам.

— Сарафан
