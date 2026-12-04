-- 121: вторая порция Марий Эла — шесть новых районов:
-- zvenigovo (Звениговский), parangsky (Параньгинский), sernursky (Сернурский),
-- volzhsky (Волжский), orshansky (Оршанский), kuzhensky (Куженерский).
-- Как и порция №1 (миграция 120): НЕАКТИВНЫЕ регионы с vk_group_id NULL —
-- «- ИНФО»-группы создаёт владелец после мержа. Миграция аддитивна и
-- обратима.
--
-- Почему эти шесть. В АТД Марий Эл 14 районов (ред. 25.04.2025): Волжский,
-- Горномарийский, Звениговский, Килемарский, Куженерский, Мари-Турекский,
-- Медведевский, Моркинский, Новоторъяльский, Оршанский, Параньгинский,
-- Сернурский, Советский, Юринский. В сети уже три (Мари-Турекский, Моркинский,
-- Новоторъяльский). Кандидатов из списка задания проверено 12 — часть имён
-- в сегодняшнем АТД не район, а населённый пункт или упразднённый район:
--   * «Городище» — район Йошкар-Олы (Городищенский район вошёл в городской
--     округ «Город Йошкар-Ола»), не район Марий Эл;
--   * «Дубники» — деревня в Сернурском районе (Дубниковский район упразднён);
--   * «Козмодемьянский» — Козьмодемьянск город республиканного значения,
--     район с центром в нём — Горномарийский;
--   * «Мещёковский» — район передан Нижегородской области в 2021;
--   * «Морт» (Мортинский) — в списке 14 районов не значится.
-- Из реальных районов отобраны те, что проходят канон (см. разбор):
--   а) «точное имя, занятое другим регионом сети» — отсеяны Медведевский
--      (центр «Медведево» занят pizhanka) и Юринский («Юрино» — sovetsk);
--   б) «особый стем у 1–2 регионов сети» — отсеяны Килемарский (центр
--      «Килемары»: стем «киле» у pizhanka) и Горномарийский («Козьмодемьянск»:
--      стем «козь» у ur);
--   в) маркер района по названию (P269) обязан быть уникален по сети — отсеян
--      Советский Марий Эл (маркер «совет» занят sovetsk — это ровно тот
--      «второй Советский район», о котором P266 предупреждал).
-- Остались шесть с чистыми центрами и уникальными маркерами: Звениговский,
-- Параньгинский, Сернурский, Волжский, Оршанский, Куженерский.
--
-- Локалитеты — по правилам канона (P266, порция №1):
--   а) точное имя, занятое другим регионом сети → выкидываем;
--   б) особый стем (у 1–2 регионов сети) → выкидываем (уводит discovery
--      в чужой район); общие стемы («большой», «малый», «красный»…) сеть
--      терпит — ими полна половина её списков;
--   в) особый стем, общий у двух районов порции → остаётся у одного;
--   г) стем, ловящий обычные слова («тат» → «читать», «статьи») → выкидываем.
-- По 10 локалитетов на район (критерий приёмки — «≥8»).
--
-- Соседи — только реально граничащие (сверка по статьям районов и Закону РМЭ
-- «О границах муниципальных образований», ред. 25.04.2025). Симметрия
-- проверяется после применения (см. блок проверок внизу).
--   Звениговский — с Моркинским (на востоке), Медведевским и Советским
--     (на севере), Килемарским (на западе), Волжским (на юге); Чувашия — по
--     Волге. В сети из соседей есть только Моркинский.
--   Параньгинский — с Сернурским (на севере), Мари-Турекским (на востоке),
--     Моркинским (на юге), Куженерским (на западе).
--   Сернурский — с Новоторъяльским (на западе), Куженерским (на юго-западе),
--     Параньгинским (на юго-востоке), Мари-Турекским (на востоке);
--     на севере — Кировская область (по соглашению 2024 — Уржумский и
--     Лебяжский районы).
--   Волжский — с Звениговским и Моркинским (на севере и северо-западе),
--     городским округом «Город Волжск» (на юго-западе), Татарстаном
--     (на юго-востоке), Чувашией (через Волгу на юге). Город Волжск — не
--     район, в сети его нет; из Татарстана граничит Зеленодольский район.
--   Оршанский — с Новоторъяльским (на востоке), Советским (на юго-востоке),
--     Медведевским (на юге и юго-западе); на севере — Кировская область
--     (Яранский район и Пижанский округ).
--   Куженерский — с Сернурским (на северо-востоке), Параньгинским (на востоке),
--     Моркинским (на юге), Советским (на западе), Новоторъяльским (на севере).
--
-- Короткие адреса по канону «<код>_info<code региона>»: Марий Эл = 12.
--
-- Группы и ключи — за владельцем (чек-лист активации):
--   ЗВЕНИГОВСКИЙ - ИНФО | Афиша, новости, события   (zvenigovo_info12)
--   ПАРАНЬГИНСКИЙ - ИНФО | Афиша, новости, события   (parangsky_info12)
--   СЕРНУРСКИЙ - ИНФО | Афиша, новости, события      (sernursky_info12)
--   ВОЛЖСКИЙ - ИНФО | Афиша, новости, события       (volzhsky_info12)
--   ОРШАНСКИЙ - ИНФО | Афиша, новости, события       (orshansky_info12)
--   КУЖЕНЕРСКИЙ - ИНФО | Афиша, новости, события     (kuzhensky_info12)
-- Затем: ключи COMM_<id> ×6, оформление (описание/обложка/аватар),
-- предложка «Все пользователи», город — groups.edit(city=…) по id из
-- database.getCities (по НАЗВАНИЮ; city_id молча не применяется), и только
-- потом activate_regions.py --apply (гейт #025).

BEGIN;

-- Шесть районов. Неактивны: публиковать некуда, группы нет.
INSERT INTO regions (code, name, vk_group_id, kind, parent_region_id, is_active)
SELECT v.code, v.name, NULL, 'raion',
       (SELECT id FROM regions WHERE code = 'mari_el_obl'), FALSE
FROM (VALUES
    ('zvenigovo',  'ЗВЕНИГОВСКИЙ - ИНФО'),
    ('parangsky',  'ПАРАНЬГИНСКИЙ - ИНФО'),
    ('sernursky',  'СЕРНУРСКИЙ - ИНФО'),
    ('volzhsky',   'ВОЛЖСКИЙ - ИНФО'),
    ('orshansky',  'ОРШАНСКИЙ - ИНФО'),
    ('kuzhensky',  'КУЖЕНЕРСКИЙ - ИНФО')
) AS v(code, name)
WHERE NOT EXISTS (SELECT 1 FROM regions r WHERE r.code = v.code);

INSERT INTO region_configs (region_code, zagolovki, heshteg_local, text_post_maxsize_simbols, localities, created_at, updated_at)
SELECT * FROM (VALUES
(
    'zvenigovo',
    '{
        "novost": "Новости Звениговского района:",
        "reklama": "Объявления Звениговского района:",
        "kultura": "Культура Звениговского района:",
        "sport": "Спорт Звениговского района:",
        "admin": "Власть и общество Звениговского района:",
        "union": "Молодёжь и образование Звениговского района:",
        "detsad": "Детские сады Звениговского района:",
        "sosed": "Происшествия Звениговского района:",
        "addons": "Звениговский район — также:"
    }'::json,
    '{"raicentr": "Звенигово"}'::json,
    4096,
    '["Звенигово", "Кужмара", "Красногорский", "Красный Яр", "Арзебеляк", "Большой Кожвож", "Долгая Старица", "Изоткино", "Керебеляк", "Кожла"]'::json,
    (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')
),
(
    'parangsky',
    '{
        "novost": "Новости Параньгинского района:",
        "reklama": "Объявления Параньгинского района:",
        "kultura": "Культура Параньгинского района:",
        "sport": "Спорт Параньгинского района:",
        "admin": "Власть и общество Параньгинского района:",
        "union": "Молодёжь и образование Параньгинского района:",
        "detsad": "Детские сады Параньгинского района:",
        "sosed": "Происшествия Параньгинского района:",
        "addons": "Параньгинский район — также:"
    }'::json,
    '{"raicentr": "Параньга"}'::json,
    4096,
    '["Параньга", "Илеть", "Ильпанур", "Ишимово", "Усола", "Алашайка", "Русская Ляжмарь", "Елеево", "Портянур", "Бирюки"]'::json,
    (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')
),
(
    'sernursky',
    '{
        "novost": "Новости Сернурского района:",
        "reklama": "Объявления Сернурского района:",
        "kultura": "Культура Сернурского района:",
        "sport": "Спорт Сернурского района:",
        "admin": "Власть и общество Сернурского района:",
        "union": "Молодёжь и образование Сернурского района:",
        "detsad": "Детские сады Сернурского района:",
        "sosed": "Происшествия Сернурского района:",
        "addons": "Сернурский район — также:"
    }'::json,
    '{"raicentr": "Сернур"}'::json,
    4096,
    '["Сернур", "Марисола", "Чендемерово", "Абленки", "Алдиярово", "Ананур", "Андрюшенки", "Березники", "Большая Коклала", "Большая Кулша"]'::json,
    (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')
),
(
    'volzhsky',
    '{
        "novost": "Новости Волжского района:",
        "reklama": "Объявления Волжского района:",
        "kultura": "Культура Волжского района:",
        "sport": "Спорт Волжского района:",
        "admin": "Власть и общество Волжского района:",
        "union": "Молодёжь и образование Волжского района:",
        "detsad": "Детские сады Волжского района:",
        "sosed": "Происшествия Волжского района:",
        "addons": "Волжский район — также:"
    }'::json,
    '{"raicentr": "Приволжский"}'::json,
    4096,
    '["Приволжский", "Березники", "Бизюргуб", "Болотная", "Большой Карамас", "Коротково", "Красная Горка", "Краснознаменский", "Малые Параты", "Микушкино"]'::json,
    (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')
),
(
    'orshansky',
    '{
        "novost": "Новости Оршанского района:",
        "reklama": "Объявления Оршанского района:",
        "kultura": "Культура Оршанского района:",
        "sport": "Спорт Оршанского района:",
        "admin": "Власть и общество Оршанского района:",
        "union": "Молодёжь и образование Оршанского района:",
        "detsad": "Детские сады Оршанского района:",
        "sosed": "Происшествия Оршанского района:",
        "addons": "Оршанский район — также:"
    }'::json,
    '{"raicentr": "Оршанка"}'::json,
    4096,
    '["Оршанка", "Большая Орша", "Великополье", "Анисково", "Большой Кугланур", "Васильевка", "Верхняя Каракша", "Клюевка", "Мари-Ернур", "Марийская Руя"]'::json,
    (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')
),
(
    'kuzhensky',
    '{
        "novost": "Новости Куженерского района:",
        "reklama": "Объявления Куженерского района:",
        "kultura": "Культура Куженерского района:",
        "sport": "Спорт Куженерского района:",
        "admin": "Власть и общество Куженерского района:",
        "union": "Молодёжь и образование Куженерского района:",
        "detsad": "Детские сады Куженерского района:",
        "sosed": "Происшествия Куженерского района:",
        "addons": "Куженерский район — также:"
    }'::json,
    '{"raicentr": "Куженер"}'::json,
    4096,
    '["Куженер", "Юледур", "Русское Шой", "Тумьюмучаш", "Шорсолин", "Большие Памъялы", "Большое Кибеево", "Большой Абанур", "Большой Ермучаш", "Большой Ломбенур"]'::json,
    (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')
)
) AS v(region_code, zagolovki, heshteg_local, text_post_maxsize_simbols, localities, created_at, updated_at)
WHERE NOT EXISTS (SELECT 1 FROM region_configs rc WHERE rc.region_code = v.region_code);

-- Соседи новых районов. Только коды, существующие в таблице regions, и только
-- реально граничащие (сверка по статьям районов и официальным текстам границ:
-- Закон РМЭ № 20-З от 25.04.2025 и Соглашение Кировская область — Марий Эл
-- от 23.08.2022). Симметрия проверяется после применения (см. блок проверок).
--   Звениговский — с Моркинским (на востоке), Медведевским и Советским
--     (на севере), Килемарским (на западе), Волжским (на юге); Чувашия — по
--     Волге. В сети из соседей есть Моркинский и Волжский (в этой порции).
--   Параньгинский — с Сернурским (на севере), Мари-Турекским (на востоке),
--     Моркинским (на юге), Куженерским (на западе).
--   Сернурский — с Новоторъяльским (на западе), Куженерским (на юго-западе),
--     Параньгинским (на юго-востоке), Мари-Турекским (на востоке);
--     на севере — Кировская область: по Соглашению 2024 граница идёт по
--     лесным участкам Советского района (д. Большая Курба) и Лебяжского
--     муниципального округа (с. Лаж, д. Мошкино) — значит соседи из
--     Кировской области sovetsk (Советский район) и leb (Лебяжский округ).
--   Волжский — с Звениговским и Моркинским (на севере и северо-западе),
--     городским округом «Город Волжск» (на юго-западе), Татарстаном
--     (на юго-востоке), Чувашией (через Волгу на юге). Город Волжск — не
--     район, в сети его нет; из Татарстана граничит Зеленодольский район.
--   Оршанский — с Новоторъяльским (на востоке), Советским (на юго-востоке),
--     Медведевским (на юге и юго-западе); на севере — Кировская область:
--     по Соглашению 2024 граница идёт по лесным участкам Яранского района
--     (пос. Майский, д. Хмелевка) и Санчурского округа — значит соседи
--     yaransk (Яранский район) и sanchursk (Санчурский округ).
--   Куженерский — с Сернурским (на северо-востоке), Параньгинским (на востоке),
--     Моркинским (на юге), Советским (на западе), Новоторъяльским (на севере).
--
-- ВНИМАНИЕ на коды: Мари-Турекский — mari_tureksky, Моркинский —
-- morkinsky, Новоторъяльский — novotoryalsky, Зеленодольский (Татарстан) —
-- zelenodolsk, Яранский — yaransk, Санчурский — sanchursk, Лебяжье — leb.
-- Опечатка в коде соседа даёт «висящего» соседа, а проверка симметрии ниже
-- это ловит.
UPDATE regions SET neighbors = 'morkinsky,volzhsky' WHERE code = 'zvenigovo';
UPDATE regions SET neighbors = 'mari_tureksky,morkinsky,kuzhensky,sernursky' WHERE code = 'parangsky';
UPDATE regions SET neighbors = 'kuzhensky,leb,mari_tureksky,novotoryalsky,parangsky,sovetsk' WHERE code = 'sernursky';
UPDATE regions SET neighbors = 'morkinsky,zelenodolsk,zvenigovo' WHERE code = 'volzhsky';
UPDATE regions SET neighbors = 'novotoryalsky,sanchursk,yaransk' WHERE code = 'orshansky';
UPDATE regions SET neighbors = 'morkinsky,novotoryalsky,parangsky,sernursky' WHERE code = 'kuzhensky';

-- Обратные связи для уже живых (идемпотентно: новый код дописывается, если его
-- ещё нет в списке). Значения — текущие на 04.12 ПЛЮС новые коды.
UPDATE regions SET neighbors =
  CASE
    WHEN neighbors IS NULL OR neighbors = '' THEN 'zvenigovo'
    WHEN neighbors LIKE '%zvenigovo%' THEN neighbors
    ELSE neighbors || ',zvenigovo'
  END
WHERE code = 'morkinsky';

UPDATE regions SET neighbors =
  CASE
    WHEN neighbors IS NULL OR neighbors = '' THEN 'parangsky'
    WHEN neighbors LIKE '%parangsky%' THEN neighbors
    ELSE neighbors || ',parangsky'
  END
WHERE code IN ('mari_tureksky', 'morkinsky');

UPDATE regions SET neighbors =
  CASE
    WHEN neighbors IS NULL OR neighbors = '' THEN 'sernursky'
    WHEN neighbors LIKE '%sernursky%' THEN neighbors
    ELSE neighbors || ',sernursky'
  END
WHERE code IN ('mari_tureksky', 'novotoryalsky', 'sovetsk', 'leb');

UPDATE regions SET neighbors =
  CASE
    WHEN neighbors IS NULL OR neighbors = '' THEN 'kuzhensky'
    WHEN neighbors LIKE '%kuzhensky%' THEN neighbors
    ELSE neighbors || ',kuzhensky'
  END
WHERE code IN ('novotoryalsky', 'morkinsky');

UPDATE regions SET neighbors =
  CASE
    WHEN neighbors IS NULL OR neighbors = '' THEN 'volzhsky'
    WHEN neighbors LIKE '%volzhsky%' THEN neighbors
    ELSE neighbors || ',volzhsky'
  END
WHERE code IN ('morkinsky', 'zelenodolsk');

UPDATE regions SET neighbors =
  CASE
    WHEN neighbors IS NULL OR neighbors = '' THEN 'orshansky'
    WHEN neighbors LIKE '%orshansky%' THEN neighbors
    ELSE neighbors || ',orshansky'
  END
WHERE code IN ('novotoryalsky', 'sanchursk', 'yaransk');

COMMIT;

-- Проверка после применения:
--   SELECT code, name, is_active, vk_group_id, neighbors FROM regions
--   WHERE code IN ('zvenigovo','parangsky','sernursky','volzhsky','orshansky','kuzhensky')
--   ORDER BY code;
-- Симметрия (пустая выдача = все связи двусторонние):
--   SELECT a.code, b.code FROM regions a JOIN regions b
--     ON b.code = ANY(string_to_array(a.neighbors, ','))
--   WHERE NOT (a.code = ANY(string_to_array(coalesce(b.neighbors,''), ',')));
-- Отсутствие «висящих» соседей:
--   SELECT a.code, b.code FROM regions a, unnest(string_to_array(coalesce(a.neighbors,''), ',')) AS b(code)
--   WHERE b.code <> '' AND NOT EXISTS (SELECT 1 FROM regions r WHERE r.code = b.code);
-- Отсутствие самоссылок:
--   SELECT code FROM regions WHERE code = ANY(string_to_array(coalesce(neighbors,''), ','));
-- Родитель у всех шести — mari_el_obl:
--   SELECT code, parent_region_id FROM regions
--   WHERE code IN ('zvenigovo','parangsky','sernursky','volzhsky','orshansky','kuzhensky');
--
-- Rollback (значения соседей сняты с боевой базы 04.12.2026 ДО применения;
-- переписывать по памяти нельзя — именно так в миграции 120 зародились две
-- опечатки в коде соседа):
-- UPDATE regions SET neighbors = 'arsk,atnya' WHERE code = 'morkinsky';
-- UPDATE regions SET neighbors = 'bal,mi,ur,arsk' WHERE code = 'mari_tureksky';
-- UPDATE regions SET neighbors = 'pizhanka,sovetsk' WHERE code = 'novotoryalsky';
-- UPDATE regions SET neighbors = 'verhniy_uslon,vysokaya_gora,kaybitsky' WHERE code = 'zelenodolsk';
-- UPDATE regions SET neighbors = 'arbazh,leb,nolinsk,pizhanka,ur,verhoshizhem,novotoryalsky' WHERE code = 'sovetsk';
-- UPDATE regions SET neighbors = 'mi,nema,nolinsk,pizhanka,sovetsk,ur,verhoshizhem' WHERE code = 'leb';
-- UPDATE regions SET neighbors = 'kiknur,yaransk' WHERE code = 'sanchursk';
-- UPDATE regions SET neighbors = 'kiknur,pizhanka,sanchursk,tuzha' WHERE code = 'yaransk';
-- DELETE FROM region_configs WHERE region_code IN
--   ('zvenigovo','parangsky','sernursky','volzhsky','orshansky','kuzhensky');
-- DELETE FROM regions WHERE code IN
--   ('zvenigovo','parangsky','sernursky','volzhsky','orshansky','kuzhensky');
