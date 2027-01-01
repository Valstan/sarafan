# ZernoDC — категоризация сообществ Discovery

**Версия:** 1.0.0 · **Статус:** prod · **Формат модели:** `zernodc/1`

## Назначение

Категория сообщества-донора в Discovery (17 категорий: 16 AI + `union`), softmax по признакам названия, описания и последних постов. Включён `DISCOVERY_ENGINE=zerne`.

## Модель и версия

- файл: `classifier_run/zerne/discovery.zrn` (1 252 557 Б, sha256 `fca8b853c1f693939189644b2825ad6d1e1fa11be4593e75134916f96a3089f9`);
- формат `zernodc/1`, 2^17 корзин, калибровка уверенности по отрыву top1−top2;
- исходники: `modules/classifier/zerne/discovery.py`, `scripts/zerne_discovery_train.py`, интеграция `modules/discovery/ai_categorizer.py`, тест `tests/test_classifier/test_zerne_discovery.py`.

## Обучение

Корпус — `communities`/`community_candidates` с категориями; стратифицированный разрез fit/calib/holdout. Команда:

```powershell
.\venv\Scripts\python.exe scripts\zerne_discovery_train.py
```

Замер 31.12.2026: holdout 622 сообщества, точность 69,1 %; верхние 10 % по отрыву — 96,8 %, 20 % — 98,4 %; модель 17 × 2^17 × 2 байт = 4,46 МБ int16-весов, файл ~1,25 МБ.

## Развёртывание

1. Python 3.12, инференс stdlib.
2. Модель в `classifier_run/zerne/discovery.zrn` (или `ZERNE_DISCOVERY_MODEL_PATH`).
3. Env: `DISCOVERY_ENGINE=zerne`.
4. Перезапустить `setka-celery-worker`, `setka-celery-worker-wave`, `setka`; health 200; проверить `discovery-recheck-nightly`.
5. Откат: `DISCOVERY_ENGINE=minimax`.

## Обновление и версии

Major — смена формата/числа категорий; minor — новые метки/гиперпараметры; patch — документация/тесты. После правок `discovery.py`/`scripts/zerne_discovery_train.py` — `neural_catalog.py bump zernodc ...` + `hash`, затем гейт и карточка.

## Ограничения

Метки `communities.category` шумные/legacy; точность ~71 % — подсказка модератору, не автозамена; `is_info_page` не предсказывается; порог дрейфа `ZERNE_DISCOVERY_DRIFT_THRESHOLD=90`.
