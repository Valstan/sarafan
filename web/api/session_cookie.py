"""Сессионная cookie — ОДНО место для её атрибутов.

Правило «как выглядит наша сессионная cookie» должно быть одно на проект.
Издателей у неё три: вход по паролю (``/api/auth/login``), выход
(``/api/auth/logout``) и вход в кабинет по одноразовой ссылке
(``/api/advertiser/entry``). Пока атрибуты жили в ``web/api/auth.py``, вторая
выдача cookie была бы копией копии — а копия cookie расходится тихо: браузер
принимает не тот домен, и человек «входит» и сразу вылетает.

Домен зоны (``SESSION_COOKIE_DOMAIN``) — общий вход экосистемы: cookie
кладётся на весь ``.вмалмыже.рф``, и ЕСА читает её своей.
"""

from __future__ import annotations

import os
from typing import Optional

from fastapi import Response

from modules.radar.auth import (
    SESSION_COOKIE,
    SESSION_TTL_SECONDS,
    issue_session_token,
    password_fragment,
)


def cookie_domain() -> Optional[str]:
    """Домен cookie: env ``SESSION_COOKIE_DOMAIN`` расшаривает её на поддомены зоны.

    Пусто (дефолт) = host-only, как раньше.
    """
    return os.getenv("SESSION_COOKIE_DOMAIN") or None


def set_session_cookie(response: Response, user) -> None:
    """Выдать сессионную cookie пользователю ``user``.

    Фрагмент хэша пароля (``pf``) — часть токена: смена пароля гасит старые
    сессии. У соц-only аккаунтов без пароля фрагмент считается от пустой
    строки (миграция 052), и это же значение проверяет гейт.
    """
    token = issue_session_token(user.id, user.role, password_fragment(user.password_hash or ""))
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        # На проде cookie ходит только по HTTPS; локальный dev (http) выключает env'ом.
        secure=os.getenv("SESSION_COOKIE_SECURE", "1") == "1",
        domain=cookie_domain(),
    )


def clear_session_cookie(response: Response) -> None:
    """Погасить сессионную cookie (тот же набор атрибутов, иначе браузер не снимет)."""
    response.delete_cookie(SESSION_COOKIE, domain=cookie_domain())
