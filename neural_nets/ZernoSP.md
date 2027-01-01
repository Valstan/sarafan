# ZernoSP — сортировка постов

**Версия:** 1.0.0 · **Статус:** prod · **Формат модели:** `zernosp/1`

## Назначение

Движок классификатора САРАФАНА: для поста отвечает на два вопроса — `publish`/`delete`/`hold` и тема. Включён как `ZERNE_ENGINE_ENABLED=1`; также работает фильтром уверенного `delete` (`ZERNE_FILTER_ENABLED=1`, порог 0.95) и подсказкой в ленте `/classifier`.

## Модель и версия

- файл: `classifier_run/zerne/model.zrn` (30 982 471 Б, sha256 `afe144b8b08dbdf44bcaf4ed68145495f2693f17e668154ae3dc3b7a14b9dc7b`, снимок 01.01.2027; живая модель меняется онлайн-хуком и переобучением — sha256 справочный);
- шапка модели: `owners` (сообщества), `regions` (районы и локалитеты), головы `action` и `theme`, int16-веса, формат `zernosp/1`;
- исходники: `modules/classifier/zerne/sortpost.py`, `net.py`, `linear.py`, `grains.py`, `corpus.py`, `engine.py`, `filter.py`, `hook.py`, `cleaning.py`, `retrain.py`, `store.py`, интеграция — `modules/classifier/{schema,prepublish,service,enforce,selection}.py`, `utils/post_utils.py`, `scripts/zerne_train.py`, `scripts/zerne_cleaning.py`.

## Обучение

Корпус — `content_classifications` + `classification_corrections` (последняя правка оператора главнее; вес 2.0). Разрез по времени: последние 7 дней — holdout. OvR-логистика, SGD, `alpha=1e-4`, 3 эпохи, 2^21 корзин. Команда:

```powershell
.\venv\Scripts\python.exe scripts\zerne_train.py --sortpost --limit 500000 --holdout-days 7 --epochs 3 --alpha 1e-4 --loss ovr --operator-weight 2.0 --compare-model classifier_run\zerne\model.zrn
```

Дополнительно: правило донора «Первый Малмыжский» (`modules/donor_local_only.py`, `corpus.apply_donor_local_rules`, `--rule-weight 2.0`) переразмечает непрофильные посты донора в `delete`. Holdout 20–27.12.2026: действие 84,7 %, тема 73,6 %; на постах донора новая модель 278/280 нелокальных → `delete`.

## Развёртывание

1. Python 3.12 (инференс — stdlib; обучение требует PostgreSQL и `requirements.txt`).
2. Положить модель в `classifier_run/zerne/model.zrn` (или свой путь через `ZERNE_MODEL_PATH`); проверить, что файл начинается с JSON `"format":"zernosp/1"`.
3. В env: `ZERNE_ENGINE_ENABLED=1`, `ZERNE_FILTER_ENABLED=1`, `ZERNE_FILTER_THRESHOLD=0.95`.
4. Перезапустить задачи, которые грузят модель: `setka-celery-worker`, `setka-celery-worker-wave`, `setka` — через `stop-unit.ps1`.
5. Health `GET /api/health/full` → 200 healthy; smoke `scripts/smoke_test.py --region mi --theme novost`.
6. Откат: `ZERNE_ENGINE_ENABLED=0`; вернуть `model.zrn` из `model.zrn.bak` или переобучить.

## Обновление и версии

Правило версий: изменение архитектуры/формата/набора признаков — major; изменение меток/гиперпараметров/правил обучения без смены формата — minor; правка документации/тестов — patch. После изменения watched-файлов (`sortpost.py`, `net.py`, `linear.py`, `grains.py`, `corpus.py`, `engine.py`, `filter.py`, `hook.py`, `cleaning.py`, `retrain.py`, `scripts/zerne_train.py`) поднять версию:

```powershell
.\venv\Scripts\python.exe scripts\neural_catalog.py bump zernosp minor --note "что изменилось"
.\venv\Scripts\python.exe scripts\neural_catalog.py hash zernosp
```

Затем пройти `pre-commit`/CI (гейт `scripts/neural_nets_gate.py`), обновить эту карточку и запись в `neural_nets/catalog.json`; обновление модели/версии отправить в Мозг письмом.

## Ограничения

Тема — только у `publish`; `hold` — честное «не знаю»; качество упирается в шум меток (~86 % согласия учителя); онлайн-дообучение только на ошибке, шаг 0.01; свои вердикты (`source=zerne`) сеть не дообучают.
