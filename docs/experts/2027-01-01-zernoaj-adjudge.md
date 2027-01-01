# Разбор задания: ZernoAJ — локальный судья рекламных заявок (2027-01-01)

**Промт:** замечание владельца в чате (01.01.2027): «хорошо, делай следующую нейросеть под следующую дыру» (продолжение списка после ZernoSP/ZernoDC/ZernoCV; «продолжай»).
**Маршрут:** сложная задача

## Разбор (координатор)
- [координатор] Суть: следующим узлом из списка идёт нейросетевой судья рекламных заявок `ad_cabinet` (`modules/ad_cabinet/neural_classifier.py`): LLM-путь не работает, `AD_NEURAL_MODE` выключен, серую зону решает алгоритм.
- [координатор] Что должно измениться: локальная бинарная микросеть ZernoAJ (`is_ad`) для серой зоны, интеграция в `neural_classifier.judge` через `AD_NEURAL_ENGINE=zerne`, обучение на лейблах `ad_requests`/`ad_network_verdicts`, тесты и документация.
- [координатор] Критерии приёмки: локальный судья возвращает `is_ad`/уверенность в серой зоне; при отсутствии модели/низкой уверенности — алгоритм (fail-open); измеримое качество на holdout; откат переменной окружения.
- [координатор] Границы: `modules/classifier/zerne/adjudge.py`, `modules/ad_cabinet/neural_classifier.py`, `modules/ad_cabinet/classifier.py`, `scripts/zerne_adjudge_train.py`, тесты, docs. НЕ делаем: переписку с автором, судью рекламной сети `ad_network` (там свой контур), изменение алгоритмического детектора.
- [координатор] Риски: метки из `route` — решения алгоритма, а не оператора; серая зона мала; `assist` только добавляет заявку, не ветошит алгоритмичные (риск ложных заявок в кабинете, оператор видит).

## Что уже знаем по теме (опыт проекта)
- `modules/ad_cabinet/neural_classifier.py`: судья серой зоны, `AD_NEURAL_MODE` off по умолчанию, `headless.chat` (MiniMax/DeepSeek) — мёртв; контракт `{"is_ad", "confidence", "reason"}`.
- `modules/ad_cabinet/classifier.py`: алгоритм (score ≥ 3 или base_is_ad), серая зона = не base_is_ad и 0 < score < 3; `neural.judge` вызывается только в ней.
- Данные: `ad_requests` inbound_dm 777 (route ad_cabinet/notifications), `ad_network_verdicts` 257 вердиктов (194 последних на заявку; outcome ad_request/regular/trash/hold); `ad_network_engine=algo` работает — это другой контур.
- ZernoSP/ZernoDC/ZernoCV: линейные микросети, stdlib, int16, время-разрез; `ZernoCV` — 01.01.2027 PR #1492.

## Факты (разведчик)
- [разведчик] `ad_cabinet` сканер предложки и DM-сканер зовут `classifier.classify`; `ad_requests` хранит `text_snapshot`, `score`, `reasons_json`, `route`, `status`, `origin`; `ad_network_verdicts` — `ad_request_id`, `outcome`, `source`, `reason`.
- [разведчик] При включённом судье `judge` проверяет `already_judged` (Redis 30 суток), зовёт движок, требует `confidence >= 60`, разбирает JSON; при отказе возвращает `None` → решает алгоритм.
- [разведчик] Обучение: 878 строк (inbound_route 630 false/59 true, verdict 173 false/16 true), серая зона 157; алгоритм-score пересчитывается тем же `classifier.classify` с `AD_NEURAL_MODE=off`.

## Совет
- [нужность] Да: это последний нейросетевой узел из списка владельца, который был включён на LLM; без него серая зона остаётся на регулярках.
- [эффективность] Одна бинарная голова (2 класса) + текст + score/причины; модель ~0,09 МБ; `AD_NEURAL_ENGINE` переключает движок, старый LLM-путь остаётся откатом; режим `assist` безопаснее `assist_veto`.
- [шут] Идеи → применимое: «судья не должен молча пропадать» — `None`/ошибка → алгоритм; «не путать рекламу с поздравлением» — признаки текста и score; «без вето» — `assist`.
- [координатор] Решение совета: обучить ZernoAJ на 878 строках с положительным весом 3.0; включить `AD_NEURAL_ENGINE=zerne` + `AD_NEURAL_MODE=assist`; качество в серой зоне 90,5 % / precision 100 % на малой holdout-выборке; риск ложных заявок — в P309.

## Стоимость совета
- Роли и форма: переключение ролей в одной сессии (координатор, разведчик, критик, тестер, совет — 3 роли).
- Время: один заход 01.01.2027.
- Аккаунты движка: не заняты (локальная модель, stdlib).

## План
- [координатор] 1. `modules/classifier/zerne/adjudge.py`: `AdJudgeFeatureSpace`, `AdJudgeNet`, формат `zernoadj/1`.
- [координатор] 2. `scripts/zerne_adjudge_train.py`: labels inbound_route + verdicts, score/reasons, время-разрез, отчёт.
- [координатор] 3. `modules/ad_cabinet/neural_classifier.py`: `AD_NEURAL_ENGINE=zerne`, `judge(score, reasons)`, fail-open; `classifier.py` передаёт score/reasons.
- [координатор] 4. Тесты `tests/test_classifier/test_zerne_adjudge.py`; полный `pytest tests/ -q`.
- [координатор] 5. Документы: `docs/ZERNO.md` §15, `docs/PROJECT_LENS.md`, P309, разбор.

## Что сделал программист
- [программист] Созданы `modules/classifier/zerne/adjudge.py`, `scripts/zerne_adjudge_train.py`; изменены `modules/ad_cabinet/neural_classifier.py`, `modules/ad_cabinet/classifier.py`; добавлены тесты ZernoAJ.
- [программист] Модель обучена на 878 строках (holdout 176): accuracy 90,3 %, precision 47,8 %, recall 68,8 %; серая зона 21: tp 3, tn 16, fp 0, fn 2 (accuracy 90,5 %, precision 100 %, recall 60 %); verdict-only серая зона 10: tp 2, tn 7, fn 1.

## Вердикт критика
- [критик] По коду: блокеров нет; при отсутствии модели/ошибке судья возвращает `None` — алгоритм не ломается; старый LLM-путь сохранён и выбирается `AD_NEURAL_ENGINE=llm`; `assist` не ветошит алгоритмичные заявки.
- [критик] По плану: план выполнен; ограничения меток и качества — P309.

## Стенд (тестер)
| Ситуация | Результат | Примечание |
|---|---|---|
| Серая зона, локальная модель есть | `is_ad`/уверенность; ниже 60 — алгоритм | тесты `test_zerne_adjudge.py` |
| Модели нет | `None` → алгоритм | fail-open |
| Holdout 176 | accuracy 90,3 %, precision 47,8 %, recall 68,8 % | серая зона 21: 90,5 % / 100 % / 60 % |
| Verdict-only серая зона | 10 строк: tp 2, tn 7, fn 1 | метки ad_network |

## Приёмка
- [координатор] PR: #1493 (ветка `feat/zernoaj-adjudge`) · гейт: pre-commit зелёный / pytest — 6000 passed, 37 skipped, 1 известный локальный fail (WSL) / CI `test (3.12)`.
- Что ушло в опыт проекта: `docs/ZERNO.md` §15, `docs/PROJECT_LENS.md`, P309, этот разбор.
- Решение, которое осталось за человеком: оставлять ли `AD_NEURAL_MODE=assist` в бою с учётом precision в серой зоне и малого объёма меток (P309).
