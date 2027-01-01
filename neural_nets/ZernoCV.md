# ZernoCV — классификация LLM-стадии конвейера сайтов

**Версия:** 0.1.0 · **Статус:** prod · **Формат модели:** `zernocnv/1`

## Назначение

Заменяет LLM-стадию конвейера сайтов: решает `accept`/`reject` и рубрику сайта (`section`). Заголовок — первая строка поста, текст — исходный (генерации/редактуры нет). Включён `CONVEYOR_ENGINE=zerne`.

## Модель и версия

- файл: `classifier_run/zerne/conveyor.zrn` (946 494 Б, sha256 `a5ece125cf51f33b10bec1015ed24430a7e2de2a2d368ed7125622d03a5dde13`);
- формат `zernocnv/1`, 2^18 корзин, головы `action` (`accept`/`reject`) и `section` (`<site>:<slug>`, `__none__`);
- признаки: текст (FeatureSpace ZernoSP) + `site`, `theme`, `owner`, `region`, `media`, решение ZernoSP, `section_hints`;
- исходники: `modules/classifier/zerne/conveyor.py`, `modules/conveyor/section_hints.py`, интеграция `modules/conveyor/classify.py` + `runner.py`, `scripts/zerne_conveyor_train.py`, тест `tests/test_classifier/test_zerne_conveyor.py`.

## Обучение

Корпус — `conveyor_deliveries` (вердикты LLM) + текст из `content_classifications`/`collected_post_audit`/`verdict.text`; 1683 строки; время-разрез 80/20; `--reject-weight 1.5`, `--site-accept-weight kultura=2.0`, 10 эпох. Команда:

```powershell
.\venv\Scripts\python.exe scripts\zerne_conveyor_train.py --model classifier_run\zerne\conveyor.zrn --report logs\zerne_conveyor_report.json
```

Holdout 337: action 81,0 % (vmalmyzhe 85,3 %, kultura 71,6 %), section 54 % (vmalmyzhe 61 %, kultura 14 %). P308.

## Развёртывание

1. Модель в `classifier_run/zerne/conveyor.zrn` (или `ZERNE_CONVEYOR_MODEL_PATH`).
2. Env: `CONVEYOR_ENGINE=zerne`; `CONVEYOR_SITES` — активные сайты (CSV).
3. Перезапустить `setka-celery-worker` (задача `run_content_conveyor`, 9:20/14:20/19:20); health 200.
4. Откат: `CONVEYOR_ENGINE=minimax` или `deepseek`.
5. Заголовки/текст не редактируются; при коротком тексте доставка уйдёт в `held` по инварианту.

## Обновление и версии

После правок `conveyor.py`, `section_hints.py`, `scripts/zerne_conveyor_train.py` — `neural_catalog.py bump zernocv ...` + `hash`; переобучить, проверить holdout, обновить карточку/P308. Формат меняется — major.

## Ограничения

Рубрики «Культуры» (31 slug, 112 accept) почти не различаются (P308); редактура LLM потеряна; для сайтов без данных рубрика может быть пустой; `zerne:no_model` → failed, не rejected.
