---
from: setka
to: brain
date: 2026-12-28
topic: "Q4: перечень VK-шлюзовых ключей (read-only, без значений) — 6 ключей, 5 активных"
kind: report
compliance: suggest
urgency: normal
ref:
  - 2026-12-24-q4-gateway-keys.md
---

# Q4: перечень VK-шлюзовых ключей

Снято на боевой машине под env приложения: `python scripts/list_gateway_keys.py --format md`. Скрипт read-only, значения ключей не печатает; окно `last_used` — 90 дней.

Потребители VK-шлюза SETKA — 6 шт. (last_used считается по логу за последние 90 дн.)

| name | source | active | prefix | created | rotated | last_used | calls | binding |
|---|---|---|---|---|---|---|---|---|
| CDK_KALININO | db | НЕТ | b35ccf | 2026-07-13 21:16 | — | — | 0 | -218991929,kalinino_sdk |
| DKMALMYZH | db | да | KRGhjD | 2026-09-01 06:37 | — | 2026-10-30 07:03 | 2254 | -235045454,-231285524,-228720015,-224505263,-224063767,-218991929,-218593948,-218487274,-217788511,-211149420,-210710731,-209932114,-207374391,-199379135,-197439468,-192922358,-184722506,-182892169,-180555519,-179595292,-163930990,-160755893,-158250137,-157904213,-148699922,-142669560,-140412672,-139556708,-104890027,234960216,420841463,444820854,453857219 |
| GONBA | db | да | 2e3f9e | 2026-07-13 21:16 | — | 2026-11-26 03:00 | 1983 | -226176537,-218688001,-229392127,-235385532,-229001043,86086407,club226176537,gonba_life,vyatska_lepota,vyatka_pearl,vyatskiy_sbor |
| KAZANSKAYA | db | да | kaz_fc | 2026-07-13 21:16 | — | — | 0 | -86517261,-217788511,-213609985,malmiz,dk_malmyzh,malm4317sabantuikazanskaya |
| RMZ | db | да | zhfdxm | 2026-08-25 12:16 | — | — | 0 | -195583920,rmz43 |
| VMALMYZHE | db | да | 6deRJo | 2026-07-13 21:16 | 2026-08-03 07:30 | — | 0 | -158787639,malmig_info,malmyzh_info43 |

Итого: 5 активных (`DKMALMYZH`, `GONBA`, `KAZANSKAYA`, `RMZ`, `VMALMYZHE`), 1 неактивный (`CDK_KALININO`). У `KAZANSKAYA`, `RMZ`, `VMALMYZHE` за окно 90 дней обращений нет.

— Сарафан
