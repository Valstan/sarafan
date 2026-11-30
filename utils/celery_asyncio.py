"""
Async runner helpers for Celery workers.

Why this exists:
- Many Celery tasks in SETKA are synchronous but call async code
  (SQLAlchemy async, VK async clients, etc.).
- Using `asyncio.run()` inside Celery tasks creates a NEW event loop every call.
- SQLAlchemy asyncpg connections (and the async engine pool) are bound to the
  loop they were created in. Reusing pooled connections across different loops
  leads to errors like: "got Future attached to a different loop" / "Event loop is closed".

Solution:
- Keep ONE event loop per worker process and reuse it for all coroutine executions.
- The loop lives in a **dedicated owner thread** (P253, вариант 1 из разбора
  п.3): owner thread runs the loop, and ``run_coro`` called from ANY thread
  puts the coroutine into the owner's queue and waits for the result.

**Почему владелец, а не мьютекс.** Раньше петлю брали под мьютексом, и второй
поток ждал освобождения (таймаут ``SETKA_RUN_CORO_WAIT_TIMEOUT_SEC``). Живой
замер 27.11 06:47 показал, откуда берётся сам дефект: держателем петли был
**поток ETA-таймера celery** (``Timer-1``), а звал из главного потока — то
есть «петля занята» получалась не из честной конкуренции, а из того, что
кто-то уводил общий цикл себе. С владельцем такой класс исчезает по
определению: цикл крутит **один** поток, а зовут его сколько угодно.

**Инвариант, который это даёт.** Пул asyncpg остаётся привязан к петле
владельца (петля создаётся один раз и не пересоздаётся), а корутины
выполняются **по одному**, как и раньше: владелец берёт из очереди следующую
корутину и крутит её до конца. Порядок и смысл не меняются — меняется только
то, КТО крутит петлю.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import os
import queue
import sys
import threading
import traceback
from dataclasses import dataclass, field
from typing import Any, Coroutine, Optional, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: Имя потока-владельца. Оно попадает в диагностику и в тесты — по нему видно,
#: чей поток держит общий цикл.
OWNER_THREAD_NAME = "setka-loop-owner"

#: Петля, которой владеет поток-владелец. Пул asyncpg привязан к ней, и
#: пересоздавать её нельзя (см. докстринг модуля).
_owner_loop: Optional[asyncio.AbstractEventLoop] = None

#: Поток-владелец петли. Он один на процесс и живёт всё время жизни петли.
_owner_thread: Optional[threading.Thread] = None

#: Замок только на СОЗДАНИЕ владельца: сама петля не блокируется — её крутит
#: владелец, а зовут её сколько угодно потоков.
_owner_lock = threading.Lock()

#: Очередь корутин к владельцу. Порядок — порядок поступления, как и раньше
#: (раньше этим порядком был мьютекс).
_requests: "queue.Queue[Optional[_Request]]" = queue.Queue()


#: Сколько ждать, прежде чем отказать. По умолчанию полчаса: держать петлю
#: дольше — это уже висящая задача, а не «занято на минуту». Перекрывается
#: env'ом ``SETKA_RUN_CORO_WAIT_TIMEOUT_SEC``.
_BUSY_WAIT_TIMEOUT_DEFAULT_SEC = 1800.0


def _busy_wait_timeout() -> float:
    """Таймаут ожидания петли (секунды) — с перекрытием через env."""
    raw = os.environ.get("SETKA_RUN_CORO_WAIT_TIMEOUT_SEC", "")
    if raw.strip():
        try:
            return max(1.0, float(raw))
        except ValueError:
            logger.warning("SETKA_RUN_CORO_WAIT_TIMEOUT_SEC=%r — не число, беру дефолт", raw)
    return _BUSY_WAIT_TIMEOUT_DEFAULT_SEC


#: asyncio выставляет ``loop._thread_id`` на время ``run_forever`` —
#: по нему видно, ЧЕЙ поток занял петлю.
_BUSY_HOLDER_THREAD_ATTR = "_thread_id"


def _thread_name(ident: Optional[int]) -> str:
    """Имя потока по идентификатору (``unknown`` — поток уже умер)."""
    if ident is None:
        return "unknown"
    for thread in threading.enumerate():
        if thread.ident == ident:
            return thread.name
    return "unknown"


def _holder_stack(ident: Optional[int], limit: int = 6) -> str:
    """Короткий стек потока-держателя — где именно он висит.

    ``sys._current_frames()`` — единственный способ посмотреть стек ЧУЖОГО
    потока из Python без отладчика: держатель может быть не нами (другой
    воркер, executor-поток), и без стека запись «кто держит цикл» бесполезна.
    """
    if ident is None:
        return "нет данных"
    frame = sys._current_frames().get(ident)
    if frame is None:
        return "поток не найден"
    stack = traceback.extract_stack(frame)
    tail = stack[-limit:]
    return " | ".join(f"{os.path.basename(f.filename)}:{f.lineno}:{f.name}" for f in tail)


def _loop_holder_info(loop: Optional[asyncio.AbstractEventLoop]) -> str:
    """Кто держит общий цикл — для диагностики отказа.

    Отдаёт идентификатор и имя потока-держателя, поток вызова и стек
    держателя: разница между holder и caller и есть «цикл занят ДРУГИМ
    потоком».
    """
    holder = getattr(loop, _BUSY_HOLDER_THREAD_ATTR, None) if loop is not None else None
    caller = threading.get_ident()
    return (
        f"holder_thread={holder} ({_thread_name(holder)}) "
        f"caller_thread={caller} ({threading.current_thread().name}) "
        f"holder_stack={_holder_stack(holder)}"
    )


@dataclass
class _Request:
    """Запрос владельцу: корутина + то, чему вернётся результат."""

    coro: Coroutine[Any, Any, Any]
    future: "concurrent.futures.Future[Any]" = field(default_factory=concurrent.futures.Future)
    #: Владелец взял запрос в работу (корутина пошла выполняться).
    started: threading.Event = field(default_factory=threading.Event)
    #: Вызывающий не дождался и отказался — корутину выполнять не надо.
    cancelled: bool = False


def _owner_main(loop: asyncio.AbstractEventLoop, ready: threading.Event) -> None:
    """Тело потока-владельца: берёт корутины из очереди по одной."""
    asyncio.set_event_loop(loop)
    ready.set()
    try:
        while True:
            request = _requests.get()
            if request is None:
                break
            if request.cancelled:
                # Вызывающий не дождался и ушёл: корутину выполнять нельзя,
                # иначе она выполнится «вдогонку» уже отменённой задаче.
                request.coro.close()
                continue
            request.started.set()
            try:
                # Один за раз — как раньше: петля крутилась под замком, и
                # корутины выполнялись по очереди.
                result = loop.run_until_complete(request.coro)
            except BaseException as exc:  # noqa: BLE001 — отказ уходит вызывающему
                request.future.set_exception(exc)
            else:
                request.future.set_result(result)
    except BaseException:  # noqa: BLE001 — владелец не должен умирать молча
        logger.exception("run_coro: поток-владелец общего event-loop упал")
    finally:
        # Петлю НЕ закрываем: пул asyncpg к ней привязан, а новая петля
        # означала бы новый пул. Владелец поднимется снова по требованию.
        pass


def _start_owner(loop: asyncio.AbstractEventLoop) -> asyncio.AbstractEventLoop:
    """Поднять поток-владельца на петле ``loop``.

    Вызывается под ``_owner_lock``.
    """
    global _owner_loop, _owner_thread

    ready = threading.Event()
    _owner_loop = loop
    _owner_thread = threading.Thread(
        target=_owner_main,
        args=(loop, ready),
        name=OWNER_THREAD_NAME,
        daemon=True,
    )
    # Петля, которую крутит ИМЕННО этот владелец: по ней мы отличаем
    # «петлю занял чужой поток» от «петлю подменили извне» (второе — тоже
    # неисправимо, но диагностируется иначе).
    _owner_thread.setka_loop = loop  # type: ignore[attr-defined]
    _owner_thread.start()
    if not ready.wait(timeout=_busy_wait_timeout()):
        raise RuntimeError(
            "run_coro(): поток-владелец общего event-loop не поднялся за "
            f"{_busy_wait_timeout()} с"
        )
    return loop


def _ensure_owner() -> asyncio.AbstractEventLoop:
    """Петля и её владелец. Владелец один на процесс."""
    global _owner_loop, _owner_thread

    with _owner_lock:
        owner = _owner_thread
        loop = _owner_loop
        if owner is not None and owner.is_alive() and loop is not None and not loop.is_closed():
            if getattr(owner, "setka_loop", None) is not loop:
                # Петлю подменили извне, а владелец крутит другую. Отказ
                # вместо висящего ожидания: иначе корутина ушла бы в петлю,
                # которую никто не крутит.
                info = _loop_holder_info(loop)
                logger.error("run_coro: общий event-loop подменён извне (%s)", info)
                raise RuntimeError(
                    "run_coro(): общий event-loop подменён извне "
                    f"({info}) — владелец крутит другую петлю"
                )
            holder = getattr(loop, _BUSY_HOLDER_THREAD_ATTR, None)
            if holder is None or holder == owner.ident:
                return loop
            # Петлю крутит кто-то чужой (наш владелец её не держит) — это
            # неисправимая коллизия: отказываем своим сообщением.
            info = _loop_holder_info(loop)
            logger.error("run_coro: общий event-loop занят чужим потоком (%s)", info)
            raise RuntimeError(
                "run_coro(): общий event-loop уже занят другим потоком "
                f"({info}) — вызывающий код должен выполнять корутину в своём потоке"
            )
        # Владельца нет (или он умер) — поднимаем нового. Петлю берём ту же,
        # если она ещё жива: её пул asyncpg терять нельзя.
        if loop is None or loop.is_closed():
            loop = asyncio.new_event_loop()
        else:
            holder = getattr(loop, _BUSY_HOLDER_THREAD_ATTR, None)
            if holder is not None:
                info = _loop_holder_info(loop)
                logger.error("run_coro: общий event-loop занят чужим потоком (%s)", info)
                raise RuntimeError(
                    "run_coro(): общий event-loop уже занят другим потоком "
                    f"({info}) — вызывающий код должен выполнять корутину в своём потоке"
                )
        return _start_owner(loop)


def owner_thread_name() -> str:
    """Имя потока-владельца (для диагностики и тестов)."""
    owner = _owner_thread
    return owner.name if owner is not None else "unknown"


def shared_loop() -> Optional[asyncio.AbstractEventLoop]:
    """Общая петля процесса (``None`` — владелец ещё не поднят)."""
    return _owner_loop


def is_owner_thread() -> bool:
    """Мы сейчас в потоке-владельце петли?"""
    owner = _owner_thread
    return owner is not None and threading.current_thread() is owner


def run_coro(coro: Coroutine[Any, Any, T]) -> T:
    """
    Run a coroutine on the persistent event loop of the process.

    NOTE:
    - This function is intended to be used from synchronous Celery tasks.
    - Celery prefork workers execute tasks sequentially per process, so loop reuse is safe here.

    **Петля — ресурс на процесс, и владеет им ОДИН поток.** Корутина
    кладётся в очередь владельца, а результат возвращается вызывающему.
    Звать можно из любого потока: второй поток не получает отказ и не ждёт
    таймаут — он просто встаёт в очередь и получает свой результат.

    Живой замер 27.11 06:47 (P253): держателем петли был поток ETA-таймера
    celery (``Timer-1``), а звал из главного потока; раньше второй получал
    отказ, и задача падала целиком — для мамы волны это «волна не пошла
    вообще». Отказ остаётся в трёх случаях: вызов изнутри работающего
    event-loop, петлю крутит кто-то чужой, и не дождались очереди за
    таймаут ожидания. Тогда — свой текст + диагностика держателя.
    """
    # If we're already inside an event loop, we cannot "sync-wait" safely.
    #
    # ⚠️ `raise` обязан жить в `else`, а не в теле `try`. Раньше он стоял внутри
    # `try` и попадал в собственный `except RuntimeError` строкой ниже — то есть
    # сторож глушил сам себя и никогда не срабатывал. Отказ всё равно наступал,
    # но ниже и с чужим текстом («This event loop is already running» из
    # `run_until_complete`), поэтому вызывающий код ловил его как «непонятную
    # ошибку БД» и уходил в свой fallback. Именно так discovery годами брал
    # VK-токены из env мимо маршрутизатора (расход уезжал в отчёт `/tokens`
    # строкой `UNKNOWN:<fp>`, найдено 2026-08-31).
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        # No running loop in this thread => OK.
        pass
    else:
        raise RuntimeError("run_coro() cannot be called from within a running event loop")

    loop = _ensure_owner()

    request = _Request(coro=coro)
    _requests.put(request)

    # Ждём, пока владелец возьмёт корутину в работу. Дальше — без таймаута:
    # сама корутина может идти долго (сводка по сети — десятки минут), и
    # обрывать её потолком ожидания значило бы ломать нормальную работу.
    if not request.started.wait(timeout=_busy_wait_timeout()):
        request.cancelled = True
        info = _loop_holder_info(loop)
        logger.error(
            "run_coro: общий event-loop занят дольше %s с (%s)",
            _busy_wait_timeout(),
            info,
        )
        raise RuntimeError(
            "run_coro(): общий event-loop занят другим потоком дольше "
            f"{_busy_wait_timeout()} с ({info}) — вызывающий код должен "
            "выполнять корутину в своём потоке"
        )

    return request.future.result()
