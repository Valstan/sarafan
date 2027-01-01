# ZernoAJ — судья рекламных заявок ad_cabinet

**Версия:** 0.1.0 · **Статус:** prod · **Формат модели:** `zernoadj/1`

## Назначение

Заменяет LLM-судью `ad_cabinet` в серой зоне алгоритма (0 < score < 3): отвечает `is_ad` — предлагает ли автор коммерческое размещение. Включён `AD_NEURAL_MODE=assist`, `AD_NEURAL_ENGINE=zerne`.

## Модель и версия

- файл: `classifier_run/zerne/adjudge.zrn` (91 589 Б, sha256 `4aab67bc2bbd7fc6fe7b53b98ddfad8ffe8643406cb1e742e5d229964e6f2da6`);
- формат `zernoadj/1`, 2^18 корзин, бинарная голова `ad`/`not_ad`;
- признаки: текст (FeatureSpace ZernoSP) + `score` (0..9) + категории причин (контакт/ссылка/оффер/коммерческий скор/разбор сети);
- исходники: `modules/classifier/zerne/adjudge.py`, интеграция `modules/ad_cabinet/neural_classifier.py` + `classifier.py`, `scripts/zerne_adjudge_train.py`, тест `tests/test_classifier/test_zerne_adjudge.py`.

## Обучение

Корпус — `ad_requests` `inbound_dm` (метка по `route`) + последние `ad_network_verdicts` (`ad_request` → ad, `regular`/`trash` → not_ad, `hold` исключён; вес оператора 2.0, положительный вес 3.0), 878 строк. Команда:

```powershell
.\venv\Scripts\python.exe scripts\zerne_adjudge_train.py --model classifier_run\zerne\adjudge.zrn --report logs\zerne_adjudge_report.json
```

Holdout 176: accuracy 90,3 %, precision 47,8 %, recall 68,8 %; серая зона 21: tp 3, tn 16, fp 0, fn 2 (accuracy 90,5 %, precision 100 %, recall 60 %). P309.

## Развёртывание

1. Модель в `classifier_run/zerne/adjudge.zrn` (или `ZERNE_ADJ_MODEL_PATH`).
2. Env: `AD_NEURAL_MODE=assist`, `AD_NEURAL_ENGINE=zerne`.
3. Перезапустить `setka-celery-worker` (предложка) и `setka-celery-worker-ads` (входящие ЛС); health 200.
4. Откат: `AD_NEURAL_ENGINE=llm` (старый LLM-путь) или `AD_NEURAL_MODE=off`.
5. Нет модели/низкая уверенность <60 → `None`, решает алгоритм (fail-open).

## Обновление и версии

После правок `adjudge.py`/`scripts/zerne_adjudge_train.py` — `neural_catalog.py bump zernoaj ...` + `hash`, переобучить/проверить серую зону, обновить карточку/P309.

## Ограничения

Метки `route` — решения алгоритма, не оператора; серая зона мала (P309); `assist` только добавляет заявки, не ветошит алгоритмичные; не ведёт переписку и не судит предложки сети (`AD_NETWORK_ENGINE=algo`).
