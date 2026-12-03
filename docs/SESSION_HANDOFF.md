# Session Handoff

> Sticky-note для непрерывности между сессиями разработки SETKA. Перезаписывается через [`/close_session`](../.claude/commands/close_session.md) — историю смотри через `git log --follow -- docs/SESSION_HANDOFF.md`.

**Status:** ACTIVE
**Updated:** 2026-12-03 (вечер, 18:00)
**Branch:** `origin/main` = `ecc6a6a` (PR #1388 слит — этот handoff; PR #1387 — факты первой раскатки + исправление про `city`/`city_id`). Живое дерево машины — `chore/stand-live-2026-12-02`, **на origin** (`origin/chore/stand-live-2026-12-02`), подтянуто до `main` merge-коммитом `7f78682`; содержимое дерева = `origin/main` (дифф пуст).
**Last release in prod:** боевой контур — **локальная Windows-машина владельца**. Health 200 (проверено 18:00). Активных регионов **84**, публикаций за 24 ч — **801**, очереди (celery/digest/agent) — **0**, wave — **2**, волны в работе: apastovsky, arbazh, arsk. Память: свободно **1,7 ГБ из 15,8** (занято 89 %). PostgreSQL 5433 (S4U, сессия 0), Redis, VK-бот, приём радара, туннель витрины — Running.

---

## Текущая нитка

**Первая раскатка Марий Эла — 3 из 4 групп готовы, публикация по ним ещё не включена.** Под VALSTAN созданы три группы, ключи выпущены со всеми 7 правами и заведены в боевую БД, предложка и город проставлены и подтверждены пробой. Дальше — четвёртая группа под MAMA (её ключ выпускает MAMA, нужен вход владельца) и включение регионов (гейт #025, ответа владельца нет).

1. **Группы созданы, оформлены, ключи в БД** — 03.12, под VALSTAN:

   | Группа | id | Адрес | Ключ | Предложка | Город |
   |---|---|---|---|---|---|
   | МАРИЙ ЭЛ - ИНФО | `club243936610` | `mari_el_info` | `COMM_243936610` ✅ | ✅ `can_suggest=1` | Йошкар-Ола (59) ✅ |
   | МАРИ-ТУРЕКСКИЙ - ИНФО | `club243936917` | `mari_tureksky_info12` | `COMM_243936917` ✅ | ✅ `can_suggest=1` | Мари-Турек (1051021) ✅ |
   | НОВОТОРЪЯЛЬСКИЙ - ИНФО | `club243936985` | `novotoryalsky_info12` | `COMM_243936985` ✅ | ✅ `can_suggest=1` | Новый Торъял (8780) ✅ |

   Все три: `type=group`, тематика «Городское сообщество», `wall=2`, «Сообщения сообщества» включены (дефолт ВК), подписаны. Ключи в боевой БД: `community_id`, **все 7 прав** (docs, manage, market, messages, photos, stories, wall), `is_active=true`, `validation_status=valid`, `user_info` — группа/адрес/тип/тематика. **Значения токенов в чат, лог и git не попадали** (буфер обмена → файл → скрипт → файл удалён).
2. **Капчи не было** на третьей группе подряд — «капча на 4-й подряд» пока держится, 4-ю группу под VALSTAN не создаём.
3. **Город ставится программно** — `groups.edit(city=…)` community-ключом. Канон, где было «программно никак», исправлен: [`docs/ops/group-setup-probe.md`](ops/group-setup-probe.md).
4. **Канон дополнен** — P289 (решение владельца: VALSTAN + MAMA, 6/сутки, владелец = создатель, ключ со всеми 7 правами), чек-лист активации, инвентаризация порции, ROADMAP §1, журнал раскатки, письмо мозгу (два письма 03.12).
5. **Регионы готовы к активации** (dry-run `activate_regions.py`): `mari_tureksky` ✅ (пул 43), `novotoryalsky` ✅ (пул 44). `mari_el_obl` ⛔ — **пул субъекта пуст** ([P290](pending/P290-subekt-mari-el-bez-pula.md)).

## Следующий шаг

1. **МОРКИНСКИЙ - ИНФО под MAMA** (пул 67 — крупнейший). Ключ группы выпускает **MAMA**, а в панельном браузере залогинен только VALSTAN. Два пути, оба за владельцем:
   - открыть в панельном браузере «Вход по QR-коду» (меню аватара справа; при узкой панели 639 px аватар кликабелен после горизонтального скролла вправо) — тогда агент доведёт группу сам;
   - либо владелец создаёт группу и выпускает ключ у себя в Chrome и кладёт значение в `temp/comm_token_morkinsky.txt` — **в чат не класть**.
   Оформление после создания: предложка «Все пользователи», город `groups.edit(city=8252)` (Морки), VALSTAN — **администратором** (не владельцем), ключ — все 7 прав, затем запись в БД.
2. **Активация — гейт #025, нужен явный «да» владельца в том же ходе** (карточка «Включаем марийские районы в работу?» осталась без ответа). Команды:
   ```
   .\venv\Scripts\python.exe scripts\activate_regions.py mari_tureksky=243936917 novotoryalsky=243936985 --apply
   .\venv\Scripts\python.exe scripts\setup_groups.py --apply --regions mari_tureksky novotoryalsky
   ```
   `mari_el_obl` в этот заход **не входит** — пул субъекта пуст, сводки выйдут пустыми (P290).
3. **Замер 3+3 на 04.12** — создать 3 группы под MAMA (нужен вход под MAMA), записать факт: где пришла капча. Таблица — в [`docs/ops/region-activation-checklist.md`](ops/region-activation-checklist.md); строка будильника на 04.12 в `docs/TICKLER.md`.

## Контекст

- **План:** отдельного плана нет; рабочая инструкция — [`docs/ops/region-activation-checklist.md`](ops/region-activation-checklist.md), факты по группам — [`docs/regions/mari-el-batch1-inventory.md`](regions/mari-el-batch1-inventory.md).
- **Связанные коммиты сессии:** `5827fde`, `545655b`, `7177916` (PR #1387 → `3f0a954`).
- **Прод:** health 200, 84 активных региона, 807 публикаций за 24 ч, очереди пусты, память 2,4 ГБ свободно.
- **Открытых PR:** нет; этот handoff уехал doc-only PR #1388 → `ecc6a6a` (`git log --oneline -3 origin/main`).
- **Письма мозгу за 03.12 (7):** `potolki-fajlov-pamyati-podnyaty`, `nochnaya-pola-sarafan-pomnite-granicu`, `pribor-nochnogo-sreza-ne-videl-svoey-polomki`, `erratum-token-valstan-zhivoy-v-bd`, `answer-mama-tolko-v-bd`, `reshenie-vladeletsya-novyh-soobshchestv`, `fakty-pervoy-raskatki-mari-el`.

## Failed approaches (этой нитки)

- **`groups.edit(city_id=…)`** — `ok=1`, поле молча не применяется. Живое имя — `city`. Вывод дороже находки: «поле не применяется» ≠ «поля нет в API» — **после пробы поля перечитывать само поле, а не доверять `ok`**.
- **`groups.edit` с user-токеном** — `error 3 Unknown method`: управление сообществом отдаёт только community-ключу.
- **Город через UI** (селектор в настройках группы) — ввод не фильтрует список, значение обнуляется без выбранной опции. **Не тратить на это время** — город ставится API.
- **`groups.get` у ВК отдаёт кеш** — проверять через `groups.getById`.
- **`query kind="semantic"` не видит iframe** — использовать `kind="editable"` / `kind="dom"`.
- **Локальный HTTP-приёмник для токена из браузера** — `page.evaluate` блокирует запросы к `127.0.0.1`. Рабочий путь: буфер обмена → файл → скрипт.
- **«Два push'а на ключ»** — в каноне так записано, 03.12 хватило **одного**. Рассчитывать на худший случай, но второго не ждать.
- **Значение токена в чат** — нельзя ни при каких условиях: буфер обмена → `temp/*.txt` → `temp/add_community_token_1203.py` → файл удаляется.
- **`bash` на этой машине — заглушка WSL** (код 1, «WSL не установлен»); Git Bash — `C:\Program Files\Git\bin\bash.exe`. Полный `pytest` на Windows падает в очистке temp-каталога (`WinError 5`) — прогонять с `--basetemp` внутри репозитория.
- **Проба `city_id` 29.08 вынесла приговор всему `groups.edit`** — неверно; вывод был по не тому имени параметра.

## Открытые вопросы для пользователя

1. **Активация марийских районов** — карточка «Включаем марийские районы в работу?» без ответа; гейт #025 не открыт, `--apply` не выполнялся.
2. **МОРКИНСКИЙ под MAMA** — нужен вход под MAMA (QR в панельном браузере) или группа+ключ, сделанные владельцем у себя в Chrome.
3. **Пул субъекта `mari_el_obl`** — отдельное решение: какие сообщества считать источниками областного региона ([P290](pending/P290-subekt-mari-el-bez-pula.md)). Без него субъектный регион не активировать.
4. **Токен раздела КАРМАНА `SARAFAN`** — без него не видим задания владельца из раздела ([P286](pending/P286-razdel-karmana-sarafan-ne-chitaetsya.md)).
5. **Гейт сверки значений env ↔ БД** ([P288](pending/P288-env-i-bd-razoshli-po-znacheniyam-vk-tokenov.md), п. 1) — открыт, ждёт ответа мозга: `scripts/stand_canon_gate.py` или отдельный `scripts/check_vk_tokens_sync.py`.

## Не забыть (low-priority)

- **`usage_type`** — легаси-колонка `vk_tokens`: в модели не отображена, кодом не читается (NULL у 90 из 92 строк, включая все community-ключи). Community-токены выбираются по `community_id` + `is_active`.
- **Изоляция теста** `test_pick_healthy_read_token_skips_dead_and_cooldowns_it` — падает в полном прогоне, когда рядом живой стенд; тест пишет cooldown в **живой** Redis и состояние протекает между прогонами (тело [P278](pending/P278-test-rotacii-tokena-zavisit-ot-zhivogo-redis.md)).
- **Потолки памяти — сторожем:** `scripts/pending_gate.py` (индекс PENDING 100 КБ, строка — указатель), `scripts/memory_ceilings_gate.py` (handoff 16 КБ, журнал закрытого 300 КБ). Оба — в pre-commit и в CI.
- **Рабочие деревья `.claude/worktrees/`:** `gate-main`, `gate-recovery`, `pr1361`, `pr1362`, `pr1365`, `base-check`, `canon-1203` (мой), `fix-digest-engine`, `gate-check`, `p417-baseline`, плюс `D:\valstan\REPO\sarafan-wt-tunnel`. Удаление требует интерактивного подтверждения: `git worktree remove --force <путь>`.
- **Логи юнитов обнуляются на каждом старте** ([P257](pending/P257-logi-yunitov-obnulyayutsya-pri-restarte.md)); журнал движка `logs/neural_usage.jsonl` живёт отдельно и копится.
- **Ночной срез:** `stand-night-cut-prepare` 19:45, `stand-night-cut-verdict` 23:55, `stand-night-cut-catchup` 06:05 (расписание beat).
- **SSL через прокси** — провалы публикации продолжаются (`SSLEOFError` на `wall.post`): в покое прокси отвечает 8/8, напрямую — 4/4, то есть дело в поведении под нагрузкой; замер под нагрузкой — за владельцем.
- **Проверка Telegram-канала** — путь отправки живой, но доходит ли алерт до чата владельца — не проверено.

---

> Если читаешь это в начале новой сессии — обнови через `/close_session` в конце. **Не аккумулируй history тут** — она в `git log --follow -- docs/SESSION_HANDOFF.md`.
