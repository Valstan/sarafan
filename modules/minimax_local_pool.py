"""Клиент локального пула аккаунтов MiniMax для Сарафана.

**Что это.** Источник аккаунтов для движка MiniMax: локальный пул на этой
машине (``C:\\Users\\valstan\\minimax-accounts\\pool``) — карточки ``*.json`` плюс
индекс ``pool.json``.

**Почему не КАРМАН.** Решение владельца от 14.12.2026: боевой VPS Кармана
(``92.51.22.114``) лежит, сеть до него даёт таймаут, и **механизма освобождения
занятости в его базе нет** — брать оттуда аккаунты было бы нечем. Поэтому
локальный пул — единственный источник, пока Карман не поднимут.

**Контракт не наш.** Формат карточки, правила пригодности, дневной учёт и
функции занятости реализованы и проверены в нитке лайт-МиниГена
(``minigen_lite_pool.py``). Мы **подключаем готовый модуль**, а не пишем свою
копию формата: карточку читают и пишут два клиента (десктоп и Сарафан), и две
копии одного формата разъедутся молча — а это ровно тот класс отказа, который
в проекте уже стоил пула (см. ADR-0011 про одну копию канона).

Тот же приём, что и у переавторизации (``MINIMAX_REAUTH_HELPER``): путь к
готовому модулю задаётся переменной окружения, а не жёстко вшит.

**Что мы добавляем от себя** — только имя в метке занятости (``busy_by``):
у нас это ``sarafan``, у лайт-клиента — ``minigen-lite``. Поле свободное
(«кто занял»), поэтому карточка остаётся совместимой с обеими сторонами.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: Каталог с готовым модулем пула (переопределяется переменной окружения).
ENV_MODULE_DIR = "MINIMAX_LITE_POOL_DIR"
DEFAULT_MODULE_DIR = r"C:\Users\valstan\AppData\Local\Programs\minigen-lite"
#: Имя готового модуля внутри каталога.
MODULE_NAME = "minigen_lite_pool"
#: Кто занимает аккаунт в карточке — у нас.
BUSY_BY = "sarafan"

_module: Any = None
_module_error: str = ""


def module_dir() -> Path:
    """Каталог с готовым модулем пула."""
    return Path(os.getenv(ENV_MODULE_DIR) or DEFAULT_MODULE_DIR)


def module() -> Any:
    """Готовый модуль пула (импорт один раз, результат кэшируется).

    ``None`` — модуль недоступен: тогда источник аккаунтов не работает, и это
    должно быть **видно**, а не выглядеть как «пул пуст».

    ⚠️ **Ошибку импорта не кэшируем насовсем:** модуль обновляется (он менялся
    14.12), и упавший импорт мог бы остаться навсегда — до перезапуска
    процесса. Повторная попытка будет на следующем вызове.
    """
    global _module, _module_error
    if _module is not None:
        return _module
    directory = module_dir()
    path = directory / ("%s.py" % MODULE_NAME)
    if not path.is_file():
        _module_error = "готовый модуль пула не найден: %s" % path
        logger.warning("minimax_local_pool: %s", _module_error)
        return None
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))
    try:
        _module = importlib.import_module(MODULE_NAME)
    except Exception as exc:  # noqa: BLE001 — модуль может падать на импорте
        _module_error = "импорт модуля пула не удался: %s: %s" % (type(exc).__name__, exc)
        logger.warning("minimax_local_pool: %s", _module_error)
        return None
    _module_error = ""
    return _module


def last_error() -> str:
    """Почему модуль пула недоступен (пустая строка — всё в порядке)."""
    return _module_error


def available() -> bool:
    """Доступен ли локальный пул как источник аккаунтов.

    Два условия: готовый модуль импортируется **и** каталог пула существует.
    """
    mod = module()
    if mod is None:
        return False
    try:
        return bool(mod.pool_exists())
    except Exception:  # noqa: BLE001 — пул недоступен ⇒ источника нет
        return False


def pool_dir() -> Path:
    """Каталог пула (может появиться позже — читаем каждый раз)."""
    mod = module()
    if mod is None:
        return Path(os.getenv("MINIMAX_LOCAL_POOL") or r"C:\Users\valstan\minimax-accounts\pool")
    try:
        return Path(mod.pool_dir())
    except Exception:  # noqa: BLE001
        return Path(os.getenv("MINIMAX_LOCAL_POOL") or r"C:\Users\valstan\minimax-accounts\pool")


def read_cards() -> List[Dict[str, Any]]:
    """Все карточки пула: ``[{"path": Path, "data": {...}}, ...]``."""
    mod = module()
    if mod is None:
        return []
    try:
        return list(mod.read_cards())
    except Exception:  # noqa: BLE001 — читаем лучше, чем падаем
        logger.warning("minimax_local_pool: карточки пула не прочитались", exc_info=True)
        return []


def read_index() -> Dict[str, Any]:
    """Индекс пула (``pool.json``) как есть."""
    mod = module()
    if mod is None:
        return {}
    try:
        data = mod.read_index()
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def read_card(file_name: str) -> Optional[Dict[str, Any]]:
    """Одна карточка по имени файла — **без чтения всего каталога**.

    Нужна в горячем пути: движок знает, какая карточка стоит в рабочей области
    (имя файла записано в ``profile.json``), а читать ради неё все 150+ карточек
    на каждый вызов — лишняя работа (на каждый классифицируемый пост десятки
    чтений файлов).
    """
    name = str(file_name or "").strip()
    if not name:
        return None
    path = pool_dir() / name
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return {"path": path, "data": data}


def card_id(card: Dict[str, Any]) -> str:
    """Идентификатор аккаунта из карточки (у нас — почта)."""
    mod = module()
    if mod is None:
        return str((card.get("data") or {}).get("account_id") or "")
    try:
        return str(mod.card_id(card))
    except Exception:  # noqa: BLE001
        return str((card.get("data") or {}).get("account_id") or "")


def pick(skip_ids: Optional[Iterable[str]] = None) -> Tuple[Optional[Dict[str, Any]], str]:
    """Выбрать аккаунт из пула: первый пригодный.

    Пригодность — **по факту работы** (правило владельца 14.12.2026): очки не
    считаются, ``status=exhausted`` аккаунт всё равно выдаётся; отсеиваются
    только ``status=dead``, занятость, «использован сегодня» и отсутствие
    access-токена. Всё это уже сделано в готовом модуле — мы не дублируем.

    ⚠️ **Фильтр по очкам снят, а порядок выбора по остатку остался** (в готовом
    модуле `pick_account` сортирует по убыванию `credits_remaining`): при равной
    пригодности берётся тот, у кого запас больше. Это не «счёт очков» — это
    порядок карусели, и он полезен: у рабочего аккаунта счётчик может быть
    нулевым, а у действительно исчерпанного — ненулевым.
    """
    mod = module()
    if mod is None:
        return None, "готовый модуль пула недоступен (%s)" % (last_error() or "нет модуля")
    try:
        card, why = mod.pick_account(None, {str(s) for s in (skip_ids or set())})
    except Exception as exc:  # noqa: BLE001
        return None, "подбор в пуле не удался: %s: %s" % (type(exc).__name__, exc)
    return card, str(why)


def mark_busy(card: Dict[str, Any], minutes: int = 60) -> bool:
    """Пометить аккаунт занятым (мы его взяли) — от нашего имени."""
    mod = module()
    if mod is None:
        return False
    try:
        return bool(mod.mark_busy(card, minutes=minutes, by=BUSY_BY))
    except Exception:  # noqa: BLE001
        logger.warning("minimax_local_pool: занятость не поставилась", exc_info=True)
        return False


def release_busy(
    card: Dict[str, Any],
    reason: str = "",
    remaining: Optional[float] = None,
    status: str = "",
) -> bool:
    """Снять занятость (аккаунт исчерпан / нерабочий / сессия оборвалась)."""
    mod = module()
    if mod is None:
        return False
    try:
        return bool(mod.release_busy(card, reason=reason, remaining=remaining, status=status))
    except Exception:  # noqa: BLE001
        logger.warning("minimax_local_pool: занятость не снялась", exc_info=True)
        return False


def mark_used(card: Dict[str, Any], reason: str = "") -> bool:
    """Отметить аккаунт использованным сегодня (``used_on`` + дневной файл)."""
    mod = module()
    if mod is None:
        return False
    try:
        return bool(mod.mark_used(card, reason=reason))
    except Exception:  # noqa: BLE001
        logger.warning(
            "minimax_local_pool: отметка «использован сегодня» не записалась", exc_info=True
        )
        return False


def used_today(card: Dict[str, Any]) -> bool:
    """Использован ли аккаунт сегодня."""
    mod = module()
    if mod is None:
        return False
    try:
        return bool(mod.used_today(card))
    except Exception:  # noqa: BLE001
        return False


def used_count_today() -> int:
    """Сколько аккаунтов сегодня уже выдано (дневной учёт пула)."""
    mod = module()
    if mod is None:
        return 0
    try:
        return int(mod.used_count_today())
    except Exception:  # noqa: BLE001
        return 0


def token_alive(access_token: str) -> Tuple[bool, str]:
    """Живость токена по ``GET credit/details`` — единственный честный признак.

    Панель вендора ``signin/status`` сейчас отдаёт HTTP 500 всем, поэтому
    «панель не отвечает» ≠ «токен мёртв».
    """
    mod = module()
    if mod is None:
        return False, "готовый модуль пула недоступен"
    try:
        ok, why = mod.token_alive(access_token)
    except Exception as exc:  # noqa: BLE001
        return False, "проба живости не удалась: %s: %s" % (type(exc).__name__, exc)
    return bool(ok), str(why)


def reauth(card: Dict[str, Any]) -> Tuple[bool, str]:
    """Переавторизовать аккаунт, у которого refresh одноразовый (``invalid_grant``).

    Помощник — из нитки «Восстановление токенов старых аккаунтов»
    (``restore_run.process``): он входит по паролю аккаунта и **сам обновляет
    карточку** пула. Своего дубля не пишем.
    """
    mod = module()
    if mod is None:
        return False, "готовый модуль пула недоступен"
    try:
        ok, why = mod.reauth(card)
    except Exception as exc:  # noqa: BLE001
        return False, "переавторизация не удалась: %s: %s" % (type(exc).__name__, exc)
    return bool(ok), str(why)


def summary_text() -> str:
    """Сводка по пулу для журнала: «всего N, живых M, пригодных K, занято B»."""
    mod = module()
    if mod is None:
        return "локальный пул недоступен (%s)" % (last_error() or "нет модуля")
    try:
        return str(mod.summary_text())
    except Exception:  # noqa: BLE001
        return "локальный пул недоступен"


__all__ = [
    "BUSY_BY",
    "available",
    "card_id",
    "last_error",
    "mark_busy",
    "mark_used",
    "module",
    "pick",
    "pool_dir",
    "read_cards",
    "read_index",
    "reauth",
    "release_busy",
    "summary_text",
    "token_alive",
    "used_count_today",
    "used_today",
]
