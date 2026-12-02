"""Ёмкость бокса под вызовы MiniMax Code: сколько CLI бокс выдерживает одновременно.

**Что это.** Вызов MiniMax — это **процесс** ``minimax-code`` (CLI-агент), а не
HTTP-запрос. На боевом боксе он занимает **~315 МБ RSS** (замер 25.11 05:57–06:04 на
тихом боксе: 318,1 МБ при потолке кучи 160 и 314,9 МБ при 384 — разница 3 МБ, шум;
потолок кучи RSS не ограничивает, см. P239). Бокс при этом — **1 ядро, 1536 МБ,
swap = 0**, а база без CLI (postgres 333, celery 423, uvicorn 109, python 174) —
**≈1000 МБ**. Значит запас под CLI — **≈536 МБ**, а два CLI (2 × 315 = 630 МБ)
**не помещаются**: ядро снимает крупнейший процесс, и это CLI.

**Что из этого выросло (прод, 25.11 04:00–07:40).** Ночной срез discovery поднимал
4 CLI разом (столько одновременных проверок сообществ региона) — 1,26 ГБ поверх базы.
Ядро снимало CLI **125 раз за ночь**, движок после каждого убийства **повторял** вызов
(сброс состояния + ещё один CLI на голодном боксе) — и отказ уходил в **платный
Дипсик**: **122 платных вызова** за ночь, ≈1 в минуту. Утренняя волна 07:00–07:40
показала то же самое уже без ночного среза: ядерные убийства в 07:32:53 и 07:37:55,
таймаут 180 с в 07:36:53 и отказ в 07:38:39 — **все в платный Дипсик**, MiniMax с
**0 % успеха**, очередь ``celery`` выросла 15 → 32 → **72**.

**Что делает этот модуль.** Две проверки, обе **до** запуска процесса:

1. **Слот.** Одновременных вызовов CLI на боксе — не больше
   ``MINIMAX_CLI_MAX_CONCURRENT`` (дефолт **1**: два CLI в запас бокса не влезают,
   а один — влезает). Слот берётся в Redis тем же приёмом, что и замок волны
   (``modules/wave_lock.py``): ``SET … NX PX``, снятие — только своего токена.
   Redis недоступен — **fail-open** (вызов идёт как раньше): конвейер не должен
   вставать из-за хранилища, а жёсткую защиту от OOM даёт проверка памяти ниже.
2. **Память.** Если на боксе нет места под ещё один CLI — вызов не запускается вовсе:
   отказ уходит в платный Дипсик **сразу**, а не через 167 с, которые бокс не
   переживёт. Порог — ``MINIMAX_MIN_AVAILABLE_MB`` (дефолт 384 = замеренный RSS
   живого вызова + запас). Величина — «сколько можно выделить, не уходя в
   подкачку»: ``MemAvailable`` из ``/proc/meminfo`` (Linux) либо
   ``psutil.virtual_memory().available`` (Windows и прочие платформы).

**Почему это не «ещё один ограничитель».** Ограничитель конкуренции у discovery
уже был (``DISCOVERY_RECHECK_MAX_CONCURRENT``), но он покрывает только ночной срез
04:00 — а CLI поднимает **любой** поток: волна, сборник, переписывание. Здесь
ограничение общее для движка, поэтому работает везде.

Env:
  MINIMAX_CLI_CAPACITY_ENABLED=1   # 0 — выключить всё (аварийный откат без деплоя)
  MINIMAX_CLI_MAX_CONCURRENT=1     # сколько вызовов CLI одновременно на боксе
  MINIMAX_CLI_SLOT_TTL_SECONDS=300 # потолок жизни слота (вызов не должен пережить его)
  MINIMAX_CLI_SLOT_WAIT_SECONDS=300 # сколько ждать свободный слот, прежде чем отказать
  MINIMAX_MIN_AVAILABLE_MB=384     # минимум свободной памяти для запуска CLI

**Порог памяти на боевой машине снят через env, а не через код (02.12).**
Прежний порог (384 МБ) достался от бокса с 1,5 ГБ RAM и без свопа: там он и был
страховкой от ядерного OOM-килла. На боевой машине владельца — 15,8 ГБ RAM и
файла подкачки на NVMe, то есть выделение памяти упирается в запас коммита
Windows, а не в свободную RAM (см. ``_mem_commit_headroom_mb``), и запрещать
вызов из-за «мало памяти» там — ровно тот искусственный потолок, который
владелец снял: «не ограничивай функции Сарафана, пусть пашут по полную».
Поэтому в ``config/local-stand.env`` стоит ``MINIMAX_MIN_AVAILABLE_MB=0``, а
**дефолт в коде остался прежним**: порог включается явно на той машине, где
он нужен, и не выключается молча у всех подряд.
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

from utils.redis_guard import forbid_sync_redis

logger = logging.getLogger(__name__)

ENV_ENABLED = "MINIMAX_CLI_CAPACITY_ENABLED"
ENV_MAX_CONCURRENT = "MINIMAX_CLI_MAX_CONCURRENT"
ENV_SLOT_TTL_SECONDS = "MINIMAX_CLI_SLOT_TTL_SECONDS"
ENV_SLOT_WAIT_SECONDS = "MINIMAX_CLI_SLOT_WAIT_SECONDS"
ENV_MIN_AVAILABLE_MB = "MINIMAX_MIN_AVAILABLE_MB"

DEFAULT_MAX_CONCURRENT = 1
DEFAULT_SLOT_TTL_SECONDS = 300
DEFAULT_SLOT_WAIT_SECONDS = 300
#: Потолок свободной памяти под один вызов CLI, МБ.
#:
#: 384 — замер 22.11 на боксе: 1,5 ГБ RAM, swap = 0, ядро снимало CLI при
#: RSS 554 МБ. На боевой машине владельца (15,8 ГБ RAM + файл подкачки на
#: NVMe) порог снимается через env: см. шапку модуля.
DEFAULT_MIN_AVAILABLE_MB = 384
#: Потолок вызова, когда про потолок вызова ничего не известно.
DEFAULT_CALL_TIMEOUT = 120
#: Запас между потолком вызова и потолком жизни слота, сек.
SLOT_TTL_MARGIN_SECONDS = 120
#: Запас одной попытки CLI сверх потолка вызова, сек.
#:
#: Движок запускает CLI с ``timeout=потолок + 60`` — минута на зависание и
#: разбор ответа. Значит одна попытка живёт ``потолок + 60`` секунд, и потолок
#: жизни слота обязан считаться от этого, а не от одного потолка.
CALL_ATTEMPT_OVERHEAD_SECONDS = 60

KEY_PREFIX = "setka:minimax_cli_slot:"

#: Файл с величиной «сколько памяти доступно» — Linux. На Windows его нет,
#: и тогда величину берёт ``psutil`` (см. ``mem_available_mb``).
PROC_MEMINFO = "/proc/meminfo"

#: Отказ: на боксе нет памяти под вызов CLI.
REASON_NO_MEMORY = "insufficient_memory"
#: Отказ: все слоты вызовов CLI заняты (кто-то уже работает).
REASON_BUSY = "cli_slot_busy"

#: Отказы, которые означают «**на боксе нет места**», а не «движок сломан».
#:
#: Первые два — отказы регулятора ёмкости (этот модуль): памяти не хватило либо
#: слот вызовов CLI занят. Третий и четвёртый — следствия той же тесноты, но
#: приходят из движка (``modules/minimax_engine.py``): ядро сняло CLI по памяти
#: либо CLI не успел за потолок.
#:
#: **Зачем список один на всех.** Потоки решают по-разному, платят одинаково:
#: переписывание — косметика (fail-open, пост идёт с исходным текстом), подбор
#: сообществ — фоновая проверка (сообщество остаётся «active», вердикт придёт
#: в следующем срезе), а классификация — продуктовая (её вердикт решает, что
#: вообще попадёт в ленту). Но «бокс не дал место» — это не поломка движка, и
#: платить за него не надо: см. P239 и разбор 25.11.
CAPACITY_REASONS = (
    REASON_NO_MEMORY,
    REASON_BUSY,
    "oom_killed",
    "timeout",
)

# Снимаем только свой слот: чужой token значит, что TTL истёк и слот забрал
# следующий вызов — снять его значило бы разрешить два вызова разом.
_RELEASE_LUA = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""

_client: Any = None


def _redis() -> Any:
    """Клиент Redis на процесс (prefork-ребёнок), ленивый.

    Импорт ``config.runtime`` — **внутри функции**: он требует ``DATABASE_URL`` и
    ``REDIS_URL`` на импорте, а движок MiniMax импортируется скриптами, которые
    работают и без базы (например, прибор замера потолка кучи).
    """
    global _client
    if _client is None:
        import redis

        from config.runtime import REDIS

        _client = redis.Redis(
            host=REDIS["host"],
            port=int(REDIS["port"]),
            db=int(REDIS.get("db", 0)),
            decode_responses=True,
            socket_timeout=3.0,
        )
    return _client


def _enabled() -> bool:
    return (os.getenv(ENV_ENABLED) or "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def max_concurrent() -> int:
    try:
        return max(1, int(float(os.getenv(ENV_MAX_CONCURRENT) or DEFAULT_MAX_CONCURRENT)))
    except ValueError:
        return DEFAULT_MAX_CONCURRENT


def slot_ttl_seconds(
    *,
    attempts: int = 1,
    call_timeout: Optional[int] = None,
) -> int:
    """Потолок жизни слота, сек.

    **Не меньше суммы всех попыток плюс запас.** Иначе слот истекает посреди
    длинного вызова: вызов ещё идёт, а следующий уже стартовал — ёмкость перестаёт быть
    ёмкостью, и на боксе оказывается CLI больше, чем разрешено. Замер 02.12
    (Windows-машина): вызов 20 постов шёл ~163 с при потолке вызова 180 с и
    TTL слота 300 с — запас таял, а при потолке 300 с TTL 300 с уже истекал бы
    в момент отказа по таймауту.

    Настроенное значение (``MINIMAX_CLI_SLOT_TTL_SECONDS``) — **нижняя граница**,
    а не потолок: меньше суммы попыток слот быть не должен никогда.

    ⚠️ **Попытки считаются, а не угадываются (P280).** Движок умеет повторять
    вызов (сброс состояния CLI и ещё одна попытка) — и повтор делается **внутри
    той же аренды слота**. Значит слот должен пережить обе попытки: одна попытка
    живёт ``потолок вызова + 60`` секунд, две — вдвое больше. Потолок, посчитанный
    на одну попытку, протухал бы **посреди повтора**, и в это окно влез бы ещё
    один вызов — то есть ровно та неразобранность, ради которой починка ёмкости
    и делалась (P277). Отсюда ``attempts``: 1 — обычный вызов, 2 — вызов с
    повтором.

    ``call_timeout`` — потолок **этого** вызова, если он отличается от общего
    (``MINIMAX_PUBLISH_TIMEOUT``): потолок жизни слота считается от потолка
    той попытки, которая реально пойдёт.
    """
    configured = max(60, int(float(os.getenv(ENV_SLOT_TTL_SECONDS) or DEFAULT_SLOT_TTL_SECONDS)))
    timeout = call_timeout_seconds() if call_timeout is None else int(call_timeout)
    per_attempt = max(60, int(timeout)) + CALL_ATTEMPT_OVERHEAD_SECONDS
    floor = max(1, int(attempts)) * per_attempt + SLOT_TTL_MARGIN_SECONDS
    return max(configured, floor)


def call_timeout_seconds() -> int:
    """Потолок одного вызова CLI на этой машине, сек.

    Тот же потолок, что уходит в ``--timeout`` CLI (у MiniMax это
    ``MINIMAX_PUBLISH_TIMEOUT`` через ``config.opencode``) ⇒ слот и вызов
    считаются от одной величины, и разъехаться они не могут.
    """
    try:
        from config.opencode import get_publish_timeout_for_engine

        timeout = float(get_publish_timeout_for_engine("minimax"))
    except Exception:  # noqa: BLE001 — конфиг не импортируется: берём env
        try:
            timeout = float(os.getenv("MINIMAX_TIMEOUT") or DEFAULT_CALL_TIMEOUT)
        except ValueError:
            timeout = float(DEFAULT_CALL_TIMEOUT)
    return max(60, int(timeout))


def slot_wait_seconds() -> int:
    try:
        return max(0, int(float(os.getenv(ENV_SLOT_WAIT_SECONDS) or DEFAULT_SLOT_WAIT_SECONDS)))
    except ValueError:
        return DEFAULT_SLOT_WAIT_SECONDS


def min_available_mb() -> int:
    try:
        return max(0, int(float(os.getenv(ENV_MIN_AVAILABLE_MB) or DEFAULT_MIN_AVAILABLE_MB)))
    except ValueError:
        return DEFAULT_MIN_AVAILABLE_MB


def _psutil_module() -> Any:
    """Модуль ``psutil`` — или ``None``, если его нет в окружении.

    Импорт ленивый и внутри функции: ``psutil`` нужен только замеру памяти, а
    модуль движка импортируется и скриптами, работающими без зависимостей
    проекта (например, прибором замера потолка кучи).
    """
    try:
        import psutil
    except ImportError:
        return None
    return psutil


def _mem_available_from_proc(meminfo_path: str = PROC_MEMINFO) -> Optional[int]:
    """``MemAvailable`` из ``/proc/meminfo`` — Linux, МБ.

    Та же величина, которой ядро решает, хватит ли памяти. На боксе замеры
    P239/P240 считаются именно от неё, поэтому значение на Linux не меняется.
    """
    try:
        with open(meminfo_path, "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _mem_available_from_psutil() -> Optional[int]:
    """Доступная физическая память через ``psutil`` — Windows и прочие, МБ.

    ``psutil.virtual_memory().available`` — тот же смысл, что ``MemAvailable`` в
    Linux: «сколько можно выделить, не уходя в подкачку». Это единственный
    источник на локальном стенде (26.11): Windows не имеет ``/proc``, и до
    правки порог памяти там просто не действовал.
    """
    psutil = _psutil_module()
    if psutil is None:
        return None
    try:
        available = psutil.virtual_memory().available
    except Exception:  # psutil на неведомой платформе может поднять что угодно
        return None
    return int(available // (1024 * 1024))


def _mem_commit_headroom_mb() -> Optional[int]:
    """Запас коммита Windows: сколько система ещё может закоммитить, МБ.

    ``GlobalMemoryStatusEx.ullAvailPageFile`` — «лимит коммита минус занятый
    коммит». Это величина, которой на Windows ограничена **выдача памяти**:
    свободная RAM может быть нулевой, а выделение ещё пройдёт за счёт файла
    подкачки. Значит, спрашивать «хватит ли памяти» на Windows надо именно
    эту величину, а не «сколько RAM свободно».

    **Почему это важно для гарда.** На стенде 29.11 20:51 гард отказал
    движку («доступно 76 МБ, порог 384 МБ») при **запасе коммита 13,9 ГБ** из
    лимита 38,9 ГБ — то есть отказ был ложным, а отказ движка уходит в
    **платный** DeepSeek (ADR-0015). Свободная RAM на Windows скачет (76 МБ →
    2,9 ГБ за минуты), и мерить по ней регулятор ёмкости — значит ловить
    выделение, которого не будет.

    Linux такой величины не имеет (там предел — RAM и swap, и на боксе swap
    был 0) — там остаётся ``MemAvailable`` без изменений.
    """
    if os.name != "nt":
        return None
    try:
        import ctypes

        class _MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(status)
        ok = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        if not ok or not status.ullAvailPageFile:
            return None
        return int(status.ullAvailPageFile // (1024 * 1024))
    except Exception:  # noqa: BLE001 — замер не должен ронять регулятор
        return None


def mem_available_mb() -> Optional[int]:
    """Сколько памяти хоста доступно под новые выделения, МБ.

    Порядок источников:

    1. ``/proc/meminfo`` (``MemAvailable``) — Linux: величина, которой оперирует
       ядро. Значение не меняется — на боксе от неё считались замеры.
    2. **Запас коммита** (``GlobalMemoryStatusEx.ullAvailPageFile``) — Windows:
       величина, которой ограничена выдача памяти (лимит коммита минус занятый
       коммит). На стенде это единственно верная мера: свободная RAM скачет
       (76 МБ → 2,9 ГБ за минуты) и не отражает того, сможет ли система выделить
       память вообще (см. `_mem_commit_headroom_mb`).
    3. ``psutil`` (``virtual_memory().available``) — прочие платформы и запасной
       источник на Windows, если запас коммита снять не удалось.
    4. ``None`` — определить не удалось.

    ``None`` означает «проверки памяти нет»: вызов идёт как раньше (fail-open).
    **Молчаливый ``None`` — поломка защиты, а не её отсутствие:** до 26.11
    Windows шёл именно сюда, и порог ``MINIMAX_MIN_AVAILABLE_MB`` на локальном
    стенде не действовал вовсе, хотя слот в Redis работал (см. P250).
    """
    for probe in (
        _mem_available_from_proc,
        _mem_commit_headroom_mb,
        _mem_available_from_psutil,
    ):
        value = probe()
        if value is not None:
            return value
    return None


@dataclass
class Lease:
    """Занятое место под вызов CLI — либо отказ с причиной.

    ``ok=False`` означает «вызов не запускай»: ``reason`` уходит в журнал и в
    платный Дипсик, ``details`` — числа, по которым видно, чего не хватило.
    """

    ok: bool
    reason: str = ""
    detail: str = ""
    details: Dict[str, Any] = field(default_factory=dict)
    slot: Optional[Tuple[int, str]] = None

    def release(self) -> None:
        """Отпустить слот (если он был взят)."""
        if self.slot is not None:
            release_slot(self.slot)
            self.slot = None


def memory_decision() -> Tuple[bool, Dict[str, Any]]:
    """Хватает ли боксу места под ещё один CLI.

    **Выключатель механизма действует и здесь.** ``MINIMAX_CLI_CAPACITY_ENABLED=0``
    значит «выключить **всё**» (аварийный откат без деплоя), а слот и память —
    две половины одного регулятора. Пока выключатель касался только слота,
    получалось две беды:

    * аварийный откат не откатывал вторую половину — запрет повторного вызова
      на голодном хосте продолжал действовать (тот же отказ, ради которого
      откатывали);
    * **тесты зависели от свободной памяти машины, на которой их гоняют.** На
      тесной машине повтор после ядерного убийства не делается — и это правильно,
      но не предмет теста: тест падал бы по причине, не связанной с тем, что
      он проверяет (замер 26.11: полный прогон на Windows упал на
      ``test_cli_killed_by_memory_is_retried_once_after_state_reset``, пока в
      изоляции тот же тест проходил — RAM машины гуляла вокруг порога).
    """
    if not _enabled():
        return True, {"capacity_check": "disabled"}
    avail = mem_available_mb()
    if avail is None:
        return True, {"mem_available_mb": None}
    required = min_available_mb()
    return avail >= required, {
        "mem_available_mb": avail,
        "mem_required_mb": required,
    }


def acquire_slot(
    *,
    ttl_seconds: Optional[int] = None,
    wait_seconds: Optional[int] = None,
) -> Optional[Tuple[int, str]]:
    """Занять слот вызова CLI. ``None`` — слот не достался.

    Возвращает пару ``(номер слота, token)`` — её же надо отдать в
    :func:`release_slot`.
    """
    forbid_sync_redis("minimax_capacity.acquire_slot")
    ttl = max(60, int(ttl_seconds or slot_ttl_seconds()))
    wait = max(0, int(slot_wait_seconds() if wait_seconds is None else wait_seconds))
    slots = max_concurrent()
    deadline = time.monotonic() + wait
    while True:
        for index in range(slots):
            key = KEY_PREFIX + str(index)
            token = uuid.uuid4().hex
            try:
                if _redis().set(key, token, nx=True, px=ttl * 1000):
                    return index, token
            except Exception as exc:  # noqa: BLE001 — Redis недоступен: работаем без слота
                logger.warning(
                    "minimax: Redis недоступен (%s) — вызов CLI идёт без ограничения слотов",
                    exc,
                )
                return -1, ""
        if time.monotonic() >= deadline:
            return None
        time.sleep(2.0)


def release_slot(slot: Optional[Tuple[int, str]]) -> None:
    """Отпустить свой слот. Пустой slot (слота не было) — no-op."""
    forbid_sync_redis("minimax_capacity.release_slot")
    if not slot:
        return
    index, token = slot
    if index < 0 or not token:
        return
    try:
        _redis().eval(_RELEASE_LUA, 1, KEY_PREFIX + str(index), token)
    except Exception as exc:  # noqa: BLE001 — слот истечёт по TTL
        logger.warning("minimax: не удалось отпустить слот CLI: %s", exc)


def lease(
    *,
    ttl_seconds: Optional[int] = None,
    wait_seconds: Optional[int] = None,
) -> Lease:
    """Занять место под вызов CLI: слот, затем проверка памяти.

    Порядок важен: **слот берётся первым**, и только потом меряется память. Так
    замер сделан на боксе без других вызовов CLI (слот свободен ⇒ никто не
    работает), и проверка памяти отвечает на вопрос «поместится ли ещё один
    вызов», а не «свободно ли сейчас, пока двое других уже растут».

    ⚠️ **Только из синхронного контекста.** Живой замер P253 (27.11 06:47)
    снял держателем общего event-loop поток, сидящий в
    ``redis/connection.py``: движок звали из корутины, и слот брался
    синхронным клиентом прямо в потоке петли. Сторож ``forbid_sync_redis``
    отказывает сразу — вызывающий обязан увести движок в поток
    (``await asyncio.to_thread(...)``).
    """
    forbid_sync_redis("minimax_capacity.lease")
    if not _enabled():
        return Lease(ok=True, details={"capacity_check": "disabled"})

    wait = max(0, int(slot_wait_seconds() if wait_seconds is None else wait_seconds))
    slot = acquire_slot(ttl_seconds=ttl_seconds, wait_seconds=wait)
    if slot is None:
        avail = mem_available_mb()
        return Lease(
            ok=False,
            reason=REASON_BUSY,
            detail="все слоты вызовов CLI заняты (ждали %s с)" % wait,
            details={
                "mem_available_mb": avail,
                "slots": max_concurrent(),
                "slot_wait_seconds": wait,
            },
        )

    ok, details = memory_decision()
    if not ok:
        release_slot(slot)
        return Lease(
            ok=False,
            reason=REASON_NO_MEMORY,
            detail="на боксе %s МБ свободно, а вызову CLI нужно %s МБ"
            % (details.get("mem_available_mb"), details.get("mem_required_mb")),
            details=details,
        )

    return Lease(ok=True, details=details, slot=slot)
