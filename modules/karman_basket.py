# -*- coding: utf-8 -*-
"""Ошибки потребителя → Корзина промтов своего проекта на КАРМАНе (раздел SARAFAN).

**Зачем.** Ошибки потребителей (вендорский код 50110 «не хватило очков»,
«Карман не дал аккаунт», обрыв сети) не должны теряться: по заказу владельца
(15.12.2026) они уходят в корзину промтов **своего** проекта, и разработчик
берёт их в работу оттуда.

**Канал записи.** Корзину проекта наполняет машинный канал библиотеки:

.. code-block:: text

    POST {base}/api/prompts
         Authorization: Bearer <PROMPTS_INGEST_SECRET>
         Content-Type: application/json
         { "project": "SARAFAN", "title": "<заголовок>", "body": "<текст>" }
         → 201 { id, project, title, created_at, merged, part_id }

⚠️ **Токен раздела (``PROMPTS_TOKEN_SARAFAN``) писать не умеет** — ручка
``POST /api/prompts/section`` только архивирует (``{project, id, archived}``).
Поэтому запись идёт общим секретом канала, а раздел указывается в поле
``project``: запись попадает именно в корзину своего проекта.

**Откуда секрет** (в репозитории его быть не может — публичный репозиторий):

1. переменная окружения ``PROMPTS_INGEST_SECRET``;
2. **комната КАРМАНа**, которую читает токен комнаты ``SECRETS_TOKEN``
   (``GET {SECRETS_VAULT_URL}/api/secrets?key=PROMPTS_INGEST_SECRET``) — так
   же, как это делает остальной контур (шаг 2 «Разрешение выдачи»);
3. файл ``~/.brain_matrica/secrets.env`` (машина владельца).

**Правила:**

* **fail-soft.** Корзина недоступна — событие остаётся в журнале, работа
  **не останавливается**. Исключение наружу не выходит никогда.
* **Окно повторов.** Одно и то же сообщение уходит в корзину не чаще раза в
  четыре часа (правило владельца 28.11.2026).
* **Значения секретов наружу не печатаются** — в журнале только источник.
* **Соединение — напрямую**, без прокси из переменных окружения.
"""
from __future__ import annotations

import json
import logging
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Tuple

logger = logging.getLogger(__name__)

#: Раздел КАРМАНА, в который кладутся записи.
PROJECT = "SARAFAN"
#: Секрет канала промтов (общий секрет сервиса).
CHANNEL_SECRET = "PROMPTS_INGEST_SECRET"
#: Окно повторов: одно и то же сообщение не сыпется в корзину чаще.
DEDUP_WINDOW_S = 4 * 60 * 60
#: Куда пишем состояние повторов (рядом с состоянием движка).
STATE_DIR = Path(
    os.environ.get("MINIMAX_BASKET_STATE_DIR")
    or (Path(os.environ.get("MINIMAX_ACCOUNTS_DIR") or (Path.home() / ".minimax" / "sarafan")))
)
STATE_FILE = STATE_DIR / "karman-basket-dedup.json"
#: Файл с секретами на машине владельца (запасной источник).
SECRETS_ENV = Path(
    os.environ.get("MINIMAX_SECRETS_ENV") or (Path.home() / ".brain_matrica" / "secrets.env")
)
TIMEOUT_S = 15

_CTX = ssl.create_default_context()
_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=_CTX)
)

_SECRET_CACHE: Dict[str, Any] = {"value": "", "at": 0.0, "source": ""}


def _secrets_env() -> Dict[str, str]:
    out: Dict[str, str] = {}
    try:
        for line in SECRETS_ENV.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            out[key.strip()] = value.strip().strip('"').strip("'")
    except (OSError, ValueError):
        pass
    return out


def base_url() -> str:
    """Адрес КАРМАНА (без слеша в конце)."""
    vault = (os.getenv("SECRETS_VAULT_URL") or "").strip().rstrip("/")
    if vault:
        if vault.endswith("/api/secrets"):
            return vault[: -len("/api/secrets")]
        return vault
    return ""


def _vault_secret(name: str) -> str:
    """Секрет из комнаты КАРМАНА (её читает токен комнаты ``SECRETS_TOKEN``).

    ``SECRETS_VAULT_URL`` в окружении стенда указывает **уже на** ``/api/secrets``
    (``https://…/api/secrets``), а в некоторых контурах — на корень. Поэтому
    адрес ручки собираем так, чтобы не получить ``/api/secrets/api/secrets``.
    """
    vault = (os.getenv("SECRETS_VAULT_URL") or "").strip().rstrip("/")
    token = (os.getenv("SECRETS_TOKEN") or "").strip()
    if not vault or not token:
        return ""
    if vault.endswith("/api/secrets"):
        url = vault + "?key=" + urllib.parse.quote(name)
    else:
        url = vault + "/api/secrets?key=" + urllib.parse.quote(name)
    req = urllib.request.Request(url, method="GET")
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/json")
    try:
        with _OPENER.open(req, timeout=TIMEOUT_S) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001 — vault может быть недоступен
        logger.info("karman-basket: секрет из vault'а не прочитан: %s", exc)
        return ""
    secrets = payload.get("secrets") if isinstance(payload, dict) else None
    if isinstance(secrets, dict):
        value = secrets.get(name)
        if isinstance(value, str):
            return value.strip()
    return ""


def channel_secret() -> Tuple[str, str]:
    """(секрет канала, источник): ``env`` | ``vault`` | ``file`` | ``''``."""
    now = time.time()
    if _SECRET_CACHE["value"] and (now - float(_SECRET_CACHE["at"] or 0)) < 600:
        return str(_SECRET_CACHE["value"]), str(_SECRET_CACHE["source"])
    value = (os.getenv(CHANNEL_SECRET) or "").strip()
    source = "env"
    if not value:
        value = _vault_secret(CHANNEL_SECRET)
        source = "vault"
    if not value:
        value = _secrets_env().get(CHANNEL_SECRET, "").strip()
        source = "file"
    _SECRET_CACHE.update({"value": value, "at": now, "source": source if value else ""})
    return value, (source if value else "")


def _load_state() -> Dict[str, float]:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(state: Dict[str, float]) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.with_suffix(STATE_FILE.suffix + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_FILE)
    except OSError:
        pass


def report(
    title: str, body: str, *, project: str = PROJECT, kind: str = "error", force: bool = False
) -> Dict[str, Any]:
    """Записать ошибку потребителя в корзину промтов своего проекта.

    Возвращает ``{"ok": True, "id": …}`` либо ``{"ok": False, "why": …}``.
    **Никогда не бросает исключение** — ошибка корзины не должна ронять работу.
    """
    section = str(project or PROJECT).strip() or PROJECT
    head = str(title or "Ошибка потребителя MiniMax").strip()
    text = str(body or "").strip()
    fingerprint = "%s|%s|%s" % (section, kind, head[:160])

    try:
        state = _load_state()
        last = float(state.get(fingerprint) or 0)
        if not force and (time.time() - last) < DEDUP_WINDOW_S:
            return {
                "ok": False,
                "why": "такая же запись ушла меньше 4 часов назад",
                "skipped": True,
            }

        secret, source = channel_secret()
        if not secret:
            return {"ok": False, "why": "нет секрета канала промтов (источники исчерпаны)"}
        base = base_url()
        if not base:
            return {"ok": False, "why": "не задан адрес КАРМАНА (SECRETS_VAULT_URL)"}

        payload = {"project": section, "title": head[:200], "body": text[:39000]}
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(base + "/api/prompts", data=data, method="POST")
        req.add_header("Authorization", "Bearer " + secret)
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json")
        try:
            with _OPENER.open(req, timeout=TIMEOUT_S) as resp:
                raw = resp.read().decode("utf-8", "replace")
                status = int(resp.status)
        except urllib.error.HTTPError as exc:
            raw = ""
            try:
                raw = exc.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 — тело может не читаться
                pass
            status = int(exc.code)
        except Exception as exc:  # noqa: BLE001 — сеть/DNS/таймаут
            logger.warning("karman-basket: корзина недоступна: %s", exc)
            return {"ok": False, "why": "сеть: %s" % type(exc).__name__}

        if status not in (200, 201):
            logger.warning("karman-basket: корзина ответила HTTP %s: %s", status, raw[:200])
            return {
                "ok": False,
                "why": "HTTP %s: %s" % (status, raw[:200]),
                "secret_source": source,
            }
        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except ValueError:
            parsed = {}
        state[fingerprint] = time.time()
        cutoff = time.time() - DEDUP_WINDOW_S * 4
        _save_state({k: v for k, v in state.items() if float(v or 0) >= cutoff})
        logger.info("karman-basket: ошибка ушла в корзину (%s), id=%s", section, parsed.get("id"))
        return {"ok": True, "id": parsed.get("id"), "project": section, "secret_source": source}
    except Exception as exc:  # noqa: BLE001 — fail-soft: корзина не роняет работу
        logger.warning("karman-basket: ошибка записи: %s", exc)
        return {"ok": False, "why": "%s: %s" % (type(exc).__name__, exc)}
