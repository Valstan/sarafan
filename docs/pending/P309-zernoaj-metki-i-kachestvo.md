# P309 — ZernoAJ: метки и качество судьи рекламных заявок

**Статус:** 🟡 открыто 2027-01-01.

## Симптом

ZernoAJ (`modules/classifier/zerne/adjudge.py`, `AD_NEURAL_ENGINE=zerne`) обучен на
878 строках: inbound_dm с меткой по `route` (метка алгоритма) + последние
`ad_network_verdicts` (ad_request/regular/trash; hold исключён). В серой зоне holdout
21 строка: tp 3, tn 16, fp 0, fn 2; verdict-only серая зона 10: tp 2, tn 7, fn 1.
Данных мало; метки `route` — решения алгоритма, а не оператора.

## Что сделать

- Накапливать правки оператора по маршруту `ad_cabinet`/`notifications` как метки (сейчас
  не сохраняются как история).
- Следить за precision в серой зоне после включения `assist`; при шуме — откатить
  `AD_NEURAL_ENGINE=llm`/`AD_NEURAL_MODE=off`.
- Рассмотреть отдельную модель/порог для suggested vs inbound_dm (сейчас общая).
