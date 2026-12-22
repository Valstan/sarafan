# -*- coding: utf-8 -*-
"""Маршрут к вендору MiniMax: рабочие edge-узлы вместо мёртвого DNS-пула.

**Зачем.** DNS машины владельца отдаёт вендору **целые мёртвые пулы**: один
пул не отвечал разом (живая находка 15.12.2026, нитка ``P296``), а рабочие
edge-узлы вендора отвечают за доли секунды. Поэтому движок Сарафана ходит к
вендору **по закреплённой рабочей ноде** (с SNI от нужного хоста), а если та не
ответила — перебирает запасные и лишь потом пробует обычный DNS.

⚠️ **Без этого любой аккаунт выглядит нерабочим:** панель вендора не
читается ⇒ движок считает, что очков нет ⇒ уходит за следующим аккаунтом и
выжигает пул впустую. Именно это и было в проде Сарафана (P296: «его вызовы
CLI уходят в network_error»).

**Маршрут — тот же приём, что на десктопе** (``~/bin/minimax_route.py`` +
``minimax_failover.py``): перебор edge-узлов, короткие таймауты, привязка к
физическому Ethernet в обход TUN-туннеля ``happ-xray``.

**Адреса edge-узлов — не в репозитории (канон П2).** Список рабочих нод лежит
в файле вне git (путь — ``MINIMAX_VENDOR_NODES_FILE``, по умолчанию — рядом с
каталогом аккаунтов) и пополняется сам, когда нода ответила. Без такого файла
модуль работает через обычный DNS: это штатная деградация, а не поломка.

**Про дубль с десктопом и с `minimax_failover`.** Этот модуль — тот же приём,
что `~/bin/minimax_route.py` на машине владельца (тот же API:
``good_nodes`` / ``remember_node``), перенесённый в репозиторий: решение
владельца от 15.12 — маршрут к вендору должен работать **внутри** движка
Сарафана, без десктопного скрипта. `modules/minimax_failover.py` — другой
механизм: это мост к внешнему модулю (`MINIMAX_FAILOVER_MODULE`) для CLI-пути,
он резолвит хост, а не держит список рабочих нод. **Долг:** список нод теперь
живёт в двух местах (здесь — файл вне git, на десктопе — свой файл), и это
источник тихого разъезда; свести к одному — отдельная задача, здесь не
решается.

**Что этот модуль НЕ делает:**

* не забирает суточную клетку (``signin/claim``) — забор клетки из клиентского
  кода запрещён (решение владельца 15.12.2026);
* не ходит в прокси из переменных окружения: на машине владельца ``HTTP_PROXY``
  указывает на несуществующий порт, и запрос через него падает «connection
  refused»;
* не меняет ничего в системе (файл ``hosts`` править нельзя — нужны права
  администратора, а это запрещено владельцем).

Контракт возврата — как у ``minimax_liveness``: пять состояний различаются
**вызывающим**, а не здесь:

.. code-block:: text

    request(...) → {"status": int, "text": str, "json": dict|None,
                    "network_error": bool, "error": str,
                    "nodes_tried": int, "route": str}
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

#: Файл с запомненными рабочими нодами (хост → список адресов).
ENV_NODES_FILE = "MINIMAX_VENDOR_NODES_FILE"
#: Потолок одного запроса (с).
ENV_TIMEOUT = "MINIMAX_VENDOR_TIMEOUT"
#: Потолок времени на попытку (с) — короткий: мёртвая нода не должна съедать
#: весь потолок запроса.
ATTEMPT_TIMEOUT_S = 8.0
#: Общий потолок запроса (с).
TIMEOUT_S = 20.0
#: Порт вендора.
PORT = 443

_CTX = ssl.create_default_context()
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def nodes_file() -> Path:
    """Файл запомненных рабочих нод (рядом с пулом аккаунтов)."""
    raw = (os.getenv(ENV_NODES_FILE) or "").strip()
    if raw:
        return Path(raw)
    accounts = (os.getenv("MINIMAX_ACCOUNTS_DIR") or "").strip()
    base = Path(accounts) if accounts else Path.home() / ".minimax" / "sarafan"
    return base / "minimax-good-nodes.json"


def _load_nodes() -> Dict[str, List[str]]:
    try:
        data = json.loads(nodes_file().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    out: Dict[str, List[str]] = {}
    if isinstance(data, dict):
        for host, value in data.items():
            if isinstance(value, list):
                out[str(host)] = [str(ip) for ip in value if str(ip).strip()]
    return out


def _save_nodes(data: Dict[str, List[str]]) -> None:
    path = nodes_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def good_nodes(host: str) -> List[str]:
    """Ноды, которые однажды ответили: сначала они, потом свежий DNS.

    Список нод лежит в файле вне репозитория (канон П2: адреса edge-узлов
    вендора — инфра-деталь, в публичном репозитории ей не место). Если файла
    нет, закреплённого маршрута не будет — модуль отработает через обычный DNS.
    """
    out: List[str] = []
    for ip in _load_nodes().get(host, []):
        if ip and ip not in out:
            out.append(ip)
    return out


def remember_node(host: str, ip: str) -> None:
    """Запомнить ноду, которая ответила."""
    data = _load_nodes()
    known = data.setdefault(host, [])
    if ip and ip not in known:
        known.insert(0, ip)
        data[host] = known[:8]
        _save_nodes(data)


def _request_via_ip(
    ip: str,
    host: str,
    method: str,
    path: str,
    headers: Dict[str, str],
    body: Optional[bytes],
    timeout: float,
) -> Tuple[int, str]:
    """Один запрос к конкретной ноде: TLS с SNI = имя хоста."""
    raw = socket.create_connection((ip, PORT), timeout=timeout)
    sock = _CTX.wrap_socket(raw, server_hostname=host)
    conn = http.client.HTTPSConnection(host, timeout=timeout, context=_CTX)
    conn.sock = sock
    try:
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        return int(resp.status), resp.read().decode("utf-8", "replace")
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001 — закрытие сокета не критично
            pass


def _request_via_dns(
    url: str,
    method: str,
    headers: Dict[str, str],
    body: Optional[bytes],
    timeout: float,
) -> Tuple[int, str]:
    """Обычный запрос: DNS машины, без прокси из окружения."""
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    with _OPENER.open(req, timeout=timeout) as resp:
        return int(resp.status), resp.read().decode("utf-8", "replace")


def request(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]] = None,
    body: Optional[bytes] = None,
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Запрос к вендору с перебором edge-IP.

    Порядок попыток: **запомненные рабочие ноды → закреплённые ноды → DNS**.
    Каждая попытка — с коротким таймаутом, чтобы мёртвая нода не съедала
    весь потолок.

    Возвращает словарь:

    * ``status`` — HTTP-код (0, если ответа не было);
    * ``text`` — тело ответа;
    * ``json`` — разобранное тело (или ``None``);
    * ``network_error`` — ответа не было вовсе (это **сеть**, а не вердикт);
    * ``error`` — описание сбоя;
    * ``nodes_tried`` — сколько нод перебрано;
    * ``route`` — какой путь сработал (для журнала).
    """
    limit = float(timeout or os.getenv(ENV_TIMEOUT) or TIMEOUT_S)
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or ""
    path = parsed.path or "/"
    if parsed.query:
        path = "%s?%s" % (path, parsed.query)
    hdrs = dict(headers or {})
    hdrs.setdefault("Host", host)
    hdrs.setdefault("Accept", "application/json")
    hdrs.setdefault("User-Agent", "sarafan-minimax/1.0")

    started = time.monotonic()
    tried = 0
    last_error = ""
    for ip in good_nodes(host):
        if time.monotonic() - started > limit:
            break
        tried += 1
        try:
            status, text = _request_via_ip(
                ip, host, method, path, hdrs, body, min(ATTEMPT_TIMEOUT_S, limit)
            )
        except Exception as exc:  # noqa: BLE001 — нода не ответила
            last_error = "%s: %s" % (type(exc).__name__, str(exc)[:120])
            continue
        remember_node(host, ip)
        return _result(status, text, tried, "edge:%s" % ip, "")

    # DNS — последним: он может отдать целый мёртвый пул.
    try:
        status, text = _request_via_dns(
            url, method, hdrs, body, max(1.0, limit - (time.monotonic() - started))
        )
    except urllib.error.HTTPError as exc:
        try:
            text = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 — тело может не читаться
            text = ""
        return _result(int(exc.code), text, tried, "dns", "")
    except Exception as exc:  # noqa: BLE001 — сеть/DNS/таймаут
        last_error = "%s: %s" % (type(exc).__name__, str(exc)[:160])
        return _result(0, "", tried, "dns", last_error)
    return _result(status, text, tried, "dns", "")


def _result(status: int, text: str, nodes_tried: int, route: str, error: str) -> Dict[str, Any]:
    payload: Optional[Dict[str, Any]] = None
    if text.strip():
        try:
            parsed = json.loads(text)
            payload = parsed if isinstance(parsed, dict) else None
        except ValueError:
            payload = None
    return {
        "status": int(status or 0),
        "text": text,
        "json": payload,
        "network_error": not status,
        "error": error or ("" if status else "нет ответа"),
        "nodes_tried": int(nodes_tried),
        "route": route,
    }


def balance(access: str, timeout: Optional[float] = None) -> Dict[str, Any]:
    """Панельный остаток очков аккаунта: ``credit/details?page_size=100``.

    ⚠️ **`page_size=100` обязателен:** без него вендор отдаёт только первые 20
    строк леджера, а ``total_count`` показывает настоящее число ⇒ остаток
    выходил бы **заниженным** ⇒ «очки кончились» там, где их ещё есть.

    Возвращает:

    * ``state`` — ``alive`` (200, остаток виден) / ``dead`` (401/403 — пара не
      принимается) / ``empty`` (402/1008 — аккаунт пуст) / ``network`` (ответа
      нет — это **сеть**, а не вердикт) / ``unknown`` (иной код);
    * ``remaining`` — остаток (None, если неизвестен);
    * ``complete`` — пришли ли все строки леджера.
    """
    url = "https://agent.minimax.io/minimax-cloud/api/v1/credit/details?page_size=100"
    res = request(
        "GET",
        url,
        headers={"Authorization": "Bearer " + (access or "")},
        timeout=timeout,
    )
    status = int(res.get("status") or 0)
    if res.get("network_error"):
        return {
            "state": "network",
            "remaining": None,
            "complete": False,
            "why": str(res.get("error") or "нет ответа"),
            "route": res.get("route"),
            "status": status,
        }
    text = str(res.get("text") or "")
    if status == 200:
        payload = res.get("json") or {}
        rows = payload.get("details")
        rows = rows if isinstance(rows, list) else []
        total = 0.0
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                total += float(row.get("remaining_amount") or 0)
            except (TypeError, ValueError):
                continue
        try:
            total_count = int(payload.get("total_count"))
        except (TypeError, ValueError):
            total_count = None
        complete = total_count is None or total_count <= len(rows)
        return {
            "state": "alive" if complete else "unknown",
            "remaining": round(total, 2) if complete else None,
            "complete": complete,
            "why": (
                ("credit/details 200, остаток %s" % round(total, 2))
                if complete
                else ("пришли %s строк из %s — остаток неизвестен" % (len(rows), total_count))
            ),
            "route": res.get("route"),
            "status": status,
        }
    if status in (401, 403):
        return {
            "state": "dead",
            "remaining": None,
            "complete": False,
            "why": "credit/details: HTTP %s — пара не принимается" % status,
            "route": res.get("route"),
            "status": status,
        }
    low = text.lower()
    if status == 402 or "1008" in low or "insufficient" in low:
        return {
            "state": "empty",
            "remaining": None,
            "complete": False,
            "why": "credit/details: HTTP %s — аккаунт пуст" % status,
            "route": res.get("route"),
            "status": status,
        }
    return {
        "state": "unknown",
        "remaining": None,
        "complete": False,
        "why": "credit/details: HTTP %s" % status,
        "route": res.get("route"),
        "status": status,
    }
