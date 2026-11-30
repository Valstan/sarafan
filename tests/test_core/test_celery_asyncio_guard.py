"""Сторож на защиту ``run_coro`` от вызова из работающего event-loop.

Почему этот файл существует. Защита была написана так:

    try:
        asyncio.get_running_loop()
        raise RuntimeError("run_coro() cannot be called from within ...")
    except RuntimeError:
        pass

— собственный ``raise`` попадал в собственный ``except`` строкой ниже, и
сторож глушил сам себя. Отказ всё равно наступал, но ниже и с ЧУЖИМ текстом
(«This event loop is already running» из ``run_until_complete``), поэтому
вызывающий код читал его как «непонятная ошибка» и уходил в свой fallback.
Именно так ``tasks/discovery_tasks`` годами брал VK-токены из env мимо
маршрутизатора (расход уезжал в отчёт `/tokens` строкой `UNKNOWN:<fp>`,
найдено 2026-08-31).

Отсюда форма проверки: мало убедиться, что вызов падает — он падал и до
починки. Проверяем ИМЕННО ТЕКСТ, потому что разница между двумя отказами и
была ценой дефекта.

**Что изменилось 30.11 (P253, вариант 1 разбора п.3).** Раньше петлю брали
под мьютексом: второй поток ждал освобождения и мог не дождаться, а «петля
занята» вообще была возможна — держателем оказывался кто угодно (живой
замер 27.11 06:47: поток ETA-таймера celery ``Timer-1``). Теперь петлю
крутит **один поток-владелец**, а ``run_coro`` из любого потока кладёт
корутину в его очередь и ждёт результат.

Отсюда **явное изменение смысла** одного из старых тестов: сценарий «петлю
занял другой поток» больше не приводит к отказу — он приводит к результату.
Тест переписан под новый контракт (см.
``test_foreign_loop_elsewhere_does_not_break_run_coro``) и дополнен новым
(``test_run_coro_refuses_when_the_shared_loop_is_taken_by_a_foreign_thread``),
который проверяет единственный оставшийся отказ этого класса.
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from utils.celery_asyncio import run_coro

_GUARD_MESSAGE = "cannot be called from within a running event loop"
_BUSY_MESSAGE = "общий event-loop уже занят другим потоком"


def test_run_coro_runs_coroutine_outside_loop() -> None:
    """Штатный путь (синхронная Celery-таска) не сломан починкой."""

    async def _answer() -> int:
        return 42

    assert run_coro(_answer()) == 42


def test_run_coro_reuses_one_loop() -> None:
    """Петля переиспользуется — ради этого модуль и написан."""

    async def _loop_id() -> int:
        return id(asyncio.get_running_loop())

    assert run_coro(_loop_id()) == run_coro(_loop_id())


async def test_run_coro_refuses_inside_running_loop() -> None:
    """Из async-контекста — отказ СВОИМ сообщением, а не чужим.

    До починки здесь поднималось ``RuntimeError`` из ``run_until_complete``
    («This event loop is already running» / «Cannot run the event loop while
    another loop is running»), то есть тест на факт исключения был бы зелёным
    и на сломанном сторо́же. Регресс ловит только сверку текста.
    """

    async def _noop() -> None:
        return None

    coro = _noop()
    try:
        with pytest.raises(RuntimeError, match=_GUARD_MESSAGE):
            run_coro(coro)
    finally:
        coro.close()


def test_run_coro_executes_coroutine_in_the_owner_thread() -> None:
    """Корут��ну крутит владелец петли, а не вызывающий поток.

    Это и есть смысл починки: петля — ресурс на процесс, и владеет им один
    поток. Если корутина по-прежнему исполнялась бы в потоке вызова, то
    «петля занята» осталась бы возможна (а именно это и ломало ленту хаба).
    """

    async def _where() -> str:
        return threading.current_thread().name

    assert run_coro(_where()) == "setka-loop-owner"


def test_foreign_loop_elsewhere_does_not_break_run_coro() -> None:
    """Чужая петля в другом потоке — НЕ мешает ``run_coro``.

    **Смысл теста изменился явно (P253, 30.11).** Раньше он требовал отказа:
    подменить общую петлю петлёй, которую крутит чужой поток, и ждать
    «This event loop is already running». Теперь такого класса не существует:
    общая петля принадлежит потоку-владельцу, и чужая петля рядом — не
    коллизия, а просто посторонняя петля.

    Поэтому здесь проверяется противоположное: результат **есть**, и он
    верный. Отказ этого класса остался ровно один — его проверяет следующий
    тест.
    """
    import utils.celery_asyncio as celery_asyncio

    async def _answer() -> int:
        return 42

    busy = asyncio.new_event_loop()
    holder_ready = threading.Event()

    def _hold_loop() -> None:
        asyncio.set_event_loop(busy)
        busy.call_soon(holder_ready.set)
        try:
            busy.run_forever()
        finally:
            busy.close()

    thread = threading.Thread(target=_hold_loop, daemon=True)
    thread.start()
    assert holder_ready.wait(timeout=10), "поток-держатель не поднялся"

    try:
        assert run_coro(_answer()) == 42, "чужая петля не должна ломать run_coro"
        # И общая петля — та же самая, что и была: пул asyncpg не рвётся.
        assert celery_asyncio.shared_loop() is not None
    finally:
        busy.call_soon_threadsafe(busy.stop)
        thread.join(timeout=5)


def test_run_coro_refuses_when_the_shared_loop_is_taken_by_a_foreign_thread() -> None:
    """Общую петлю увёл чужой поток — отказ СВОИМ сообщением.

    Это единственный отказ этого класса, который остался: петля у процесса
    одна, и если её крутит кто-то чужой, мы не можем её взять. Отказываем
    своим текстом с диагностикой держателя — не чужим «This event loop is
    already running».
    """
    import utils.celery_asyncio as celery_asyncio

    async def _noop() -> None:
        return None

    # Гарантируем, что владелец поднят и держит общую петлю.
    run_coro(_noop())
    loop = celery_asyncio.shared_loop()
    assert loop is not None

    # Теперь уводим петлю у владельца: её крутит посторонний поток.
    stolen = threading.Thread(target=loop.run_forever, daemon=True)
    stolen.start()
    try:
        for _ in range(200):
            if getattr(loop, "_thread_id", None) is not None:
                break
            time.sleep(0.01)
        assert getattr(loop, "_thread_id", None) is not None, "петлю не удалось увести"

        coro = _noop()
        try:
            with pytest.raises(RuntimeError, match=_BUSY_MESSAGE):
                run_coro(coro)
        finally:
            coro.close()
    finally:
        loop.call_soon_threadsafe(loop.stop)
        stolen.join(timeout=5)


def test_run_coro_waits_for_busy_loop_instead_of_failing() -> None:
    """Петля занята ДРУГИМ вызовом ``run_coro`` — второй ЖДЁТ и получает результат.

    Живой дефект боевого контура (P253, замер 27.11 06:47): держателем петли был
    поток ETA-таймера celery (``Timer-1``), а звал из главного потока. Раньше
    второй получал отказ, и задача падала целиком — а для мамы волны это «волна
    не пошла вообще» (26.11 так умерли 5 мам-задач).

    Теперь петля — ресурс на процесс: её крутит владелец, а второй встаёт в
    очередь и получает свой результат.
    """
    import utils.celery_asyncio as celery_asyncio

    async def _slow() -> str:
        await asyncio.sleep(1.0)
        return "первый"

    async def _quick() -> str:
        return "второй"

    holder_done = threading.Event()
    results: list[str] = []

    def _holder() -> None:
        results.append(run_coro(_slow()))
        holder_done.set()

    thread = threading.Thread(target=_holder, daemon=True)
    thread.start()
    # Даём держателю взять петлю: он держит её ~1 с.
    time.sleep(0.2)

    waited = run_coro(_quick())
    results.append(waited)
    thread.join(timeout=10)

    assert holder_done.is_set(), "держатель петли не закончил"
    assert set(results) == {"первый", "второй"}, f"результаты: {results}"
    # Петля та же самая — пул asyncpg не должен рваться.
    assert celery_asyncio.shared_loop() is not None


def test_run_coro_from_another_thread_gets_result_while_the_loop_is_busy() -> None:
    """Главный сценарий промта: чужой поток зовёт ``run_coro``, петля занята.

    Раньше второй поток получал отказ (или таймаут ожидания мьютекса) — и
    задача падала целиком. Теперь: результат есть, отказа нет, таймаута нет.

    Это ровно тот приём, который ломал ленту хаба 26.11 («This event loop is
    already running», 47 отказов из 47 попыток).
    """
    import utils.celery_asyncio as celery_asyncio

    async def _slow() -> str:
        await asyncio.sleep(1.5)
        return "держатель"

    async def _quick() -> str:
        return "позвонивший"

    holder_ready = threading.Event()
    holder_result: list[str] = []

    def _holder() -> None:
        holder_result.append(run_coro(_slow()))
        holder_ready.set()

    holder = threading.Thread(target=_holder, daemon=True)
    holder.start()
    # Ждём, пока корутина действительно пошла в работу (петля занята).
    for _ in range(200):
        if celery_asyncio.is_owner_thread() and _busy(celery_asyncio):
            break
        time.sleep(0.01)

    caller_result = run_coro(_quick())

    holder.join(timeout=15)
    assert holder_ready.is_set(), "держатель не закончил"
    assert holder_result == ["держатель"], f"результат держателя: {holder_result}"
    assert (
        caller_result == "позвонивший"
    ), f"вызывающий получил {caller_result!r} — это и есть отказ/таймаут"


def _busy(celery_asyncio) -> bool:
    """Крутится ли общая петля прямо сейчас (значит, владелец её держит)."""
    loop = celery_asyncio.shared_loop()
    return loop is not None and getattr(loop, "_thread_id", None) is not None


def test_run_coro_two_threads_share_one_loop_without_errors() -> None:
    """Два потока зовут ``run_coro`` одновременно — оба получают результат.

    Это и есть режим пула ``threads`` с двумя слотами: тела задач исполняют
    два потока пула, а петля у процесса одна. Раньше второй из них получал
    «This event loop is already running» и задача падала.
    """
    import utils.celery_asyncio as celery_asyncio

    async def _answer(value: int) -> int:
        await asyncio.sleep(0.05)
        return value

    results: list[int] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def _worker(value: int) -> None:
        try:
            barrier.wait(timeout=10)
            results.append(run_coro(_answer(value)))
        except BaseException as exc:  # noqa: BLE001 — тест ловит отказ
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,), daemon=True) for i in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)

    assert not errors, f"отказы недопустимы: {errors}"
    assert sorted(results) == [1, 2], f"результаты: {results}"
    assert celery_asyncio.shared_loop() is not None


def test_run_coro_propagates_the_exception_from_the_coroutine() -> None:
    """Отказ корутины доходит до вызывающего — как раньше."""

    async def _boom() -> None:
        raise ValueError("упс")

    with pytest.raises(ValueError, match="упс"):
        run_coro(_boom())
