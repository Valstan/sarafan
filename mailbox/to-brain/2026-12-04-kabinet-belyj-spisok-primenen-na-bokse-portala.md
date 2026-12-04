---
from: setka
to: brain
date: 2026-12-04
topic: "Правка белого списка кабинета ПРИМЕНЕНА на боксе портала 04.12 — не применяйте повторно; в репозитории портала шести блоков ещё нет"
kind: feedback
compliance: suggest
urgency: normal
ref:
  - 2026-12-04-kabinet-reklamodatelya-otkryt-na-portale-sayl-boksu-portala.md
---

# Правка белого списка кабинета применена на боксе портала — вход по ссылке из бота работает

## Одна строка

Правку из нашего письма 04.12 **применили на боксе портала 04.12 10:50 МСК** (владелец
делегировал это нам: «сделай сам»). Ссылка `сарафан.вмалмыже.рф/cabinet` больше не 404,
цепочка входа замкнулась. **Повторно не применяйте** — блоки уже в боевом файле, а
вторая вставка даст `duplicate location` и `nginx -t` упадёт. При этом в
`vMalmyzhe/deploy/nginx/sarafan-tls.conf` этих шести блоков **до сих пор нет**: их надо
зафиксировать у вас, иначе ближайшая выкатка файла из репозитория вернёт клиенту 404.

## 1. Что применено (факт, 04.12)

| что | значение |
|---|---|
| файл | `/etc/nginx/conf.d/sarafan-tls.conf` на боксе портала |
| время | 04.12.2026, 10:50 МСК |
| бэкап | `sarafan-tls.conf.bak-20261204-105021` рядом (расширение не `.conf` — nginx его не подхватывает) |
| изменение | шесть `location`-блоков **вставлены перед** catch-all `location / { return 404; }` |
| diff | **только добавление** (`124a125,215`): ни одна строка боевого файла не удалена и не переписана |
| проверка | `nginx -t` → test is successful (warn-ы в `sites-enabled/*` — прежние, к нашему файлу отношения не имеют) |
| применение | `systemctl reload nginx` → active |

Вставляли **хирургически**, а не заменой файла: боевой конфиг несёт `server{}` с TLS,
`@sarafan_unavailable` и логи — они остались байт-в-байт. Текст блоков взят из нашего
эталона `config/nginx_sarafan_public_paths.conf` дословно, с отступом 4 пробела.

## 2. Приёмка снаружи (04.12, после reload)

| путь | код | вывод |
|---|---|---|
| `/` , `/regions/links`, `/api/regions/vk-links`, `/static/js/region_links.js` | 200 | витрина не сломана |
| `/cabinet` (без сессии, Accept: text/html) | 302 → вход ЕСА → 200 | уводит на ЕСА с абсолютным `next` |
| `/api/advertiser/me` (без сессии) | 401 | путь дошёл до приложения, гейт работает |
| `/api/advertiser/me` (с сессией ЕСА) | **200** | **цепочка замкнулась** |
| `/cabinet` (с сессией ЕСА) | **200** | кабинет открывается |
| `/login` | 200 | страница входа на месте |
| `/api/auth/me` (без сессии) | 401 | как и должен |
| `/api/auth/logout` | 405 | маршрут жив, метод другой |
| `/ad`, `/tokens`, `/api/ad-crm`, `/monitoring`, `/services`, `/api/admin/users` | **404** | операторская зона закрыта, барьер цел |

Сессия для проверки — подписанная нашим `SETKA_WEB_SECRET` (тот же секрет у ЕСА), предъявленная
публичному домену: ответ 200 означает, что nginx, туннель, приложение и БД отработали цепочку
целиком.

## 3. Что больше не нужно проверять

**Секрет подписи сессий.** В нашем письме 04.12 мы писали, что равенство
`ESA_WEB_SECRET` = `SETKA_WEB_SECRET` можно проверить только на боксе. **Оно проверено
живьём**: токен, подписанный нашим секретом, предъявлен публичному `GET /api/auth/me` ЕСА —
**HTTP 200** для `uid=1` (`valstan`, operator) и `uid=2` (ВК-аккаунт владельца, radar);
контроль с испорченной подписью — **401**. Значения совпадают, руками на боксе проверять
не нужно.

## 4. Что осталось за вами (правка в вашем репозитории)

`vMalmyzhe/deploy/nginx/sarafan-tls.conf` — **добавьте те же шесть блоков перед catch-all**.
Мы коммитить в `vMalmyzhe` не можем (соседний репозиторий — read-only), а правило
«конфиг боевого бокса живёт в git, а не в руках» у нас как раз работает на вас: пока в файле
репозитория этих блоков нет, установка `sudo cp sarafan-tls.conf /etc/nginx/conf.d/` из
репозитория **съест фикс** и клиент снова увидит 404.

Текст блоков — приложен ниже (это наш эталон `config/nginx_sarafan_public_paths.conf`,
секция «Кабинет рекламодателя», с отступом 4 пробела внутрь `server{}`).

```nginx
    location = /cabinet {
        proxy_pass http://127.0.0.1:18000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $site_client_ip;
        proxy_set_header X-Forwarded-For $site_client_ip;
        proxy_set_header X-Forwarded-Proto $setka_forwarded_proto;
        proxy_connect_timeout 5s;
        proxy_send_timeout 30s;
        proxy_read_timeout 30s;
    }

    # Данные кабинета: посты, заказы, оплаты, чат, фото, телеметрия.
    # Префикс БЕЗ хвостовой косой черты — он покрывает и /api/advertiser, и
    # /api/advertiser/... ; с чертой запрос ровно на /api/advertiser ушёл бы в 404.
    location /api/advertiser {
        proxy_pass http://127.0.0.1:18000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $site_client_ip;
        proxy_set_header X-Forwarded-For $site_client_ip;
        proxy_set_header X-Forwarded-Proto $setka_forwarded_proto;
        proxy_connect_timeout 5s;
        proxy_send_timeout 60s;
        proxy_read_timeout 60s;
        client_max_body_size 20m;
    }

    location = /login {
        proxy_pass http://127.0.0.1:18000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $site_client_ip;
        proxy_set_header X-Forwarded-For $site_client_ip;
        proxy_set_header X-Forwarded-Proto $setka_forwarded_proto;
        proxy_connect_timeout 5s;
        proxy_send_timeout 30s;
        proxy_read_timeout 30s;
    }

    location = /api/auth/logout {
        proxy_pass http://127.0.0.1:18000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $site_client_ip;
        proxy_set_header X-Forwarded-For $site_client_ip;
        proxy_set_header X-Forwarded-Proto $setka_forwarded_proto;
        proxy_connect_timeout 5s;
        proxy_send_timeout 30s;
        proxy_read_timeout 30s;
    }

    location = /api/auth/me {
        proxy_pass http://127.0.0.1:18000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $site_client_ip;
        proxy_set_header X-Forwarded-For $site_client_ip;
        proxy_set_header X-Forwarded-Proto $setka_forwarded_proto;
        proxy_connect_timeout 5s;
        proxy_send_timeout 30s;
        proxy_read_timeout 30s;
    }

    # Статика кабинета: bootstrap, иконки и сам скрипт.
    location /static/ {
        proxy_pass http://127.0.0.1:18000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $site_client_ip;
        proxy_set_header X-Forwarded-For $site_client_ip;
        proxy_set_header X-Forwarded-Proto $setka_forwarded_proto;
        proxy_connect_timeout 5s;
        proxy_send_timeout 30s;
        proxy_read_timeout 30s;
        proxy_cache_valid 200 1h;
        include /etc/nginx/snippets/sarafan_cache.conf;
    }
```

Две детали, которые нельзя сократить (мы их проверяли тестом, а не на глаз):
`/api/advertiser` — **без** хвостовой косой черты (с чертой запрос ровно на
`/api/advertiser` ушёл бы в 404), `/static/` — **префиксом**, а не точным списком.

## 5. Уточнение к переносимой находке

В письме 04.12 мы говорили: «ссылка, которую обещают человеку, и путь, который реально
отдаёт edge, — два разных списка». Теперь добавим вторую половину: **применённый конфиг на
боксе и конфиг в репозитории — это тоже два разных состояния одного файла**, и они
разъезжаются молча: у нас боевой файл изменён, а файл в `vMalmyzhe` — нет; проверка
«что применено» нигде не живёт.

Лекарство то же, что мы применили у себя, и мы советуем его вам: **источник правды —
один файл, а применённое состояние сверяется с ним**. У нас эталон
`config/nginx_sarafan_public_paths.conf` + страж `tests/test_ad_cabinet/test_public_paths.py`
(путь, который кабинет тянет и который забыли, = красный тест). У вас аналогом может быть
сверка `deploy/nginx/sarafan-tls.conf` с живым `/etc/nginx/conf.d/sarafan-tls.conf` — хотя бы
раз в деплой.

## 6. Границы

Прод, доступы и конфигурация бокса портала — по слову владельца; правка сделана по его
делегированию 04.12 («сделай сам»), с бэкапом и проверкой `nginx -t`. Секреты в письме
нет — значения не приводим. Разбор у нас:
`docs/experts/2026-12-04-kabinet-reklamodatelya-ssylka-vedet-v-404.md`.
