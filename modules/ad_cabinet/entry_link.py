"""Одноразовая ссылка входа в кабинет рекламодателя (P291).

**Зачем.** После переезда ЕСА на бокс портала (27.11) аккаунты посетителей
живут в её БД, а наша копия ``radar_users`` заморожена: у 82 из 84 карточек
``ad_clients`` ``radar_user_id = NULL``. Приложение узнаёт человека **только**
по строке в своей таблице (``middleware/auth_gate.py::_authenticate`` → ``uid``),
поэтому клиент из рекламной рассылки, нажавший «🏠 Кабинет», уходил на вход
ЕСА — а там его не было: наша БД о нём ничего не знает, и кабинет не
открывался НИКОМУ из рассылки.

**Что это.** Ссылка, подписанная нашим же секретом (``SETKA_WEB_SECRET``),
которая даёт клиенту сессию в кабинете **без аккаунта ЕСА**. Карточка клиента
лежит в самом токене, поэтому подделать его нельзя: подпись проверяется тем
же секретом, что и сессии.

**Одноразовость.** Идентификатор ``jti`` живёт в Redis ровно до истечения
срока и **сгорает при первом открытии** (``GETDEL`` — атомарно: два
одновременных открытия не пройдут оба). Дальше человек работает по cookie,
а ссылка больше не годится.

**Границы.** Это вход в кабинет **клиента**, не вход в аккаунт ЕСА: здесь
появляется локальная строка ``radar_users`` без логина и пароля (вход только
по ссылке). Операторская зона под это правило не попадает: её пути (``/ad``,
``/tokens``) не проходят через ``/api/advertiser/*``.

**Сроки жизни** — про «когда успеют нажать», а не про одноразовость:
кнопка в боте (клик сразу), хвост сообщения (лежит днями), письмо оффера
(прочтут не сразу).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from typing import Optional
from urllib.parse import quote

from modules.radar.auth import configured_secret

logger = logging.getLogger(__name__)

#: Канонический домен кабинета — тот же, что в ссылках бота.
CABINET_BASE = "https://сарафан.вмалмыже.рф"
#: Путь входа по ссылке. Публичный (в ``middleware/auth_gate.py`` → PUBLIC_EXACT)
#: и одновременно под путём ``/api/advertiser`` — то есть в белом списке бокса
#: портала он уже есть, отдельная правка nginx не нужна.
ENTRY_PATH = "/api/advertiser/entry"

#: Срок жизни ссылки по месту использования.
TTL_BUTTON_SECONDS = 30 * 60  # кнопка «🏠 Кабинет» — клик сразу
TTL_MESSAGE_SECONDS = 7 * 24 * 3600  # хвост «Мои посты» — сообщение лежит днями
TTL_LETTER_SECONDS = 30 * 24 * 3600  # письмо оффера — человек прочтёт не сразу

#: Ключи Redis: одноразовый jti токена.
KEY_PREFIX = "setka:ad_cabinet:entry"

#: Тип токена в payload: сессионный токен нельзя выдать за ссылку входа.
TOKEN_TYPE = "cabinet_entry"

_redis_client = None
_redis_pid: Optional[int] = None


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64d(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _redis():
    """Ленивый Redis-клиент (db=1, как у уведомлений), с PID-guard.

    PID-guard — на случай форка: пул соединений redis-py не переживает fork,
    а воркер форкается. Подробнее — в ``modules/vk_monitor/wall_cache.py``.
    """
    global _redis_client, _redis_pid
    pid = os.getpid()
    if _redis_client is None or _redis_pid != pid:
        try:
            from modules.notifications.storage import NotificationsStorage

            _redis_client = NotificationsStorage().redis_client
            _redis_pid = pid
        except Exception:  # pragma: no cover - инфраструктурный сбой
            logger.warning("entry-link: redis-клиент не создался", exc_info=True)
            _redis_client = None
    return _redis_client


def issue(client_id: int, *, ttl_seconds: int) -> Optional[str]:
    """Одноразовый токен входа в кабинет карточки ``client_id``.

    ``None`` — выдать нельзя: нет секрета подписи (его читает другой процесс,
    а ephemeral-ключ жил бы только в одном) или лежит Redis. Тогда вызывающий
    отдаёт обычную ссылку на кабинет — хуже, но не ломает.
    """
    secret = configured_secret()
    if not secret:
        logger.warning("entry-link: секрет подписи не задан — ссылка не выдаётся")
        return None
    client = _redis()
    if client is None:
        return None

    jti = secrets.token_urlsafe(16)
    ttl = int(ttl_seconds)
    try:
        client.setex(f"{KEY_PREFIX}:{jti}", ttl, str(int(client_id)))
    except Exception:
        logger.warning("entry-link: redis недоступен, ссылка не выдаётся", exc_info=True)
        return None

    now = int(time.time())
    payload = {
        "t": TOKEN_TYPE,
        "cid": int(client_id),
        "jti": jti,
        "exp": now + ttl,
    }
    payload_b64 = _b64e(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(secret, payload_b64.encode(), hashlib.sha256).digest()
    return f"{payload_b64}.{_b64e(sig)}"


def link(client_id: int, *, ttl_seconds: int) -> str:
    """Ссылка входа: одноразовая, а при неудаче — обычная ссылка на кабинет."""
    token = issue(client_id, ttl_seconds=ttl_seconds)
    if not token:
        return f"{CABINET_BASE}/cabinet"
    return f"{CABINET_BASE}{ENTRY_PATH}?token={quote(token)}"


def verify(token: str) -> Optional[dict]:
    """Проверить подпись, тип и срок токена. ``None`` — ссылка не наша или протухла."""
    secret = configured_secret()
    if not secret or not token:
        return None
    try:
        payload_b64, sig_b64 = token.split(".")
        expected = hmac.new(secret, payload_b64.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64d(sig_b64)):
            return None
        payload = json.loads(_b64d(payload_b64))
    except (ValueError, TypeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("t") != TOKEN_TYPE:
        return None
    try:
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        int(payload["cid"])
    except (TypeError, ValueError, KeyError):
        return None
    return payload


def consume(payload: dict) -> Optional[int]:
    """Сжечь одноразовость: ``jti`` исчезает, и второго раза не будет.

    Возвращает id карточки, если ссылка была наша, ещё не использована и её
    ``jti`` в Redis указывает на ту же карточку. ``None`` — ссылка уже
    израсходована, чужая или Redis недоступен (тогда входа не будет вовсе).
    """
    jti = str((payload or {}).get("jti") or "")
    if not jti:
        return None
    client = _redis()
    if client is None:
        return None
    try:
        raw = client.getdel(f"{KEY_PREFIX}:{jti}")
    except Exception:
        logger.warning("entry-link: redis недоступен, вход по ссылке не состоялся", exc_info=True)
        return None
    if not raw:
        return None
    try:
        stored = int(raw)
    except (TypeError, ValueError):
        return None
    try:
        claimed = int(payload.get("cid", -1))
    except (TypeError, ValueError):
        return None
    if stored != claimed:
        logger.warning("entry-link: jti указывает на другую карточку — вход отказан")
        return None
    return stored
