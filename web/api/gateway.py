"""VK-шлюз (``/api/gateway``) — read-only ворота доступа в VK для других проектов.

Назначение. У владельца несколько проектов (@valstan). Когда другому проекту
(или его AI-сессии) нужно «сходить в VK — проанализировать сообщество, скачать
данные, импортировать на сайт», он упирается в закрытость VK 2026. SARAFAN —
внутренняя кухня VK (рабочие токены, клиент, smart-routing с cooldown,
per-token rate-limiter). Шлюз даёт это наружу безопасно.

Модель — «исполни и верни», НЕ «выдай токен». VK привязывает user-токен к IP
выпуска: чужой проект с нашим токеном со своего сервера получит ``error 5
(access_token was given to another ip address)``. Поэтому задачу исполняет
SARAFAN своим токеном, наружу уходит только результат.

Защита:
- авторизация — API-ключ на проект (БД ``gateway_keys`` — единый источник,
  env ``GATEWAY_KEY_<PROJECT>`` — bootstrap-fallback; см.
  :mod:`modules.gateway.keys`), сравнение constant-time; в логи пишем только
  имя проекта, не секрет;
- привязка к владельцу (D-047, миграция 085): у ключа список разрешённых
  ``owner_id``/screen names (:mod:`modules.gateway.scope`) — вызов по чужой
  цели или без явной цели → 403; ключ без привязки owner-scoped не читает;
- квота на ключ (:class:`modules.gateway.quota.GatewayQuota`) — чтобы один
  потребитель не выел общий VK-бюджет;
- агрегатный бюджет шлюза (env ``GATEWAY_GLOBAL_QUOTA_PER_MIN``) — сумма по
  всем потребителям держится ниже лимитов VK с запасом; превышение → 429
  потребителю, а НЕ проглатывание в счёт токена (мандат brain 2026-07-12);
- самозащита токена — переиспользуем ``TokenPolicy`` (cooldown 5/17/29) +
  per-token rate-limiter внутри ``VKClient``;
- only-read allowlist (``GATEWAY_READ_METHODS``).

Auth-гейт приложения (session-cookie) шлюз НЕ трогает: ``/api/gateway`` в
``PUBLIC_PREFIXES`` middleware/auth_gate.py — у шлюза своя API-key защита.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field

from config.gateway import (
    GATEWAY_READ_METHODS,
    gateway_disabled,
    get_gateway_global_quota_per_min,
    get_gateway_quota_per_day,
    get_gateway_quota_per_min,
)
from database.connection import AsyncSessionLocal
from modules.vk_token_router import TokenOp, TokenPolicy

logger = logging.getLogger(__name__)
router = APIRouter()

# VK error codes, при которых токен ушёл в cooldown — пробуем следующий кандидат.
_TOKEN_COOLDOWN_CODES = (5, 17, 29)


# ---------------------------------------------------------------------------
# Зависимости: авторизация и квота
# ---------------------------------------------------------------------------
async def require_api_key(
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
) -> str:
    """Проверить API-ключ; вернуть ИМЯ проекта (для квоты/логов).

    401 при отсутствии или несовпадении. Ключ ищется по SHA-256 (в БД самого
    значения нет — миграции 074/075), сравнение constant-time
    (``hmac.compare_digest``). Секрет в логи не попадает.

    Логирование отказов (v2, страница статистики): **переданный, но неверный**
    ключ пишем в ``gateway_requests`` под проектом ``(unknown)`` — это сигнал
    (мис-конфиг потребителя / прицельный перебор), владельцу полезно видеть.
    **Пустой** ключ (``Missing``) НЕ логируем: публичный домен постоянно метут
    интернет-сканеры без ключа — иначе зальёт таблицу шумом.
    """
    if not x_api_key:
        raise HTTPException(status_code=401, detail="Missing X-API-Key")
    from modules.gateway.keys import resolve_gateway_key_name

    name = await resolve_gateway_key_name(x_api_key)
    if name:
        return name
    logger.warning("gateway: rejected request with unknown API key")
    from modules.gateway.usage import record_request

    await record_request("(unknown)", "auth", "-", None, status=401, ok=False)
    raise HTTPException(status_code=401, detail="Unknown API key")


def _consume_quota(key_name: str) -> tuple[bool, int]:
    """Расход квоты ключа — целиком синхронный Redis.

    Отдельная синхронная функция, потому что её зовут **из потока**: клиент
    Redis у шлюза обычный (sync), и connect с ретраями из корутины заблокировал
    бы поток петли веба на секунды (P253). Тот же приём, что и в
    ``modules/discovery/ai_categorizer.py``.
    """
    from modules.gateway.quota import GatewayQuota
    from modules.vk_monitor.rate_limiter import _build_redis_client

    quota = GatewayQuota(
        _build_redis_client(),
        get_gateway_quota_per_min(),
        get_gateway_quota_per_day(),
    )
    return quota.check_and_consume(key_name)


def _consume_global_quota() -> tuple[bool, int]:
    """Расход агрегатного бюджета шлюза — см. ``_consume_quota``."""
    from modules.gateway.quota import GatewayQuota
    from modules.vk_monitor.rate_limiter import _build_redis_client

    global_quota = GatewayQuota(_build_redis_client(), get_gateway_global_quota_per_min(), 0)
    return global_quota.check_and_consume("__gateway__", day=False)


async def enforce_quota(key_name: str = Depends(require_api_key)) -> str:
    """Учесть запрос в квоте проекта; 429 + Retry-After при превышении.

    Превышение квоты пишем в ``gateway_requests`` (v2): известный проект, статус
    429 — на странице статистики видно, кто упёрся в лимит.
    """
    allowed, retry_after = await asyncio.to_thread(_consume_quota, key_name)
    if not allowed:
        logger.info("gateway: quota exceeded for %s (retry_after=%ss)", key_name, retry_after)
        from modules.gateway.usage import record_request

        await record_request(
            key_name, "quota", "-", {"retry_after": retry_after}, status=429, ok=False
        )
        raise HTTPException(
            status_code=429,
            detail="Quota exceeded",
            headers={"Retry-After": str(retry_after)},
        )

    # Слой 2 (мандат brain 2026-07-12): агрегатный бюджет шлюза — сумма по всем
    # потребителям держится ниже лимитов VK с запасом. Проверяется ПОСЛЕ
    # per-consumer квоты (чтобы долбящий потребитель получал свой 429, не выедая
    # общий бюджет) и ДО расхода токена: превышение → 429 потребителю, а не
    # проглатывание запроса в счёт VK-токена.
    global_per_min = get_gateway_global_quota_per_min()
    if global_per_min > 0:
        allowed, retry_after = await asyncio.to_thread(_consume_global_quota)
        if not allowed:
            logger.info(
                "gateway: GLOBAL budget exceeded (by %s, retry_after=%ss)", key_name, retry_after
            )
            from modules.gateway.usage import record_request

            await record_request(
                key_name,
                "quota-global",
                "-",
                {"retry_after": retry_after},
                status=429,
                ok=False,
            )
            raise HTTPException(
                status_code=429,
                detail="Gateway budget exceeded",
                headers={"Retry-After": str(retry_after)},
            )
    return key_name


def _check_enabled() -> None:
    if gateway_disabled():
        raise HTTPException(status_code=503, detail="gateway disabled")


async def _run_and_log(
    project: str, endpoint: str, method: str, params: Dict[str, Any]
) -> Dict[str, Any]:
    """Исполнить read-вызов и записать его в лог статистики (best-effort).

    Перед исполнением — проверка привязки ключа к владельцу (D-047): цель
    вызова обязана быть явной и разрешённой этому ключу. Отказ виден на
    /gateway-stats как 403 — потребитель с неполной привязкой диагностируется
    по логу, а не молчаливой пустотой.
    """
    from modules.gateway.scope import check_call_scope
    from modules.gateway.usage import record_request

    refusal = await check_call_scope(project, method, params)
    if refusal is not None:
        logger.info("gateway: %s scope-refused %s (%s): %s", project, method, endpoint, refusal)
        await record_request(project, endpoint, method, params, status=403, ok=False)
        raise HTTPException(status_code=403, detail=refusal)

    start = time.monotonic()
    try:
        result = await _gateway_vk_read(method, params)
    except HTTPException as e:
        await record_request(project, endpoint, method, params, status=e.status_code, ok=False)
        raise
    duration_ms = int((time.monotonic() - start) * 1000)
    ok = bool(result.get("ok"))
    error_code = None if ok else (result.get("error") or {}).get("error_code")
    await record_request(
        project,
        endpoint,
        method,
        params,
        status=200,
        ok=ok,
        error_code=error_code,
        duration_ms=duration_ms,
    )
    return result


# ---------------------------------------------------------------------------
# Исполнитель read-вызова
# ---------------------------------------------------------------------------
async def _gateway_vk_read(method: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Исполнить read-вызов VK через ``TokenPolicy`` + ``VKClient``.

    Перебирает read-кандидатов: на cooldown-коде (5/17/29) фиксирует ошибку и
    пробует следующий токен; на иной VK-ошибке возвращает её как есть; на
    успехе сбрасывает счётчик ошибок и возвращает ``{"ok": True, "response": ...}``.

    ``VKClient.api_call`` синхронный и блокирует на per-token rate-limit —
    исполняем в пуле потоков (``asyncio.to_thread``), чтобы не вешать event loop.
    """
    from modules.vk_monitor.vk_client import VKClient

    async with AsyncSessionLocal() as session:
        policy = TokenPolicy(session)
        candidates = await policy.pick(TokenOp.READ)
        if not candidates:
            raise HTTPException(status_code=503, detail="no VK read-token available")

        last_error: Optional[Dict[str, Any]] = None
        for cand in candidates:
            client = VKClient(cand.token)
            result = await asyncio.to_thread(client.api_call, method, params)
            if isinstance(result, dict) and "error" in result:
                code = int(result["error"].get("error_code") or 0)
                await policy.report_error(cand.name, code)
                last_error = result["error"]
                if code in _TOKEN_COOLDOWN_CODES:
                    continue  # токен в cooldown → следующий кандидат
                return {"ok": False, "error": last_error}  # доменная VK-ошибка
            await policy.report_success(cand.name)
            return {"ok": True, "response": result}

        return {"ok": False, "error": last_error or {"error_msg": "all read-tokens failed"}}


# ---------------------------------------------------------------------------
# Эндпоинты
# ---------------------------------------------------------------------------
class GatewayCallIn(BaseModel):
    method: str = Field(..., min_length=1, max_length=64)
    params: Dict[str, Any] = Field(default_factory=dict)


@router.post("/call")
async def gateway_call(body: GatewayCallIn, key_name: str = Depends(enforce_quota)):
    """Универсальная дверь: исполнить любой read-метод VK из allowlist.

    Body: ``{"method": "wall.get", "params": {"owner_id": -1, "count": 5}}``.
    Метод вне ``GATEWAY_READ_METHODS`` → 400 (защита от write-вызовов).
    """
    _check_enabled()
    if body.method not in GATEWAY_READ_METHODS:
        from modules.gateway.usage import record_request

        await record_request(key_name, "call", body.method, body.params, status=400, ok=False)
        raise HTTPException(status_code=400, detail=f"method not allowed: {body.method}")
    logger.info("gateway: %s called %s", key_name, body.method)
    return await _run_and_log(key_name, "call", body.method, body.params)


@router.get("/community")
async def gateway_community(
    group: str = Query(..., description="ID или screen_name сообщества"),
    fields: str = Query(
        "description,members_count,activity,status,screen_name,photo_200,site,contacts",
        description="CSV полей groups.getById",
    ),
    key_name: str = Depends(enforce_quota),
):
    """Инфо о сообществе (``groups.getById``) — удобная обёртка над /call."""
    _check_enabled()
    logger.info("gateway: %s community %s", key_name, group)
    return await _run_and_log(
        key_name, "community", "groups.getById", {"group_ids": group, "fields": fields}
    )


@router.get("/wall")
async def gateway_wall(
    owner_id: int = Query(..., description="ID владельца стены (сообщество — со знаком минус)"),
    count: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    key_name: str = Depends(enforce_quota),
):
    """Последние посты со стены (``wall.get``) — удобная обёртка над /call."""
    _check_enabled()
    logger.info("gateway: %s wall %s (count=%s)", key_name, owner_id, count)
    return await _run_and_log(
        key_name, "wall", "wall.get", {"owner_id": owner_id, "count": count, "offset": offset}
    )
