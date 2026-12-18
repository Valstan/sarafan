"""Доступ к общему модулю устойчивого клиента к вендору MiniMax.

**Зачем этот файл.** Боевой контур ходит к вендору через CLI MiniMax Code
(``mcode exec`` — Node/undici): у него свой HTTP-клиент, свой кэш DNS и свой
выбор адреса. DNS вендора отдаёт **ротацию edge-IP** (Akamai: ``23.73.2.x``,
``23.46.10.x``, ``62.115.252.x``, ``213.155.157.x``, ``80.239.138.x``), и в
окно деградации туннеля часть из них не отвечает вовсе. Клиент, который
цепляется за один адрес и молча ждёт, съедает весь таймаут — в бою это
132–162 с на попытку и ``attempts: 1`` в журнале.

Устойчивый клиент (перебор edge-IP с правильным SNI, короткий таймаут, паузы
между раундами) лежит **на машине**, а не в репозитории: он общий для
Сарафана, десктопа и скриптов пула. Путь задаётся переменной окружения —
тот же приём, что у модуля пула (``MINIMAX_LITE_POOL_DIR``) и у помощника
переавторизации (``MINIMAX_REAUTH_HELPER``).

**Что делаем, если модуля нет** (CI на Linux, другой стенд): функции
деградируют мягко — ``available()`` возвращает ``False``, а движок работает
как раньше. Молчаливого изменения поведения тут нет: отсутствие модуля
видно в логе.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import sys
from pathlib import Path
from typing import Any, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: Путь к общему модулю устойчивого клиента (переопределяется окружением).
ENV_MODULE_PATH = "MINIMAX_FAILOVER_MODULE"
DEFAULT_MODULE_PATH = r"C:\Users\valstan\bin\minimax_failover.py"

#: Хост платформы MiniMax Code — для проверки канала.
AGENT_HOST = "agent.minimax.io"

_module: Any = None
_module_error: str = ""


def module_path() -> Path:
    """Путь к общему модулю устойчивого клиента."""
    return Path(os.getenv(ENV_MODULE_PATH) or DEFAULT_MODULE_PATH)


def module() -> Any:
    """Общий модуль (импорт один раз, результат кэшируется).

    ``None`` — модуль недоступен. Ошибку импорта **не кэшируем насовсем**:
    файл обновляется, и упавший импорт мог бы остаться до перезапуска
    процесса (то же решение, что в ``minimax_local_pool``).
    """
    global _module, _module_error
    if _module is not None:
        return _module
    path = module_path()
    if not path.is_file():
        _module_error = "модуль устойчивого клиента не найден: %s" % path
        logger.info("minimax_failover: %s", _module_error)
        return None
    try:
        spec = importlib.util.spec_from_file_location("minimax_failover", path)
        if spec is None or spec.loader is None:
            raise ImportError("не удалось разобрать %s" % path)
        module_obj = importlib.util.module_from_spec(spec)
        sys.modules["minimax_failover"] = module_obj
        spec.loader.exec_module(module_obj)
    except Exception as exc:  # noqa: BLE001 — модуль может падать на импорте
        _module_error = "импорт модуля устойчивого клиента не удался: %s: %s" % (
            type(exc).__name__,
            exc,
        )
        logger.warning("minimax_failover: %s", _module_error)
        return None
    _module = module_obj
    _module_error = ""
    return _module


def last_error() -> str:
    """Почему модуль недоступен (пустая строка — всё в порядке)."""
    return _module_error


def available() -> bool:
    """Доступен ли общий модуль устойчивого клиента."""
    return module() is not None


def resolve_ips(host: str = AGENT_HOST, port: int = 443) -> List[str]:
    """Свежий резолв хоста: все A-адреса (для диагностики и логов)."""
    mod = module()
    if mod is None:
        return []
    try:
        return [str(ip) for ip in mod.resolve_ips(host, port)]
    except Exception:  # noqa: BLE001 — резолв не ответил
        return []


def channel_alive(
    url: str = "https://api.minimax.io/",
    timeout: float = 8.0,
    rounds: int = 2,
    budget: float = 20.0,
) -> Tuple[bool, str]:
    """Жив ли канал до вендора.

    Любой HTTP-ответ (даже 404) означает «канал жив»: фронт отвечает, а
    ломается транспорт. Нет ответа вовсе ⇒ канал недоступен.

    Возвращает ``(жив, пояснение)``. Если модуль недоступен — ``(True, ...)``:
    это «не смогли проверить», а не «канал мёртв» (иначе движок стал бы
    ждать помощи там, где помощи не нужно).
    """
    mod = module()
    if mod is None:
        return True, "проверка канала недоступна: %s" % (last_error() or "нет модуля")
    try:
        alive, why = mod.channel_alive(url, timeout=timeout, rounds=rounds, budget=budget)
        return bool(alive), str(why)
    except Exception as exc:  # noqa: BLE001 — проверка не удалась
        return True, "проверка канала не удалась: %s: %s" % (type(exc).__name__, exc)


def probe(
    url: str = "https://api.minimax.io/",
    timeout: float = 8.0,
    rounds: int = 2,
    budget: float = 20.0,
) -> Optional[dict]:
    """Сырой результат пробы канала (для диагностики) или ``None``."""
    mod = module()
    if mod is None:
        return None
    try:
        result = mod.probe(url, timeout=timeout, rounds=rounds, budget=budget)
    except Exception:  # noqa: BLE001 — проба не удалась
        return None
    return {
        "status": int(getattr(result, "status", 0) or 0),
        "network_error": bool(getattr(result, "network_error", False)),
        "ip": str(getattr(result, "ip", "") or ""),
        "elapsed_ms": int(getattr(result, "elapsed_ms", 0) or 0),
        "error": str(getattr(result, "error", "") or ""),
    }
