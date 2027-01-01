# Pending follow-ups

Открытые задачи, техдолги и идеи проекта SETKA. **Свежее сверху.**

**Приоритеты:**
- 🔴 **блокер** — прод сломан / нельзя двигаться дальше / безопасность
- ⏳ **в процессе** — начато, не дозавершено
- 🟡 **техдолг** — работает, но «костыль» / непрозрачно / повторение боли
- 🟢 **идея** — улучшение качества жизни, не критично

**Метки старения** ([pool #033](../../brain_matrica/cross-project-ideas/ideas/033-deferred-backlog-aging-retriage.md), директива brain 2026-06-09): у **открытых** пунктов — компактный тег `⏱ YYYY-MM-DD · snooze N · статус`, где дата = когда добавлено, snooze = сколько раз сознательно отложено, статус:
- `fresh` — < 14 дней;
- `watch` — 14–30 дней или ждёт известного внешнего события (указать какого);
- `stale` — > 30 дней или snooze ≥ 3 → **обязан всплыть на `/start`** с ре-триажем тремя исходами: возобновить / переформулировать под текущий код / выкинуть (с причиной);
- `parked` — сознательно отложено до явного условия (указать условие); не считается гниющим, пока условие не наступило.

Исторические закрытые (~~strikethrough~~) записи тегами не размечаем. У пунктов без тега возраст оценивается по датам в тексте.

**Строка индекса — указатель, а не отчёт.** Формат строки: номер · заголовок-симптом ·
ссылка на тело · тег старения. **Состояние записи в индекс не пишется** — оно живёт в теле
записи ([D-097](https://github.com/Valstan/brain_matrica/blob/main/adr/0013-memory-layout-index-plus-chunk-files.md)):
меняем состояние **в теле**, в индекс — только тег (`⏱ дата · snooze N · статус`). Ротация
23.11.2026: подробности (≈20 КБ) уехали из индекса в тела 74 записей, индекс ужат с 50 961 Б
до 29 781 Б при потолке гейта 51 200 Б; перенесённое состояние помечено в теле секцией
`## Состояние на <дата> (перенесено из индекса при ротации)`.

> ⚠️ **Почему индекс снова вырос после ротации (разбор 30.11.2026, промт КАРМАНА #339).**
> Ротация 23.11 ужала индекс до 29 781 Б — и за неделю он снова дошёл до 49 892 Б. Причина
> не в новых записях, а в **своде состояния обратно в заголовок строки**: сессия, которая
> обновляет запись, дописывает новый факт прямо в строку индекса (там он виден без чтения
> тела) — и строка-указатель снова становится строкой-отчётом. Проверено: у **68 из 70**
> сжатых заголовков это состояние **уже было в теле** записи — индекс просто дублировал
> тело, а не нёс новое. Ничего не мешало: гейт считал строки и ловил потолок, но не проверял,
> что строка осталась указателем. Отсюда два правила:
> 1. **заголовок строки — короткий симптом-якорь** (номер · что сломалось), без дат, решений
>    и обоснований; всё это — в теле;
> 2. **гейт теперь ловит превращение указателя в отчёт:** заголовок строки индекса длиннее
>    240 Б — красный гейт ([`scripts/pending_gate.py`](../scripts/pending_gate.py)). Без этого
>    сжатие повторится через месяц.
>
> Сжатие 30.11.2026: индекс 49 892 → **36 183 Б** (−13 709 Б) при потолке гейта
> 51 200 Б; перенесено в тела 2 записи (P124, P235 — там состояния не было), 68 записей
> уже несли состояние в теле. Потолок 42 000 Б — не цель, а красная черта: между правкой
> индекса и красным гейтом должен быть зазор, а не гонка.
>
> 📏 **Потолок индекса поднят 03.12: 51 200 → 102 400 Б** (мандат brain от 30.11,
> D-265: «потолки служебных файлов памяти подняты» — решение владельца). Число живого
> индекса при этом прежнее (≈39 КБ) — подняли потолок, а не размер файла. Правило
> «строка — указатель, а не отчёт» (240 Б на заголовок) **не тронуто**: больший потолок
> не отменяет форму. Потолки остальных файлов памяти (handoff 16 КБ, журнал закрытого
> 300 КБ) держит отдельный сторож — [`scripts/memory_ceilings_gate.py`](../scripts/memory_ceilings_gate.py);
> у каждого файла свой хозяин, иначе одно правило живёт в двух местах с разными числами.

> ⚠️ **Тег — ручной текст, он не пересчитывается сам.** Ре-триаж 2026-07-27 нашёл девять секций со
> статусом `fresh` и датой месячной давности: работа в них была давно закончена, но тег никто не
> тронул, и `/start` месяц докладывал их как «протухшее». Если не чинить — сигнал старения тонет в
> постоянном шуме ровно тогда, когда протухнет что-то настоящее. **Правило:** статус пересчитывается
> при каждом касании секции; если открытым остался только чужой шаг (проверка владельцем, ответ
> проекта, решение по scope) — это `parked` с явным условием расконсервации, а не `fresh`.
> Сам чужой шаг переносится в [«Пакет браузер-верификаций владельцем»](pending/P005-paket-brauzer-verifikaciy-vladelcem.md),
> чтобы завершённая секция не висела открытой ради одной строки.

При закрытии — описательный commit message и/или PR description заменяют старую запись в DEV_HISTORY ([ADR-0001](adr/0001-archive-dev-history.md)). В этом файле — пометь строку `~~strikethrough~~` с короткой ссылкой «закрыто в PR #N» или просто удали. Деталей не хранить — они в `git log` + `gh pr view <N>`. Исторические ссылки на `DEV_HISTORY.md` ниже не правим — они указывают на снимки в `git show HEAD:docs/DEV_HISTORY.md` соответствующего периода.

---

## 🔴 Блокеры
- **P296** [🔴 Троттлинг вендора 1400011431 блокирует выдачу КАРМАНА](pending/P296-vendor-trottling-blocks-karman-issuance.md) · `вчера 2026-12-15 · snooze 0 · fresh`


- **P289** [🔴 Раскатка групп: VALSTAN и MAMA, MAMA владеет — права не передаются; риск заморозки MAMA принят](pending/P289-vladelenie-novyh-soobshchestv-mama.md) · `⏱ 2026-12-03 · snooze 0 · fresh`
- **P288** [🔴 env и БД разошлись по значениям VK-токенов: протухший секрет в env выдавали за отозванный аккаунт владельца](pending/P288-env-i-bd-razoshli-po-znacheniyam-vk-tokenov.md) · `⏱ 2026-12-03 · snooze 0 · fresh · гейт env ↔ БД сделан: scripts/check_vk_tokens_sync.py + /check`
- **P287** [🔴 Прибор ночного среза не читал журнал публикаций — своя петля вместо общей, отказ глотался](pending/P287-pribor-nochnogo-sreza-ne-chital-zhurnal-publikaciy.md) · `⏱ 2026-12-03 · snooze 0 · fresh`
- **P286** [🔴 Раздел КАРМАНА `SARAFAN` не читается — нет токена раздела, задания владельца мы не видим](pending/P286-razdel-karmana-sarafan-ne-chitaetsya.md) · `⏱ 2026-12-03 · snooze 0 · fresh`
- **P285** [🔴 Ночная полоса Мозга держит ~5 ГБ памяти боевой машины ровно в час наших волн](pending/P285-nochnaya-pola-mozga-est-pamyat-boevoy-mashiny.md) · `⏱ 2026-12-03 · snooze 0 · fresh`
- **P273** [✅ ~~Слот вечерней волны считается по «succeeded» за 10 минут — гейт красный на ночи, где волны отработали~~ — закрыто в PR #1442](pending/P273-slot-volny-schitaetsya-po-uspehu-za-10-minut.md) · `⏱ 2026-12-22 · snooze 0 · closed`
- **P276** [✅ ~~Рестарт юнита не работает: веб остался старым (сессия 0), beat не поднимался~~ — закрыто в PR #1444](pending/P276-restart-yunita-v-sessii-0-ne-rabotaet-web-ostalya-starym.md) · `⏱ 2026-12-02 · snooze 0 · closed`
- **P274** [✅ ~~PostgreSQL не стартует под S4U-задачей — переведён на Interactive~~ — закрыто в PR #1458](pending/P274-boevoy-postgresql-ne-perezhivaet-perezagruzku-mashiny.md) · `⏱ 2026-12-27 · snooze 0 · closed`
- **P242** [🔴 Штатный ежедневный бэкап боевой базы падал и оставлял пустые файлы](pending/P242-ezhednevnyj-bekap-boevoj-bazy-sloman.md) · `⏱ 2026-11-26 · snooze 0 · parked`
- **P164** [🔴 OOM вернулся: убит воркер, трижды minimax-code](pending/P164-celery-vorker-ubivaetsya-oom-primerno-raz-v.md) · `⏱ 2026-11-26 · snooze 0 · parked`
- **P163** [🔴 Swap завести НЕЛЬЗЯ изнутри — это контейнер OpenVZ (проверено опытом 2026-09-14)](pending/P163-swap-zavesti-nelzya-iznutri-eto-konteyner-openvz.md) · `⏱ 2026-11-26 · snooze 0 · parked`
- **P158** [📈 Лендинг `/regions/links`: прирост подписчиков и две колонки](pending/P158-lending-prirost-podpischikov-sortirovka-po.md) · `⏱ 2026-08-27 · snooze 0 · parked`
- **P157** [📣 Кабинет рекламодателя — задеплоен и открыт 26.08](pending/P157-kabinet-reklamodatelya-zadeploen-i-otkryt-26-08.md) · `⏱ 2026-08-26 · snooze 0 · parked`
- **P153** [🟡 D-038 — вычистка инфра-деталей сужена сознательно: код и nginx остались](pending/P153-d-038-vychistka-infra-detaley-suzhena-soznatelno.md) · `⏱ 2026-08-25 · snooze 0 · parked`

- **P150** [🔑 D-035 — пилот прод-SSH-ключей из комнаты КАРМАНА](pending/P150-d-035-pilot-prod-ssh-klyuchey-iz-komnaty-karmana.md) · `⏱ 2026-08-25 · snooze 0 · parked`

## ⏳ В процессе

- **P304** [⏳ Адаптивное расписание: пилот на mi/novost — включён, наблюдать за охватами](pending/P304-adaptivnoe-raspisanie-pilot.md) · `⏱ 2026-12-27 · snooze 0 · fresh`
- **P302** [✅ ~~`stop-unit.ps1` считал супервизор лишним экземпляром и снимал его~~ — хвосты закрыты в PR #1440](pending/P302-stop-unit-schital-supervizor-lishnim-ekzemplyarom.md) · `⏱ 2026-12-22 · snooze 0 · closed`
- **P301** [✅ ~~Веб боевого контура не перезапущен после выкачки~~ — веб на новом коде с 22.12](pending/P301-veb-boevogo-kontura-ne-perezapushchen-posle-vykatchki.md) · `⏱ 2026-12-22 · snooze 0 · closed`
- **P297** [⏳ Разбор предложений сети алгоритмом выкачен на боевую машину — ждёт приёмки на живой базе](pending/P297-razbor-predlozheniy-seti-algoritmom-ne-vykachen.md) · `⏱ 2026-12-18 · snooze 0 · fresh`
- **P249** [⏳ Физические шаги после переезда: VPS удалён, DNS на снятом боксе, туннель витрины](pending/P249-fizicheskie-shagi-posle-pereezda-udalit-vps-dns-sosedi.md) · `⏱ 2026-11-27 · snooze 0 · fresh`
- **P230** [🟡 MAX-канал рекламных заявок: карточка с фото и кнопкой ответа + нейросетевой судья](pending/P230-max-kanal-reklamnyh-zayavok.md) · `⏱ 2026-11-20 · snooze 0 · fresh`
- **P225** [⏳ Пилот единого профиля жителя (#386): слой условий услуг + ассистент](pending/P225-pilot-386-usloviya-uslug-i-assistent.md) · `⏱ 2026-11-11 · snooze 0 · fresh`
- **P227** [⏳ Контур MiniMax: источник аккаунтов перенесён на локальный пул (ADR-0029)](pending/P227-minimax-kontur-pul-ak-kuntov-avtochekin.md) · `⏱ 2026-11-24 · snooze 0 · fresh`
- **P228** [⏳ Минимакс-контур: замер доли трафика Кармана — отменён, трафик в локальном пуле](pending/P228-minimax-ves-trahf-i-otchet-karmanu.md) · `⏱ 2026-11-23 · snooze 0 · fresh`
- **P295** [⏳ Источник аккаунтов MiniMax — локальный пул: возврат к Карману и перевыпуск пар токенов](pending/P295-istochnik-akkauntov-lokalnyy-pul.md) · `⏱ 2026-12-14 · snooze 0 · fresh`
- **P235** [🟡 Аудит discovery: MiniMax, три молчаливые поломки](pending/P235-discovery-audit.md) · `⏱ 2026-11-24 · snooze 0 · fresh`



- **P198** [⏳ Татарстан, 11-я порция: Азнакаевский, Альметьевский, Заинский — хвост за владельцем](pending/P198-tatarstan-odinnadtsataya-porciya-aznakaevsky-almetyevsky-zainsky.md) · `⏱ 2026-10-16 · snooze 0 · parked`

- **P199** [⏳ Татарстан, 10-я порция: Лениногорский, Бугульминский, Буинский — хвост](pending/P199-tatarstan-desyataya-porciya-hvost-leninogorsky-bugulminsky-buinsky.md) · `⏱ 2026-10-12 · snooze 0 · parked`
- **P231** [🟡 Татарстан, 13-я порция: Агрызский, Актанышский, Ютазинский — сеть живая](pending/P231-tatarstan-trinadtsataya-porciya-agryzsky-aktanyshsky-yutazinsky.md) · `⏱ 2026-11-20 · snooze 0 · parked`

- **P186** [🟡 Дубль на «Культуре»: vkPostId со слепым минусом — наша часть починена](pending/P186-kultura-double-wrong-sign-vkpostid.md) · `⏱ 2026-09-30 · snooze 0 · parked`
- **P184** [⏳ Татарстан, 6-я порция: Камско-Устьинский, Кайбицкий, Чистопольский](pending/P184-tatarstan-shestaya-porciya-kamsko-ustinsky-kaybitsky-chistopolsky.md) · `⏱ 2026-09-29 · snooze 0 · parked`
- **P169** [⏳ Сторож ленты слеп к региону](pending/P169-storozh-lenty-slep-k-regionu.md) · `⏱ 2026-09-22 · snooze 0 · parked`
- **P144** [⏳ ЕСА врал про время входа — шаг 3 (`prompt`/`max_age`) открыт](pending/P144-esa-vral-pro-vremya-vhoda-shagi-1-2-sdelany-shag.md) · `⏱ 2026-09-18 · snooze 0 · parked`
- **P142** [⏳ D-091 — конвейер публикует на портале сам](pending/P142-d-091-konveyer-publikuet-na-portale-sam.md) · `⏱ 2026-09-14 · snooze 0 · parked`
- **P140** [🖐 Сабантую нужен ingest-приёмник — wiring сделан, ждёт материала и движка](pending/P140-sabantuyu-nuzhen-ingest-priemnik-polovina.md) · `⏱ 2026-09-14 · snooze 0 · parked`
- **P139** [⏳ Татарстан, 4-я порция: Зеленодольск, Лаишево, Елабуга — ждут ключей](pending/P139-tatarstan-chetvertaya-porciya-zelenodolsk.md) · `⏱ 2026-09-17 · snooze 0 · parked`
- **P136** [⏳ Маркировка рекламы (ОРД VK) — кабинет настроен, кода нет (заказ владельца 2026-09-12)](pending/P136-markirovka-reklamy-kabinet-nastroen-koda-net.md) · `⏱ 2026-09-12 · snooze 0 · parked`
- **P135** [⏳ Осенний оффер с личной страницы — 28 ушло, 9 ждут (заказ владельца 2026-09-12)](pending/P135-osenniy-offer-s-lichnoy-stranicy-28-ushlo-9.md) · `⏱ 2026-09-12 · snooze 0 · parked`
- **P132** [⏳ Татарстан: Сабы и Арск публикуют и оформлены](pending/P132-tatarstan-saby-i-arsk-publikuyut-i-oformleny.md) · `⏱ 2026-09-10 · snooze 0 · parked`
- **P130** [⏳ Бюджет вывода DeepSeek — упор в `max_tokens` различается с 10.09 (recommend brain 2026-09-10, G334)](pending/P130-byudzhet-vyvoda-deepseek-upor-v-razlichaetsya-s.md) · `⏱ 2026-09-10 · snooze 0 · parked`
- **P128** [🔎 Аудит кабинетов перед запуском рассылки (заказ владельца 2026-09-07)](pending/P128-audit-kabinetov-pered-zapuskom-rassylki.md) · `⏱ 2026-09-07 · snooze 0 · parked`
- **P124** [📍 Населённых пунктов нет у 61 района из 82 — поисковый индекс без строки мест](pending/P124-naselennyh-punktov-net-u-35-rayonov-iz-41.md) · `⏱ 2026-11-28 · snooze 0 · parked`
- **P121** [🔗 Ссылки и адреса групп: закон введён, переименование через API невозможно (заказ владельца 2026-09-06)](pending/P121-ssylki-i-adresa-grupp-zakon-vveden.md) · `⏱ 2026-09-06 · snooze 0 · parked`
- **P117** [🎛 Программа «Кабинет рекламодателя под ключ» — Этап 0: планировщик предложки (заказ владельца 2026-09-05)](pending/P117-programma-kabinet-reklamodatelya-pod-klyuch-etap.md) · `⏱ 2026-09-05 · snooze 0 · parked`
- **P115** [🔐 ЕСА игнорирует `prompt=login` — и `auth_time` в id_token **выдуман** (recommend brain 2026-09-12, срок 19.09)](pending/P115-esa-ignoriruet-i-v-id-token-vyduman.md) · `⏱ 2026-09-12 · snooze 0 · parked`
- **P114** [🟡 ЕСА не отдаёт `email` порталу — у аккаунта владельца его нет](pending/P114-esa-ne-otdaet-portalu-u-akkaunta-vladelca-ego.md) · `⏱ 2026-09-04 · snooze 0 · parked`
- **P111** [🎪 Казанская — второй приёмник конвейера: конфиг готов, ждёт grant'а](pending/P111-kazanskaya-vtoroy-priemnik-konveyera-konfig.md) · `⏱ 2026-09-04 · snooze 0 · parked`
- **P109** [📋 Список кабинетов клиентов с номером — сделан; ВК-бот-дублёр кабинета — план](pending/P109-spisok-kabinetov-klientov-s-nomerom-sdelan-vk.md) · `⏱ 2026-09-02 · snooze 0 · parked`
- **P108** [🔑 Вход владельца в кабинет клиента — сделан (заказ владельца 2026-08-31)](pending/P108-vhod-vladelca-v-kabinet-klienta-sdelan.md) · `⏱ 2026-08-31 · snooze 0 · parked`
- **P102** [🟢 Инцидент 31.08 «сайт весь поехал» — вероятная причина найдена приёмкой: кэш статики (PR #575, #576, #577)](pending/P102-incident-31-08-sayt-ves-poehal-veroyatnaya.md) · `⏱ 2026-08-31 · snooze 0 · parked`
- **P099** [🎛 Управление наполнением ленты — темы, квоты, дубли, витрина соседа (заказ владельца 2026-08-30)](pending/P099-upravlenie-napolneniem-lenty-temy-kvoty-dubli.md) · `⏱ 2026-08-30 · snooze 0 · parked`
- **P098** [🎨 Ребрендинг сети ИНФО — этапы 0–4 выкачены, порция 2 оформления ждёт бюджета](pending/P098-rebrending-seti-info-etapy-0-4-vykacheny-i-na.md) · `⏱ 2026-08-29 · snooze 0 · parked`
- **P096** [🔬 Проба методов `groups.*` — сделана 28.08, результат перевернул ожидание](pending/P096-proba-metodov-sdelana-28-08-rezultat-perevernul.md) · `⏱ 2026-08-28 · snooze 0 · parked`
- **P094** [🟡 Коды VK 9 / 14 / 214 / 219 — корень починен (PR #591), реакция ждёт перепроектирования](pending/P094-kody-vk-9-14-214-219-koren-pochinen-reakciya.md) · `⏱ 2026-08-28 · snooze 0 · parked`
- **P092** [🎁 Пакеты постов + акция «бесплатная реклама местным» (заказ владельца 2026-08-26)](pending/P092-pakety-postov-akciya-besplatnaya-reklama-mestnym.md) · `⏱ 2026-08-26 · snooze 0 · parked`
- **P091** [🛑 Шаг 3 звена 5 (снятие редакционных фильтров) — решение за владельцем](pending/P091-gotovnost-k-shagu-3-razbor-2026-08-21-ne-vhodit.md) · `⏱ 2026-08-21 · snooze 0 · parked`
- **P076** [🧠 D-024 — нейро-движок экосистемы DeepSeek, Groq убран (MANDATE brain 2026-08-10)](pending/P076-d-024-neyro-dvizhok-ekosistemy-deepseek-groq.md) · `⏱ 2026-08-12 · snooze 0 · parked`
- **P075** [🚚 Мультисайтовый конвейер ВК → сайты кластера (MANDATE brain 2026-08-08, D-015)](pending/P075-multisaytovyy-konveyer-vk-sayty-klastera.md) · `⏱ 2026-08-09 · snooze 0 · parked`
- **P067** [🛒 Публичный лендинг САРАФАН `/regions/links` — витрина сети + продажа рекламы (заказ владельца 2026-07-29)](pending/P067-publichnyy-lending-sarafan-vitrina-seti-prodazha.md) · `⏱ 2026-07-29 · snooze 0 · parked`
- **P055** [🌐 VK-шлюз — ворота доступа в VK для других проектов @valstan (запрос владельца 2026-06-26)](pending/P055-vk-shlyuz-vorota-dostupa-v-vk-dlya-drugih.md) · `⏱ 2026-06-26 · snooze 0 · parked`
- **P054** [🔭 Поток «Кругозор» — научпоп веером на районные паблики (решение владельца 2026-06-14)](pending/P054-potok-krugozor-nauchpop-veerom-na-rayonnye.md) · `⏱ 2026-06-14 · snooze 0 · parked`
- **P050** [📣 Программа автоматизации рекламного CRM: ритм еженедельных срезов завершён](pending/P050-programma-avtomatizacii-reklamnogo-crm.md) · `⏱ 2026-10-04 · snooze 0 · parked`
- **P049** [🧵 Непрерывная нить клиента — баланс «оплачено/израсходовано» (запрос владельца 2026-06-25)](pending/P049-nepreryvnaya-nit-klienta-balans-oplacheno.md) · `⏱ 2026-06-25 · snooze 0 · parked`

## 🟡 Техдолги

- **P309** [🟡 ZernoAJ: метки и качество судьи рекламных заявок](pending/P309-zernoaj-metki-i-kachestvo.md) · `⏱ 2027-01-01 · snooze 0 · fresh`
- **P308** [🟡 ZernoCV: рубрики «Культуры» и качество классификации конвейера](pending/P308-zernocv-rubriki-kultury-i-kachestvo.md) · `⏱ 2027-01-01 · snooze 0 · fresh`
- **P307** [🟡 `local_status.py`: бэклог постов без вердикта падает на несуществующей `a.created_at`](pending/P307-local-status-posts-without-verdict-created-at.md) · `⏱ 2027-01-01 · snooze 0 · parked — ждёт решения владельца о трекинге скрипта`
- **P306** [✅ ~~🟡 Адаптивный диспетчер потерял слот 11:40: `already_dispatched` без волны~~ — закрыто в PR #1484: скан вынесен в очередь `ads`](pending/P306-adaptivnyy-dispetcher-poteryal-slot-11-40.md) · `⏱ 2026-12-28 · snooze 0 · closed`
- **P305** [🟡 Единый список тем: пайплайн и модули держат legacy-ключи](pending/P305-edinyy-spisok-tem.md) · `⏱ 2026-12-28 · snooze 0 · fresh`
- **P303** [🟡 UI «Расписание» не управляет волнами: publish_schedules не читает ни один таск](pending/P303-ui-raspisanie-ne-upravlyaet-volnami.md) · `⏱ 2026-12-27 · snooze 0 · fresh`
- **P300** [🟡 ЗЕРНО: микросеть сортировки готова, но живёт в тени — обучение на боевой машине и режим ввода за решением владельца](pending/P300-zerne-mikroset-sortirovki-zhivet-v-teni.md) · `⏱ 2026-12-21 · snooze 0 · fresh`
- **P298** [🟡 Веса сигналов разбора настроены на типовых текстах, а не на живой очереди](pending/P298-vesa-signalov-razbora-nastroit-na-tipovyh-tekstah.md) · `⏱ 2026-12-18 · snooze 0 · fresh`
- **P299** [🟡 Отказы 50110 у разделов: гипотеза подтверждена, но теперь ломает общий аккаунт — решения за владельцем](pending/P299-otkazy-50110-razbor-obedinenie-oblastey-sarafan.md) · `⏱ 2026-12-09 · snooze 0 · fresh`
- **P293** [🟡 Марий Эл исчерпан по канону: оставшиеся 5 районов отсеяны, порция №3 невозможна](pending/P293-mari-el-ischerzan-po-kanonu.md) · `⏱ 2026-12-07 · snooze 0 · fresh`
- **P294** [🟡 Redis и туннель не поднимаются после перезагрузки — задача «Running», а цепочки процессов нет](pending/P294-redis-i-tunnel-ne-podnimayutsya-posle-perezagruzki.md) · `⏱ 2026-12-08 · snooze 0 · fresh`
- **P292** [🟡 Сетевая перепроверка доноров: 88 «чужаков», четверть — ложные срабатывания по названию](pending/P292-setevaya-pereproverka-donorov-chuzhih-rayonov.md) · `⏱ 2026-12-07 · snooze 0 · fresh`
- **P283** [🟡 Не-дефолтные настройки боевой машины живут вне git — `config/local-stand.env` не в репозитории](pending/P283-nedefolnye-nastroyki-mashiny-zhivut-vne-git.md) · `⏱ 2026-12-02 · snooze 0 · fresh`
- **P282** [🟡 Замер витрины через .NET даёт ложный отказ — юникод-хост не матчится punycode](pending/P282-zamer-vitriny-cherez-net-dajot-lozhnyy-otkaz.md) · `⏱ 2026-12-02 · snooze 0 · fresh`
- **P279** [🟡 Комментарии к постам: community-токен не умеет wall.get — каждый чек сперва падает с кодом 27](pending/P279-community-token-ne-umeet-wall-get.md) · `⏱ 2026-12-02 · snooze 0 · fresh`
- **P278** [🟡 Тест ротации токенов зависел от живого Redis: падал от порядка, а не от кода (починено)](pending/P278-test-rotacii-tokena-zavisit-ot-zhivogo-redis.md) · `⏱ 2026-12-03 · snooze 0 · fresh · починено: тест отрезан от Redis, проверяет результат`
- **P277** [🔴 Ёмкость движка MiniMax: слот был один, а воркер волн работает в два потока — отказы уходили в платный DeepSeek](pending/P277-yomkost-dvizhka-minimax-slot-odin-a-vorker-v-dva-potoka.md) · `⏱ 2026-12-02 · snooze 0 · fresh`
- **P275** [🔴 Прокси в переменных окружения тихо убивал все httpx-вызовы (починено) — alert-канал Telegram не проверен](pending/P275-proksi-v-okruzhenii-tiho-ubivaet-httpx-vyvovy.md) · `⏱ 2026-12-02 · snooze 0 · fresh`
- **P267** [⏳ Разбор предложенных постов сети (промт КАРМАНА #282): код готов, ждёт применения](pending/P267-razbor-predlozhennyh-postov-seti.md) · `⏱ 2026-11-30 · snooze 0 · fresh`
- **P290** [⏳ Субъект `mari_el_obl` без пула источников: активация региона даст пустые сводки](pending/P290-subekt-mari-el-bez-pula.md) · `⏱ 2026-12-03 · snooze 0 · fresh`
- **P291** [✅ ~~Клиент из бота не входил в кабинет~~ — сделана ссылка входа из бота, 2026-12-04](pending/P291-kabinet-klientam-iz-bota-net-akkayunta-v-radar-users.md) · `⏱ 2026-12-04 · snooze 0 · closed`
- **P266** [⏳ Марий Эл, первая порция: Мари-Турекский, Моркинский, Новоторъяльский](pending/P266-mari-el-pervaya-porciya.md) · `⏱ 2026-11-30 · snooze 0 · fresh`
- **P265** [🟡 Гард памяти движка на Windows мерял свободную RAM вместо запаса коммита](pending/P265-gard-pamyati-na-windows-meryal-ram-a-ne-zapas-komita.md) · `⏱ 2026-11-29 · snooze 0 · fresh`
- **P264** [🟡 Календарь публикационных слотов размазан по 17 местам — нужен общий модуль](pending/P264-kalendar-publikacionnyh-slotov-razmanan.md) · `⏱ 2026-11-29 · snooze 0 · fresh`
- **P263** [🟡 Локалитеты «Малмыж-Инфо» неполны — доноры из наших деревень уходят на разбор глазами](pending/P263-lokality-mi-ne-polny-donory-ne-opredelyayutsya.md) · `⏱ 2026-11-29 · snooze 0 · fresh`
- **P262** [🟡 Полный прогон на боевой машине падает на VK-токен-роутере](pending/P262-polnyy-progon-na-boevoy-mashine-padaet-na-vk-token-router.md) · `⏱ 2026-11-28 · snooze 0 · fresh`
- **P261** [🟡 Система мозга заведена и обкатана на живом крупном задании 29.11 (PR #1336)](pending/P261-sistema-mozga-zavedena-sovet-ne-obkatan.md) · `⏱ 2026-11-29 · snooze 0 · fresh`
- **P260** [🔴 Критерии ночного среза были неверны: вердикт краснел на здоровой ночи](pending/P260-kriterii-nochnogo-sreza-byli-neverny.md) · `⏱ 2026-11-27 · snooze 0 · fresh`
- **P259** [✅ ~~`CLASSIFIER_INGEST_KEY` — веб отвечал 401~~ — закрыто в PR #1443](pending/P259-ustarevshiy-ingest-klyuch-v-processe-veba.md) · `⏱ 2026-11-27 · snooze 0 · closed`
- **P258** [🟡 Отчёт ночного среза не сохраняется — поля отчёта живут только в логе воркера](pending/P258-otchet-nochnogo-sreza-ne-sohranyaetsya.md) · `⏱ 2026-11-27 · snooze 0 · fresh`
- **P257** [🟡 Логи юнитов обнуляются на каждом старте — прошлая ошибка стирается](pending/P257-logi-yunitov-obnulyayutsya-pri-restarte.md) · `⏱ 2026-11-27 · snooze 0 · fresh`
- **P255** [🟡 Веб стенда: шторм экземпляров остановлен — остался только чужой шаг](pending/P255-veb-stenda-lezhit-supervizor-plodit-ekzemplyary.md) · `⏱ 2026-11-26 · snooze 0 · parked — расконсервировать на штатном рестарте юнита setka`
- **P254** [🟡 Проба состояния стенда читает не те логи — «0 ошибок» в отчёте пустое](pending/P254-proba-stenda-chitaet-ne-te-logi.md) · `⏱ 2026-11-26 · snooze 0 · fresh`
- **P252** [🟡 Релизная процедура и часть канона описывают прод, которого больше нет](pending/P252-reliznaya-protsedura-i-kanon-opisyvayut-prod-kotorogo-net.md) · `⏱ 2026-11-26 · snooze 0 · fresh`
- **P251** [🟡 Локальный стенд не собирается из репозитория — env-файл под gitignore](pending/P251-lokalnyj-stend-ne-sbiraetsya-iz-repo.md) · `⏱ 2026-11-26 · snooze 0 · fresh`
- **P248** [🟡 Резервный публикатор мёртв: `VK_TOKEN_VALSTAN` отдаёт `invalid access_token`](pending/P248-rezervnyj-publikator-mertv-vk-token-valstan.md) · `⏱ 2026-11-26 · snooze 0 · fresh`
- **P247** [🟡 Домены `www.*` отдают 502 — в nginx нет `server_name` с `www.`](pending/P247-www-domeny-502-net-server-name.md) · `⏱ 2026-11-26 · snooze 0 · fresh`
- **P244** [🟡 Windows: prefork Celery падает с WinError 5; pytest падает на уборке `%TEMP%`](pending/P244-windows-nesovmestimosti-i-propuschennye-testy.md) · `⏱ 2026-11-26 · snooze 0 · fresh`
- **P245** [🟡 Локальная область движка MiniMax: вход живёт ~9 ч, refresh-токен не переносится](pending/P245-lokalnaya-oblast-minimax-tekst-zhivyot-9-chasov.md) · `⏱ 2026-11-26 · snooze 0 · fresh`
- **P237** [🟡 Татарстан, 14-я порция: Бавлинский, Дрожжановский, Тукаевский — осталось оформление](pending/P237-tatarstan-14-ya-porciya-bavlinskiy-drozhzhanovskiy-tukayevskiy.md) · `⏱ 2026-11-28 · snooze 0 · fresh`
- **P236** [🟡 Дубли доноров между регионами: 71 VK-группа заведена в нескольких районах](pending/P236-dubl-donorov-mezhdu-regionami.md) · `⏱ 2026-11-24 · snooze 0 · fresh`
- **P226** [🟡 Полный прогон зависел от состояния живой машины — счётчики в Redis и свободная RAM](pending/P226-testy-ne-germetichny-poryadok-kandidatov.md) · `⏱ 2026-11-26 · snooze 0 · watch`
- **P224** [🟡 Расход DeepSeek: единица экономии — длина префикса](pending/P224-rashod-deepseek-edinica-ekonomii-i-most-lokalnomu-dvizhku.md) · `⏱ 2026-11-10 · snooze 0 · fresh`

- **P221** [Нейро-движок: возврат на оплаченный DeepSeek, контур OpenCode + ВПН снесён (заказ 06-11)](pending/P221-dvizhok-deepseek-kontur-opencode-snesen.md) · `⏱ 2026-11-06 · snooze 0 · fresh`

- **P217** [🟡 Приёмка вердиктов: клиентский таймаут 30 с короче ответа сервера — «упало», хотя записалось (2026-11-04)](pending/P217-otvet-priemki-dolshe-tajmauta-klienta.md) · `⏱ 2026-11-04 · snooze 0 · fresh`
- **P233** [🔴 Волна забирает воркер — мелкая периодика ждёт за ней](pending/P233-volna-zabiraet-vorker-periodika-zhdet-za-nej.md) · `⏱ 2026-11-26 · snooze 0 · fresh`
- **P234** [🔴 Вечерняя сводка «Короткой строкой»: слот держал троттлинг загрузки фото, а не движок](pending/P234-vecherniy-sbornik-derzhit-slot-4-chasa.md) · `⏱ 2026-11-26 · snooze 0 · watch — ждёт замера ночи 27.11→28.11`
- **P238** [🔴 Общая очередь `celery` — кладбище просроченных задач](pending/P238-kladbishche-v-ocheredi-celery.md) · `⏱ 2026-11-26 · snooze 0 · watch — ждёт замера ночи 27.11→28.11`
- **P239** [🔴 MiniMax CLI сбивается по памяти на боксе — 125 ядерных убийств за ночь](pending/P239-minimax-cli-pamyat-i-platnyj-dipisk.md) · `⏱ 2026-11-26 · snooze 0 · parked`
- **P240** [🔴 Процессы MiniMax CLI переживают рестарт юнита — CLI перехватывает SIGTERM](pending/P240-cli-process-perezhivaet-restart-yunita.md) · `⏱ 2026-11-26 · snooze 0 · parked`
- **P232** [🟡 Темы `kultura` и `detsad` ходят по одному слоту в сутки — их пулы голодают](pending/P232-temy-kultura-i-detsad-slotov-kak-uzhe-novost.md) · `⏱ 2026-11-21 · snooze 0 · fresh`
- **P209** [🟡 В `collected_post_audit` время живёт в двух часах: `metrics_updated_at` в UTC, остальное — локальное](pending/P209-vremya-v-audite-dvumya-chasami.md) · `⏱ 2026-11-25 · snooze 0 · parked`
- **P208** [🟡 Перегруз воркера: периодика, ожидание движка и интейков (замер 2026-10-21; пересчёт 01.11)](pending/P208-periodika-zanimaet-tret-slota-vorkera.md) · `⏱ 2026-11-25 · snooze 0 · parked`
- **P207** [🟡 Очередь волн: слот воркера один, а волн ~1500 в сутки — где лишние движения (замер 2026-10-21)](pending/P207-utrenniy-vsplesk-voln-upiraetsya-v-odin-slot-vorkera.md) · `⏱ 2026-11-25 · snooze 0 · parked`
- **P206** [🟡 Ссылки на источники убраны из постов — второй рубеж дедупа ослеп (найдено 2026-10-20)](pending/P206-dedup-bez-ssylok-na-istochnik.md) · `⏱ 2026-11-25 · snooze 0 · fresh`
- **P204** [🟢 Клон-пул Закамья вылечен во всех трёх районах — хвосты в конфиге и сверке ленты](pending/P204-klon-pul-zakamya-kamsko-ustinsky-kaybitsky.md) · `⏱ 2026-11-25 · snooze 0 · parked`
- **P202** [🟡 Соседи-перепечатки в очередях: 77 постов с футером «Ленты соседей»](pending/P202-sosedi-perepechatki-v-ocheredyah.md) · `⏱ 2026-11-25 · snooze 0 · fresh`
- **P196** [🟡 SSH-канал деградировал: команды без вывода (деплой #895+#896 уже уехал с #903)](pending/P196-ssh-kanal-degradiroval-komandy-bez-vyvoda.md) · `⏱ 2026-11-25 · snooze 0 · watch`
- **P194** [🟡 Безтекстовые посты не классифицируются вовсе (забор `--no-media`), правило 7 требует медиа (2026-10-09)](pending/P194-beztekstovye-peretaskivayutsya-iz-marafona.md) · `⏱ 2026-11-25 · snooze 0 · parked`
- **P191** [🟡 Малмыж-ИНФО льётся в поток Кильмези — проверить привязку сообщества (найдено 2026-10-06)](pending/P191-malmyzh-info-v-poke-kilmezi.md) · `⏱ 2026-10-06 · snooze 0 · parked`
- **P176** [🟡 Дашборд сторожа утверждает полное покрытие — «волна без улова» не записана](pending/P176-dashbord-storozha-utverzhdaet-polnoe-pokrytie.md) · `⏱ 2026-09-22 · snooze 0 · parked`
- **P175** [🟡 Мёртвые приборы: `last_checked`/`errors_count` не пишет никто](pending/P175-mertvye-pribory-last-checked-i-nulevye-parsing-stats.md) · `⏱ 2026-09-22 · snooze 0 · parked`
- **P174** [🟡 Закрытая стена отдаёт ноль постов без единой строки в журнале](pending/P174-zakrytaya-stena-otdaet-nol-postov-bez-sleda.md) · `⏱ 2026-09-22 · snooze 0 · parked`
- **P173** [🟡 Сборщик не говорит, почему сводка пуста — и обещает в докстринге то, чего не делает](pending/P173-sborshchik-ne-govorit-pochemu-svodka-pusta.md) · `⏱ 2026-09-22 · snooze 0 · parked`
- **P172** [🟡 Кандидат и вердикт: окна сравнялись за сутки, но «убрано» смешивает четыре исхода](pending/P172-kandidat-72-chasa-verdikt-24-chasa.md) · `⏱ 2026-09-22 · snooze 0 · parked`
- **P168** [🟡 Одиночный пост против сводки — решение верное, но настройка не переключена](pending/P168-odinochnyy-post-protiv-svodki-zamer-po-seti.md) · `⏱ 2026-09-18 · snooze 0 · parked`
- **P167** [🟡 Кирс: рост 5 → 114 — причина найдена, но ни один наш журнал её не записал](pending/P167-kirs-24-kratnyy-rost-prichina-ne-zapisana-nigde.md) · `⏱ 2026-09-18 · snooze 0 · parked`
- **P166** [🟡 ДК Малмыжа нем не по поломке — он ретранслятор, конвейер отработал верно](pending/P166-dk-malmyzha-nem-ne-po-polomke-on-retranslyator.md) · `⏱ 2026-09-18 · snooze 0 · parked`
- **P165** [🟡 D-097 — одна память экосистемы: реестр разложен ротацией 23.11, остался канон 75 КБ](pending/P165-d-097-odna-pamyat-ekosistemy-raskladka-reestra.md) · `⏱ 2026-11-23 · snooze 0 · parked`
- **P036** [🟡 ad_interactions: нет ретеншена и индекса под сводную ленту (телеметрия 26.08)](pending/P036-ad-interactions-net-retenshena-i-indeksa-pod.md) · `⏱ 2026-08-26 · snooze 0 · parked`
- **P033** [🟡 Карточка Калинино в каталоге — адрес не проверен браузером](pending/P033-kartochka-kalinino-v-kataloge-adres-ne-proveren.md) · `⏱ 2026-08-26 · snooze 0 · parked`
- **P025** [Соседи с `http://вход.вмалмыже.рф` в конфиге получат 301 на GET-дверях](pending/P025-sosedi-s-v-konfige-poluchat-301-na-get-dveryah.md) · `⏱ 2026-05-25 · snooze 0 · parked`
- **P023** [Рекламная рубрика ре-транслирует чужие агрегаторы объявлений → риск бана VK](pending/P023-reklamnaya-rubrika-re-transliruet-chuzhie.md) · `⏱ 2026-05-25 · snooze 0 · parked`
- **P019** [Dead-code гигиена (#036, директива brain 2026-06-10)](pending/P019-dead-code-gigiena.md) · `⏱ 2026-06-10 · snooze 0 · recurring`
- **P018** [Рекламный кабинет: построенное на проде, открыты только Ф4/Ф5 по решению владельца (ре-триаж 2026-10-04)](pending/P018-reklamnyy-kabinet.md) · `⏱ 2026-10-04 · snooze 0 · parked`

## 🟢 Идеи

- **P214** [🟢 Медиа в вечерней сводке: фото выходят, но ~22 % терялись молча на троттлинге ВК](pending/P214-media-v-vecherney-svodke-chto-nado-sdelat.md) · `⏱ 2026-11-09 · snooze 0 · fresh`
- **P241** [🟢 Чтение стены идёт сначала community-токеном, а он её читать не умеет (VK 27)](pending/P241-wall-get-snachala-community-tokenom.md) · `⏱ 2026-11-25 · snooze 0 · fresh`

- **P192** [🟢 Дедуп по событию, а не по lip — одно событие разными lip проходит дважды (найдено 2026-10-06)](pending/P192-dedup-po-sobytiyu-ne-po-lip.md) · `⏱ 2026-10-06 · snooze 0 · parked`
- **P181** [🟢 Кэш донорских стен не окупился — выключен по замеру в день выката (2026-09-22)](pending/P181-kesh-donorskih-sten-ne-okupilsya.md) · `⏱ 2026-09-22 · snooze 0 · parked`
- **P179** [🟢 Срочность нельзя поправить рукой, а `importance` пока ни на что не влияет (заведено 2026-09-22)](pending/P179-srochnost-bez-pravki-operatora-i-importance-bez-effekta.md) · `⏱ 2026-09-22 · snooze 1 · watch`
- **P006** [Квартальный стратегический самоосмотр (#036, триггер 2)](pending/P006-kvartalnyy-strategicheskiy-samoosmotr.md) · `⏱ 2026-06-10 · snooze 0 · parked до Q4 2026 (окт–дек)`
- **P005** [🖐 Пакет браузер-верификаций владельцем](pending/P005-paket-brauzer-verifikaciy-vladelcem.md) · `⏱ копится с 2026-06-03 · snooze 3+ · parked`
- **P001** [Продукт](pending/P001-produkt.md) · `⏱ 2026-06-10 · snooze 0 · parked`

## История — закрытые записи

Закрытые записи вынесены в отдельный индекс, чтобы живой не читался вместе с историей:
[`pending/CLOSED.md`](pending/CLOSED.md). Номера `P<NNN>` не переиспользуются.

## История пересечений

Если задача висела долго и пересекалась с несколькими сессиями — пиши тут историю переноса дат, чтобы было видно, что она «застряла».

_Сейчас пусто._
