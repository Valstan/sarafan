-- 120: первый заход в Марий Эл — субъект mari_el_obl + три района:
-- mari_tureksky (Мари-Турекский), morkinsky (Моркинский), novotoryalsky
-- (Новоторъяльский). Тот же образец, что порции Татарстана 101–118:
-- НЕАКТИВНЫЕ регионы с vk_group_id NULL — «- ИНФО»-группы создаёт владелец
-- после мержа. Миграция аддитивна и обратима.
--
-- Почему Марий Эл и почему эти три. Марий Эл — следующий субъект в плане
-- экспансии (P134: «Осталось: Татарстан 33, Марий Эл 14, Удмуртия 25,
-- Пермский край 40, Башкортостан 54»). Выбор первых трёх — **по связности**,
-- а не по размеру пула (канон порций 101–118): новый регион нужен, чтобы
-- закрыть дыры на границе, и один район может закрыть их сразу несколько.
--
-- Факты сверены 30.11 по ru.wikipedia, не по памяти (статьи районов +
-- «Административно-территориальное деление Марий Эл», ред. 10.11.2026):
--   Мари-Турекский — NE: Малмыжский и Уржумский районы Кировской области;
--     SE: Балтасинский и Арский Татарстана; W: Сернурский и Параньгинский
--     районы Марий Эл. Адм. центр — пгт Мари-Турек; 6 поселений.
--     **Касается ЧЕТЫРЁХ наших активных районов** — максимум связности.
--   Моркинский — W: Звениговский и Советский (Марий Эл); N: Куженерский и
--     Параньгинский; E/S: Параньгинский и Волжский; **Арский и Атнинский
--     Татарстана**. Адм. центр — с. Морки; 10 поселений.
--   Новоторъяльский — N: Пижанский и Советский **Кировской области**; E:
--     Сернурский; S/SE: Советский (Марий Эл) и Куженерский; W: Оршанский
--     (Марий Эл). Адм. центр — пгт Новый Торъял; 5 поселений.
--
-- ⚠️ **Мари-Турекский и Моркинский НЕ граничат** — статья Мари-Турекского
-- называет Моркинский среди западных соседей, но статья Моркинского его не
-- называет. Разрешено третьим источником: Параньгинский район граничит «на
-- востоке с Мари-Турекским, на юге с Моркинским» — то есть стоит МЕЖДУ них,
-- и прямого ребра нет. Ребро не заводим (в списках соседей оно было бы ложью).
--
-- ⚠️ **Два «Советских района»** — Новоторъяльский на севере граничит с
-- Советским районом КИРОВСКОЙ области (наш `sovetsk`), а на юге — с
-- Советским районом МАРИЙ ЭЛ (в этой порции не берём). Сама Википедия это
-- оговаривает: «на севере и на юге района расположены муниципальные районы
-- двух разных субъектов РФ, имеющие одинаковые названия — “Советский район”».
-- Ловушка ровно того класса, что канон 109–117: одноимённый локалитет в пул
-- не берём.
--
-- Омонимы, выкинутые из локалитетов (сверка со списками локалитетов НАШИХ
-- 85 районов, 1306 имени, 30.11). Правило — канон 109–117, измеренный на сети:
--   а) ТОЧНОЕ имя, уже занятое другим регионом сети → выкидываем;
--   б) особый стем (у 1–2 регионов сети) → выкидываем: он уводит discovery
--      в чужой район; общие стемы («большой», «малый», «новый», «красный»…)
--      сеть терпит — ими полна половина её списков, выкидывать их нельзя;
--   в) особый стем, общий у ДВУХ районов этой же порции → оставляем более
--      крупный: иначе discovery тянет соседний район в свой пул;
--   г) стем, ловящий обычные слова («тат» → «читать», «статьи») → выкидываем
--      (та же грабля, что «Чита» в Пестрецах, P124).
--
--   Моркинский: «Октябрьский» (а) — точное имя в 7 регионах сети (elabuga,
--     laishevo, murashi, slobodskoy, sovetsk, zelenodolsk, zuevka);
--     «Большие Шали» (в) — стем «шал» совпадает со «Шали» (pestretsy),
--     тянет чужой район.
--   Новоторъяльский: «Кузнецы» (а) — точное имя в сети (suna);
--     «Пижанцы» (а) — точное имя в сети (pizhanka) + стем «пижанц».
--   Общие для порции: «Тат-Китня»/«Тат-Чодраял» (в, г) — стем «тат» общий у
--     двух районов порции и ловит «читать»/«статьи»; «Большое Опарино» (б) —
--     стем «опарин» = название района oparino, омоним уровня района;
--     «Шора» (в) — стем «шор» ⊂ «шоруньж» (Моркинский); «Нижний/Верхний
--     Турек» (б) — стем «турек» совпадает с «Русский Турек» (ur);
--     «Большое Танаково» (б) — стем «танаков» совпадает с «Танаково» (yaransk);
--     «Кугунур» (б) — «кугунур» ⊂ «Большой Кугунур» (tuzha); «Большая Нурма»
--     (б) — «нурм» совпадает с «Нурма» (mamadysh, pestretsy); «Нуж-Ключ» (б) —
--     «ключ» в сети у 8 регионов; «Лесной» (а) — точное имя в сети (verhnekame);
--     «Мари-Купта»/«Мари-Китня» (в) — «мар»-стем общий у районов порции.
--
-- Локалитеты — административные центры поселений (АТД, а не муниципальное
-- деление: Килемарский, Волжский, Новоторъяльский и Сернурский стали
-- муниципальными округами в 2024–2025, и брать центры МО оттуда — значит
-- взять другое деление), а сверх центров — крупнейшие населённые пункты
-- района, которых нет в списке центров.
--
-- Почему добор, а не только центры: в Марий Эле районов немного, и у двух
-- из трёх (Мари-Турекский — 6 поселений, Новоторъяльский — 5) центров
-- меньше восьми, а локалитет — это фильтр против чужих деревень: чем
-- больше точных имён, тем надёжнее фильтр. Критерий приёмки — «≥8
-- локалитетов на район» — добором выполняется; каждое имя взято по размеру
-- населения (ru.wikipedia, АТД ред. 10.11.2026) и проверено на омонимы.
--
-- Branding: полный шаблон из 9 тем кировской сетки, «района» (у Марий Эл
-- муниципальные районы, не округа). raicentr идёт в хештег (#<raicentr>),
-- поэтому без типа поселения: «пгт Мари-Турек» → «Мари-Турек».
--
-- Короткие адреса по канону «<код>_info<code региона>»: Кировская = 43,
-- Татарстан = 16, **Марий Эл = 12** (свободен). Программно используется
-- только vk_group_id, короткий адрес ни на что не влияет.
--
-- Группы и ключи — за владельцем (чек-лист активации):
--   МАРИЙ ЭЛ - ИНФО | Афиша, новости, события   (mari_el_info)
--   МАРИ-ТУРЕКСКИЙ - ИНФО | Афиша, новости, события   (mari_tureksky_info12)
--   МОРКИНСКИЙ - ИНФО | Афиша, новости, события   (morkinsky_info12)
--   НОВОТОРЪЯЛЬСКИЙ - ИНФО | Афиша, новости, события   (novotoryalsky_info12)
-- Затем: ключи COMM_<id> ×3, оформление (описание/обложка/аватар), предложка
-- включить, и только потом activate_regions.py --apply (гейт #025).

BEGIN;

-- Субъект. Группы ещё нет — создаёт владелец, поэтому is_active = FALSE и
-- vk_group_id = NULL. ON CONFLICT (code) — повторное применение не трогает
-- существующую запись.
INSERT INTO regions (code, name, vk_group_id, kind, is_active, created_at, updated_at)
VALUES ('mari_el_obl', 'МАРИЙ ЭЛ - ИНФО', NULL, 'oblast', FALSE, (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'))
ON CONFLICT (code) DO UPDATE SET kind = 'oblast';

-- Три района. Неактивны: публиковать некуда, группы нет.
INSERT INTO regions (code, name, vk_group_id, kind, parent_region_id, is_active)
SELECT v.code, v.name, NULL, 'raion',
       (SELECT id FROM regions WHERE code = 'mari_el_obl'), FALSE
FROM (VALUES
    ('mari_tureksky',   'МАРИ-ТУРЕКСКИЙ - ИНФО'),
    ('morkinsky',       'МОРКИНСКИЙ - ИНФО'),
    ('novotoryalsky',  'НОВОТОРЪЯЛЬСКИЙ - ИНФО')
) AS v(code, name)
WHERE NOT EXISTS (SELECT 1 FROM regions r WHERE r.code = v.code);

INSERT INTO region_configs (region_code, zagolovki, heshteg_local, text_post_maxsize_simbols, localities, created_at, updated_at)
SELECT * FROM (VALUES
(
    'mari_tureksky',
    '{
        "novost": "Новости Мари-Турекского района:",
        "reklama": "Объявления Мари-Турекского района:",
        "kultura": "Культура Мари-Турекского района:",
        "sport": "Спорт Мари-Турекского района:",
        "admin": "Власть и общество Мари-Турекского района:",
        "union": "Молодёжь и образование Мари-Турекского района:",
        "detsad": "Детские сады Мари-Турекского района:",
        "sosed": "Происшествия Мари-Турекского района:",
        "addons": "Мари-Турекский район — также:"
    }'::json,
    '{"raicentr": "Мари-Турек"}'::json,
    4096,
    '["Мари-Турек", "Большой Карлыган", "Косолапово", "Мари-Билямор", "Мариец", "Хлебниково", "Энгербал", "Сардаял", "Сысоево", "Нартас"]'::json,
    (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')
),
(
    'morkinsky',
    '{
        "novost": "Новости Моркинского района:",
        "reklama": "Объявления Моркинского района:",
        "kultura": "Культура Моркинского района:",
        "sport": "Спорт Моркинского района:",
        "admin": "Власть и общество Моркинского района:",
        "union": "Молодёжь и образование Моркинского района:",
        "detsad": "Детские сады Моркинского района:",
        "sosed": "Происшествия Моркинского района:",
        "addons": "Моркинский район — также:"
    }'::json,
    '{"raicentr": "Морки"}'::json,
    4096,
    '["Морки", "Зеленогорск", "Коркатово", "Красный Стекловар", "Себеусад", "Семисола", "Шиньша", "Шоруньжа", "Алмаметьево", "Азъял"]'::json,
    (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')
),
(
    'novotoryalsky',
    '{
        "novost": "Новости Новоторъяльского района:",
        "reklama": "Объявления Новоторъяльского района:",
        "kultura": "Культура Новоторъяльского района:",
        "sport": "Спорт Новоторъяльского района:",
        "admin": "Власть и общество Новоторъяльского района:",
        "union": "Молодёжь и образование Новоторъяльского района:",
        "detsad": "Детские сады Новоторъяльского района:",
        "sosed": "Происшествия Новоторъяльского района:",
        "addons": "Новоторъяльский район — также:"
    }'::json,
    '{"raicentr": "Новый Торъял"}'::json,
    4096,
    '["Новый Торъял", "Масканур", "Пектубаево", "Старый Торъял", "Чуксола", "Большая Лумарь", "Куанпамаш", "Чобыково", "Шемермучаш", "Ожигановский"]'::json,
    (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')
)
) AS v(region_code, zagolovki, heshteg_local, text_post_maxsize_simbols, localities, created_at, updated_at)
WHERE NOT EXISTS (SELECT 1 FROM region_configs rc WHERE rc.region_code = v.region_code);

-- Соседи новых районов. Только коды, существующие в таблице regions.
--
-- ВНИМАНИЕ на коды: Арск — arsk, Атня — atnya (не atnya с лишней буквой и
-- не arsk). Опечатка в коде соседа даёт «висящего» соседа, а проверка
-- симметрии ниже это ловит.
UPDATE regions SET neighbors = 'bal,mi,ur,arsk' WHERE code = 'mari_tureksky';
UPDATE regions SET neighbors = 'arsk,atnya' WHERE code = 'morkinsky';
UPDATE regions SET neighbors = 'pizhanka,sovetsk' WHERE code = 'novotoryalsky';

-- Обратные связи для уже живых (идемпотентно: новый код дописывается, если его
-- ещё нет в списке). Значения — текущие на 30.11 ПЛЮС новые коды.
UPDATE regions SET neighbors =
  CASE
    WHEN neighbors IS NULL OR neighbors = '' THEN 'mari_tureksky'
    WHEN neighbors LIKE '%mari_tureksky%' THEN neighbors
    ELSE neighbors || ',mari_tureksky'
  END
WHERE code IN ('mi', 'ur', 'bal');

-- Арск получает обе новые связи: и Мари-Турекский, и Моркинский.
UPDATE regions SET neighbors =
  CASE WHEN neighbors LIKE '%mari_tureksky%' THEN neighbors
       ELSE COALESCE(neighbors, '') || ',mari_tureksky' END
  || CASE WHEN neighbors LIKE '%morkinsky%' THEN ''
       ELSE ',morkinsky' END
WHERE code = 'arsk';

UPDATE regions SET neighbors =
  CASE
    WHEN neighbors IS NULL OR neighbors = '' THEN 'morkinsky'
    WHEN neighbors LIKE '%morkinsky%' THEN neighbors
    ELSE neighbors || ',morkinsky'
  END
WHERE code = 'atnya';

UPDATE regions SET neighbors =
  CASE
    WHEN neighbors IS NULL OR neighbors = '' THEN 'novotoryalsky'
    WHEN neighbors LIKE '%novotoryalsky%' THEN neighbors
    ELSE neighbors || ',novotoryalsky'
  END
WHERE code IN ('pizhanka', 'sovetsk');

COMMIT;

-- Проверка после применения:
--   SELECT code, name, is_active, vk_group_id, neighbors FROM regions
--   WHERE code IN ('mari_el_obl','mari_tureksky','morkinsky','novotoryalsky')
--   ORDER BY code;
-- Симметрия (пустая выдача = все связи двусторонние):
--   SELECT a.code, b.code FROM regions a JOIN regions b
--     ON b.code = ANY(string_to_array(a.neighbors, ','))
--   WHERE NOT (a.code = ANY(string_to_array(coalesce(b.neighbors,''), ',')));
-- Отсутствие «висящих» соседей:
--   SELECT a.code, b.code FROM regions a, unnest(string_to_array(coalesce(a.neighbors,''), ',')) AS b(code)
--   WHERE b.code <> '' AND NOT EXISTS (SELECT 1 FROM regions r WHERE r.code = b.code);
-- Отсутствие самоссылок:
--   SELECT code FROM regions
--   WHERE code = ANY(string_to_array(coalesce(neighbors,''), ','));
-- Родитель у всех трёх — mari_el_obl:
--   SELECT code, parent_region_id FROM regions
--   WHERE code IN ('mari_tureksky','morkinsky','novotoryalsky');
--
-- Rollback (значения соседей на боевой базе на 30.11.2026):
-- UPDATE regions SET neighbors = 'bal,klz,kukmor,leb,nema,nolinsk,ur,verhoshizhem,vp' WHERE code = 'mi';
-- UPDATE regions SET neighbors = 'bal,klz,kukmor,leb,mi,nema,nolinsk,sovetsk,verhoshizhem,vp' WHERE code = 'ur';
-- UPDATE regions SET neighbors = 'arsk,klz,kukmor,mi,saby,ur,vp' WHERE code = 'bal';
-- UPDATE regions SET neighbors = 'atnya,bal,pestretsy,saby,tyulyachi,vysokaya_gora' WHERE code = 'arsk';
-- UPDATE regions SET neighbors = 'arsk,vysokaya_gora' WHERE code = 'atnya';
-- UPDATE regions SET neighbors = 'arbazh,leb,sovetsk,yaransk' WHERE code = 'pizhanka';
-- UPDATE regions SET neighbors = 'arbazh,leb,nolinsk,pizhanka,ur,verhoshizhem' WHERE code = 'sovetsk';
-- DELETE FROM region_configs WHERE region_code IN ('mari_tureksky','morkinsky','novotoryalsky');
-- DELETE FROM regions WHERE code IN ('mari_tureksky','morkinsky','novotoryalsky','mari_el_obl');
