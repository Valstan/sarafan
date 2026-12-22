#!/usr/bin/env python3
"""Срез боевой ночи локального стенда — один отчёт по критериям приёмки P253.

**Зачем скрипт.** Критерии приёмки ночи раскиданы по четырём источникам: логи
двух воркеров (stderr celery), Redis (хвост ``unacked`` и очереди), журналы
расхода (``neural_usage.jsonl`` — платные вызовы, ``minimax_usage.jsonl`` — вызовы
движка). Собрать их в один вердикт нужно **до** того, как доказательства пропадут:
логи юнитов обнуляются на каждом рестарте (P257), а результат задачи в celery живёт
час (``result_expires = 3600``). Поэтому скрипт ещё и **снимает снимок логов** —
чтобы ночной срез пережил рестарт.

**Что скрипт чинит в критерии.** Формулировка «0 “Discarding revoked task”»
(будильник, 28.11) не различает два разных класса отбрасывания, и на стенде
второй класс — рутина:

* **отбрасывание волны или сводки** — потеря публикации, это и есть признак
  возврата P253 (задача истекла по сроку, пока лежала в хвосте);
* **отбрасывание копии периодической задачи** (``dispatch_ad_reposts``,
  ``dispatch_broadcasts``) — штатное вытеснение более свежей копией: брокер
  отзывает старую, новая отрабатывает. Публикации это не касается.

Поэтому «0 отбрасываний» берётся **по классам**: гейт — только волны и сводка,
остальное показывается отдельной строкой, чтобы ночной отчёт не пугал отбросом,
который ничего не сломал.

**Скрипт только читает.** Ничего не публикует, не перезапускает и не меняет;
единственная запись — снимок логов и JSON-отчёт на диск.

Запуск (из корня репозитория, на боевой машине):

    .\\venv\\Scripts\\python.exe scripts\\stand_night_cut.py

Окно по умолчанию — от слота сводки (21:40 МСК) последнего сегодняшнего дня до
сейчас: ночью это окно ночи, днём — окно вчерашней ночи. Точный интервал задаётся
``--since``/``--until`` (время московское).

Код возврата: **0** — все гейты зелёные, **1** — есть настоящие провалы,
**2** — данных не хватило, чтобы судить (логов нет, окно пустое, часть гейтов
нечем судить).

**Три состояния гейта (правка 01.12).** Раньше у гейта было два состояния —
«прошёл» и «провалился», и из-за этого инструмент **краснел на здоровой ноче**:
журнал юнитов обнуляется на рестарте (P257), и «в логе 0 отбрасываний» или
«в логе 0 выполненных волн» выглядело как провал. Теперь у гейта **три**
состояния: пройден, провален и **«нечем судить»** — данных нет. «Нечем судить»
не провал и не «зелёный»: это отдельная строка в отчёте и в вердикте, с
указанием, **какого** источника данных нет. Гейт при этом **не снимается** —
меняется его вердикт, а не его наличие. Строка «покрытие» говорит, какие
источники читались, какие пусты и сколько гейтов судимо; неполный вердикт
никогда не бывает зелёным.

Канон: P253 (общий event-loop), P254 (читать живые логи), P257 (логи обнуляются
на рестарте), ADR-0022 (публикационные слоты в очереди ``wave``).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]

MSK = timezone(timedelta(hours=3))

#: Живые логи воркеров: celery пишет в stderr, stdout-файлы — пустышка (P254).
WORKER_LOGS = ("setka-worker.err.log", "setka-wave-worker.err.log")

#: Слот вечерней сводки — 21:40 по Москве.
DIGEST_SLOT = (21, 40)

#: Вечерние слоты волн — по beat-расписанию (`tasks/celery_app.py`): копир-волна
#: 22:00 (пятиминутная, `parse_and_publish_theme`), admin 22:20 и sport 22:50
#: (`run_all_regions_theme`). Отдельной волны «22:00» в расписании нет: соседский
#: обмен снят 08.11, а комментарий про «22:00 — Ленты соседей» устарел.
EVENING_WAVE_SLOTS = (
    ("копир 22:00", (22, 0), "parse_and_publish_theme"),
    ("admin 22:20", (22, 20), "run_all_regions_theme"),
    ("sport 22:50", (22, 50), "run_all_regions_theme"),
)

#: В каком окне после слота слот считается выполненным.
SLOT_WINDOW = timedelta(minutes=10)


#: Разведение регионов по слотам (``CLASSIFIER_WAVE_REGION_SPREAD_SECONDS``) —
#: столько занимает последняя волна ночи.
#:
#: Раньше здесь стояла жёсткая копия дефолта (3000). Это молчаливый расхождение:
#: при смене env окно готовности суда уезжало, а срез показывал «вердикт» не по
#: той ночи. Найдено ролью «эффективность и дублям» на обкатке 29.11.
def _region_spread_seconds() -> int:
    try:
        from config.runtime import get_wave_region_spread_seconds

        return int(float(get_wave_region_spread_seconds()))
    except Exception:  # noqa: BLE001 — без конфигурации считаем дефолтом
        return 3000


REGION_SPREAD_SECONDS = _region_spread_seconds()

#: Запас после последнего слота, чтобы строка «succeeded» уже попала в лог.
VERDICT_MARGIN = timedelta(minutes=10)

#: Ночь закрывается в 05:00 — первый утренний слот (novost 06:40) в ночь не входит.
NIGHT_END_SLOT = (5, 0)

#: За сколько до слота сводки ещё можно снять базу хвоста перед ночью.
PREPARE_LEAD = timedelta(hours=2)

#: Задачи волн и сводки: их отбрасывание означает потерю публикации.
WAVE_TASKS = frozenset({"run_all_regions_theme", "parse_and_publish_theme"})
DIGEST_TASKS = frozenset(
    {
        "publish_daily_digest",
        "publish_daily_digest_fanout",
        "publish_daily_digest_region",
    }
)

#: Признаки коллизии общего event-loop (диагностика P253).
P253_SIGNATURES = (
    "общий event-loop занят другим потоком",
    "This event loop is already running",
)

#: Очереди стенда.
QUEUES = ("celery", "wave", "digest", "probe")

#: База хвоста считается свежей, если записана не раньше, чем за это время до
#: начала окна. База снимается ДО волн (окно начинается со слота 21:40), поэтому
#: «раньше окна» — норма, а не протухание; протухает база **прошлой** ночи.
BASELINE_MAX_AGE = timedelta(hours=6)

_TS_RE = re.compile(r"^\[(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})")
_REVOKED_RE = re.compile(r"Discarding revoked task:\s*(?P<task>tasks\.[A-Za-z0-9_.]+)")
_SUCCEEDED_RE = re.compile(
    r"Task (?P<task>tasks\.[A-Za-z0-9_.]+)\[(?P<task_id>[^\]]+)\]"
    r" succeeded(?: in (?P<dur>[0-9.]+)s)?"
)
_RECEIVED_RE = re.compile(
    r"Task (?P<task>tasks\.[A-Za-z0-9_.]+)\[(?P<task_id>[^\]]+)\]" r" received"
)
_PUBLISHED_RE = re.compile(r"daily digest: регион=\S+ опубликовано=True")
_FANOUT_RE = re.compile(r"daily digest: веер — регионов=(\d+)")

#: Число мест публикации на стенде: ``--concurrency=2`` у волнового юнита.
DEFAULT_SLOTS = 2

#: Правило, по которому снята база хвоста. Смена правила означает, что старая
#: база несопоставима и её надо переснять (см. `load_baseline`).
#: v2 — хвост ночи считается по **аргументам** задач (сводка и вечерние волны),
#: а не по именам: в хвосте весь день лежат дневные волны и лента хаба.
BASELINE_DEFINITION = "night-own-v2"

#: Темы вечерних волн — те, чьи региональные задачи принадлежат **этой ночи**.
#: Дневные волны (`novost`, `kultura`, `reklama`, `union`, `detsad`) и лента
#: хаба (`copy`/`setka`) к ночи не относятся: их задачи лежат в хвосте весь день.
NIGHT_WAVE_THEMES = ("admin", "sport")

#: Три состояния гейта. Раньше их было два («прошёл»/«провалился»), и из-за
#: этого инструмент **краснел на здоровой ноче**: журнал юнитов обнуляется на
#: рестарте (P257), и отсутствие данных выглядело как провал. Отсутствие
#: данных — это третье состояние, а не провал (P260, правка 01.12).
GATE_PASS = "pass"
GATE_FAIL = "fail"
GATE_UNKNOWN = "unknown"

#: Вердикт не может быть зелёным, если судимо меньше половины гейтов:
#: сомнение трактуется как «не судим», а не как «пройден».
MIN_JUDGED_PCT = 50.0

#: Источники данных ночного среза — по ним строится строка покрытия.
SOURCE_TITLES = {
    "worker_logs": "логи воркеров",
    "wave_log": "лог волнового юнита",
    "publications_db": "журнал публикаций (published_posts)",
    "baseline": "база хвоста (night_cut_baseline.json)",
    "redis": "хвост и очереди (Redis)",
    "neural_journal": "журнал расхода (neural_usage.jsonl)",
}

#: Порядок источников в строке покрытия — от «живых данных» к служебным.
SOURCE_ORDER = (
    "worker_logs",
    "wave_log",
    "publications_db",
    "baseline",
    "redis",
    "neural_journal",
)


def parse_ts(line: str) -> Optional[datetime]:
    """Момент времени строки лога celery (``[2026-11-27 08:08:14,146:``) → МСК."""
    match = _TS_RE.match(line)
    if not match:
        return None
    try:
        naive = datetime.strptime(match.group("ts"), "%Y-%m-%d %H:%M:%S,%f")
    except ValueError:
        return None
    return naive.replace(tzinfo=MSK)


def classify_task(task: str) -> str:
    """Класс задачи: ``wave`` / ``digest`` / ``other``."""
    leaf = task.rsplit(".", 1)[-1]
    if leaf in WAVE_TASKS:
        return "wave"
    if leaf in DIGEST_TASKS:
        return "digest"
    return "other"


def in_window(ts: Optional[datetime], since: Optional[datetime], until: Optional[datetime]) -> bool:
    """Строка попадает в окно? Строка без времени считается попавшей (осторожно)."""
    if ts is None:
        return True
    if since is not None and ts < since:
        return False
    if until is not None and ts > until:
        return False
    return True


def scan_lines(
    lines: Iterable[str],
    *,
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Разбор логов воркеров: диагностика P253, отбрасывания, успехи задач, сводка."""
    out: Dict[str, Any] = {
        "lines_total": 0,
        "lines_in_window": 0,
        "lines_without_ts": 0,
        "first_ts": None,
        "last_ts": None,
        "p253_diagnostics": 0,
        "p253_samples": [],
        "revoked_by_class": {"wave": 0, "digest": 0, "other": 0},
        "revoked_other_tasks": Counter(),
        "revoked_samples": [],
        "succeeded_by_task": Counter(),
        "succeeded_moments": [],
        "succeeded_events": [],
        "received_moments": [],
        "waves_succeeded": 0,
        "digest_published": 0,
        "digest_regions_seen": 0,
        "digest_fanout_regions": None,
        # Занятое слот-время по классам задач: сколько секунд слот публикации
        # стоял под сводкой, под волнами и под прочим (бюджет ночи).
        "duration_by_class": {
            "wave": {"n": 0, "sec": 0.0, "max": 0.0},
            "digest": {"n": 0, "sec": 0.0, "max": 0.0},
            "other": {"n": 0, "sec": 0.0, "max": 0.0},
        },
        "last_success_ts": None,
        # Последняя успешная **публикационная** задача (волна или сводка):
        # после неё слоты публикации уже не нужны — это и есть простой хвоста.
        "last_publication_ts": None,
    }
    for raw in lines:
        out["lines_total"] += 1
        ts = parse_ts(raw)
        if ts is None:
            out["lines_without_ts"] += 1
        else:
            if out["first_ts"] is None or ts < out["first_ts"]:
                out["first_ts"] = ts
            if out["last_ts"] is None or ts > out["last_ts"]:
                out["last_ts"] = ts
        if not in_window(ts, since, until):
            continue
        out["lines_in_window"] += 1

        if any(signature in raw for signature in P253_SIGNATURES):
            out["p253_diagnostics"] += 1
            if len(out["p253_samples"]) < 5:
                out["p253_samples"].append(raw.strip()[:300])

        revoked = _REVOKED_RE.search(raw)
        if revoked:
            task = revoked.group("task")
            klass = classify_task(task)
            out["revoked_by_class"][klass] += 1
            if klass == "other":
                out["revoked_other_tasks"][task] += 1
            if len(out["revoked_samples"]) < 8:
                out["revoked_samples"].append(raw.strip()[:220])

        received = _RECEIVED_RE.search(raw)
        if received and ts is not None:
            rtask = received.group("task").rsplit(".", 1)[-1]
            out["received_moments"].append((rtask, received.group("task_id"), ts))

        succeeded = _SUCCEEDED_RE.search(raw)
        if succeeded:
            task = succeeded.group("task")
            leaf = task.rsplit(".", 1)[-1]
            out["succeeded_by_task"][task] += 1
            if ts is not None:
                out["succeeded_moments"].append((leaf, ts))
                out["succeeded_events"].append((leaf, succeeded.group("task_id"), ts))
                if out["last_success_ts"] is None or ts > out["last_success_ts"]:
                    out["last_success_ts"] = ts
            if leaf == "run_all_regions_theme":
                out["waves_succeeded"] += 1
            bucket = out["duration_by_class"][classify_task(task)]
            bucket["n"] += 1
            if bucket is not out["duration_by_class"]["other"] and ts is not None:
                if out["last_publication_ts"] is None or ts > out["last_publication_ts"]:
                    out["last_publication_ts"] = ts
            try:
                duration = float(succeeded.group("dur"))
            except (TypeError, ValueError):
                duration = 0.0
            bucket["sec"] += duration
            bucket["max"] = max(bucket["max"], duration)

        if _PUBLISHED_RE.search(raw):
            out["digest_published"] += 1
        if "daily digest: регион=" in raw:
            out["digest_regions_seen"] += 1
        fanout = _FANOUT_RE.search(raw)
        if fanout:
            out["digest_fanout_regions"] = int(fanout.group(1))
    return out


def slot_budget(
    log_stats: Dict[str, Any],
    since: Optional[datetime],
    until: Optional[datetime],
    *,
    slots: int = DEFAULT_SLOTS,
    night_window: Optional[Tuple[Optional[datetime], Optional[datetime]]] = None,
) -> Dict[str, Any]:
    """Бюджет ночи: сколько слот-времени съел каждый класс и хватило ли ёмкости.

    **Зачем.** Гейты отвечают на вопрос «вышли ли волны», но не отвечают на
    вопрос «почему не вышли». Без счёта занятых слотов ночь красная по
    следствию, а решение (фото в сборнике, второй юнит, сдвиг слота) приходится
    угадывать. Бюджет даёт три числа: сколько слот-времени занял каждый класс,
    какова загрузка ёмкости и сколько мест публикации нужно, чтобы спрос влез.

    **Как считается спрос.** Сумма времени успешных задач **плюс оценка
    потерянных**: отброшенная по сроку задача заняла бы столько же, сколько
    средняя успешная задача того же класса. Без этой добавки загрузка
    показывала бы зелёную ночь, в которой четверть волн пропала молча (P253):
    пропавшие задачи слота не занимали — они в нём и не дошли.

    **Ёмкость — от всей ночи, а не от прошедшей части окна.** Ночь живёт
    21:40→05:00; вердикт, снятый в 23:53, меряет спрос за 2 ч 13 мин, но
    сравнивать его надо с **полной** ёмкостью ночи (7 ч 20 мин × места).
    Иначе ночь, снятая на рассвете, выглядит переполненной на 107 %, хотя
    занято 32 % (живой замер 29.11 23:53 — дефект найден и починен).

    **Что это не.** Не гейт: решение о том, красная ночь или нет, принимают
    гейты приёмки (волны вышли / не вышли, сборники вышли / не вышли). Бюджет
    объясняет причину и даёт владельцу цену каждого варианта.
    """
    measured_sec = 0.0
    if since is not None:
        end = until or datetime.now(MSK)
        measured_sec = max(0.0, (end - since).total_seconds())
    night_sec = measured_sec
    if night_window:
        night_start, night_end = night_window
        if night_start is not None and night_end is not None:
            night_sec = max(0.0, (night_end - night_start).total_seconds())
    capacity = night_sec * max(1, int(slots))

    durations = log_stats.get("duration_by_class") or {}
    revoked = log_stats.get("revoked_by_class") or {}
    classes: Dict[str, Dict[str, Any]] = {}
    demand = 0.0
    for klass in ("digest", "wave", "other"):
        bucket = durations.get(klass) or {"n": 0, "sec": 0.0, "max": 0.0}
        done = int(bucket.get("n") or 0)
        spent = float(bucket.get("sec") or 0.0)
        lost = int(revoked.get(klass) or 0)
        avg = (spent / done) if done else 0.0
        lost_sec = avg * lost
        demand += spent + lost_sec
        classes[klass] = {
            "succeeded": done,
            "sec": spent,
            "max_sec": float(bucket.get("max") or 0.0),
            "avg_sec": avg,
            "lost": lost,
            "lost_sec": lost_sec,
            "share_pct": 0.0,
        }

    # Простой хвоста: слоты свободны, а спрос уже кончился (или пропал по сроку).
    idle_tail = 0.0
    last_publication = log_stats.get("last_publication_ts")
    if since is not None and until is not None and last_publication is not None:
        idle_tail = max(0.0, (until - last_publication).total_seconds())

    load_pct = (100.0 * demand / capacity) if capacity else 0.0
    needed = 0
    if night_sec > 0:
        needed = int(-(-demand // night_sec))  # ceil без импорта math
    return {
        "slots": int(slots),
        "measured_sec": measured_sec,
        "night_sec": night_sec,
        "window_sec": night_sec,
        "capacity_sec": capacity,
        "demand_sec": demand,
        "load_pct": load_pct,
        "needed_slots": needed,
        "idle_tail_sec": idle_tail,
        "classes": classes,
    }


def budget_lines(budget: Dict[str, Any]) -> List[str]:
    """Бюджет ночи — человекочитаемыми строками."""
    if budget["window_sec"] <= 0:
        return ["бюджет ночи: окно ещё не началось (срез снят до слота сводки)"]
    partial = budget.get("measured_sec", 0) < budget["window_sec"] - 60
    head = (
        "бюджет ночи: %d место(а) публикации, ёмкость %.1f слот-ч, спрос %.1f слот-ч (%.0f%%)"
        % (
            budget["slots"],
            budget["capacity_sec"] / 3600,
            budget["demand_sec"] / 3600,
            budget["load_pct"],
        )
    )
    if partial:
        head += " — спрос накоплен за %.1f ч из %.1f ч ночи (нижняя граница)" % (
            budget["measured_sec"] / 3600,
            budget["window_sec"] / 3600,
        )
    lines = [head]
    for klass in ("digest", "wave", "other"):
        row = budget["classes"][klass]
        if not row["succeeded"] and not row["lost"]:
            continue
        lines.append(
            "  %-6s успешно=%4d занято=%7.0f с (%.2f слот-ч) средняя=%5.0f с "
            "макс=%5.0f с | потеряно=%3d (≈%6.0f с)"
            % (
                klass,
                row["succeeded"],
                row["sec"],
                row["sec"] / 3600,
                row["avg_sec"],
                row["max_sec"],
                row["lost"],
                row["lost_sec"],
            )
        )
    if budget["needed_slots"]:
        lines.append(
            "  спрос требует %d место(а) публикации (иначе часть заданий истекает по сроку)"
            % budget["needed_slots"]
        )
    if budget["idle_tail_sec"] > 0:
        lines.append(
            "  простой хвоста: %.1f слот-ч (слоты свободны, а спрос уже не пришёл)"
            % (budget["idle_tail_sec"] / 3600)
        )
    return lines


def digest_publications_db(
    since: Optional[datetime],
    until: Optional[datetime],
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Сколько регионов получили сборник сводки — по журналу публикаций.

    Логи воркеров обнуляются на рестарте юнита (P257), а журнал публикаций —
    нет. Поэтому число сборников берём из базы: рестарт посреди ночи не должен
    превращать зелёную ночь в красную только потому, что лог потерялся.

    ``published_at`` в базе — UTC без зоны; окно приводим туда же.

    **Возвращает пару (данные, причина отказа).** Молчаливый ``None`` здесь стоил
    ночи: гейт сборников уходил в «нечем судить» с текстом «живая база
    недоступна — журнал публикаций не прочитан», и **причины не знал никто**
    (вердикт 02.12→03.12). Причина отказа — это факт о ночи, а не деталь реализации.

    **Петля — общая, не своя.** Запрос идёт через ``run_coro``
    ([utils/celery_asyncio](../../utils/celery_asyncio.py)): пул asyncpg привязан
    к петле процесса, и ``asyncio.run`` поднимал **вторую** петлю — в воркере это
    давало отказ вида «Future attached to a different loop», который глотался и
    выглядел как «база недоступна». Ровно тот класс, который прибор ловит в
    других местах, — на этот раз в нём самом.
    """
    try:
        from sqlalchemy import text

        from database.connection import get_db_session_context
    except Exception as exc:  # noqa: BLE001 — без базы отчёт не хуже, просто беднее
        return None, "не удалось импортировать доступ к базе: %s: %s" % (
            type(exc).__name__,
            exc,
        )

    def _utc(value: Optional[datetime]) -> Optional[datetime]:
        if value is None:
            return None
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    start = _utc(since)
    stop = _utc(until) or datetime.utcnow()

    async def _query() -> Dict[str, Any]:
        async with get_db_session_context() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT count(DISTINCT region_code), count(*) "
                        "FROM published_posts "
                        "WHERE kind = 'digest' AND published_at >= :start "
                        "AND published_at < :stop"
                    ),
                    {"start": start, "stop": stop},
                )
            ).first()
        return {"regions": int(row[0] or 0), "publications": int(row[1] or 0)}

    try:
        from utils.celery_asyncio import run_coro
    except Exception:  # noqa: BLE001 — прибор вне репозитория: своя петля
        run_coro = asyncio.run  # type: ignore[assignment]

    try:
        return run_coro(_query()), ""
    except Exception as exc:  # noqa: BLE001 — база недоступна, суд продолжим по логам
        return None, "%s: %s" % (type(exc).__name__, exc)


def wave_slot_status(
    succeeded_moments: Iterable[Tuple[str, datetime]],
    night_start: datetime,
    *,
    received_moments: Optional[Iterable[Tuple[str, str, datetime]]] = None,
    succeeded_events: Optional[Iterable[Tuple[str, str, datetime]]] = None,
) -> List[Dict[str, Any]]:
    """Выполнены ли вечерние слоты волн (22:00 / 22:20 / 22:50).

    Слот выполнен, если:
    * задача слота **успешно** отработала в окне ``[слот, слот + 10 мин]``; или
    * задача **стартовала** в этом окне (`received`) и её же `task_id`
      успешно завершился позже в этом прогоне — мать волны живёт дольше
      10 минут (P273: admin стартовала 22:20, успех 22:33:41).

    Старое правило «только успех в окне» оставлено для вызовов без списка
    `received_moments`; проверка по слотам не даёт длинной волне закрыть
    чужой слот. Без успеха старт не считается выполнением.
    """
    succeeded = list(succeeded_moments)
    ok_ids = {tid for _, tid, _ in (succeeded_events or []) if tid}
    statuses: List[Dict[str, Any]] = []
    for name, (hour, minute), task in EVENING_WAVE_SLOTS:
        slot = night_start.replace(hour=hour, minute=minute, second=0, microsecond=0)
        limit = slot + SLOT_WINDOW
        ok = any(
            leaf == task and slot <= moment < limit
            for leaf, moment in succeeded
            if moment is not None
        )
        if not ok and received_moments is not None and ok_ids:
            ok = any(
                leaf == task and tid in ok_ids and slot <= moment < limit
                for leaf, tid, moment in received_moments
                if moment is not None
            )
        statuses.append(
            {
                "name": name,
                "task": task,
                "slot": slot.isoformat(),
                "ok": ok,
            }
        )
    return statuses


def default_since(now: Optional[datetime] = None) -> datetime:
    """Начало окна: слот сводки последнего прошедшего дня (21:40 МСК)."""
    moment = now or datetime.now(MSK)
    slot = moment.replace(hour=DIGEST_SLOT[0], minute=DIGEST_SLOT[1], second=0, microsecond=0)
    if moment < slot:
        slot -= timedelta(days=1)
    return slot


def night_window(now: Optional[datetime] = None) -> Dict[str, Any]:
    """Ночное окно и режим работы: слот сводки 21:40 → 05:00 следующего дня.

    Ночь — это слот 21:40 и следующие семь часов двадцать минут. Режим:

    * ``prepare`` — за два часа до слота: готовимся к ночи, снимаем базу
      хвоста; суд не выносится, ноча ещё не было;
    * ``active`` — ночь идёт (21:40…23:50): суд не выносится, последняя волна
      ещё может идти;
    * ``verdict`` — ночь закончилась, суд выносится;
    * ``day`` — днём: суд выносится за прошлую ночь (её доказательства могли
      обнулиться на рестарте — об этом отчёт скажет прямо).
    """
    moment = now or datetime.now(MSK)
    slot = moment.replace(hour=DIGEST_SLOT[0], minute=DIGEST_SLOT[1], second=0, microsecond=0)
    mode = "day"
    if moment >= slot:
        night = slot
        mode = "active"
    elif moment.hour < NIGHT_END_SLOT[0]:
        # после полуночи и до 05:00 — вердикт за ночь, что кончилась
        night = slot - timedelta(days=1)
        mode = "verdict"
    elif moment >= slot - PREPARE_LEAD:
        # 19:40…21:40 — база хвоста для сегодняшней ночи
        night = slot
        mode = "prepare"
    else:
        night = slot - timedelta(days=1)
    end = (night + timedelta(days=1)).replace(
        hour=NIGHT_END_SLOT[0], minute=0, second=0, microsecond=0
    )
    last_slot = night.replace(
        hour=EVENING_WAVE_SLOTS[-1][1][0],
        minute=EVENING_WAVE_SLOTS[-1][1][1],
        second=0,
        microsecond=0,
    )
    ready_at = last_slot + timedelta(seconds=_region_spread_seconds()) + VERDICT_MARGIN
    if mode == "active" and moment >= ready_at:
        mode = "verdict"
    return {
        "start": night,
        "end": end,
        "ready_at": ready_at,
        "mode": mode,
        "night": night.strftime("%Y-%m-%d"),
    }


def night_bounds(since: datetime) -> Tuple[datetime, datetime]:
    """Границы ночи, которой принадлежит момент ``since``: слот сводки → 05:00.

    Ночь начинается в 21:40 и кончается в 05:00 следующих суток, поэтому окно
    после полуночи принадлежит ночи **предыдущего** дня.
    """
    slot = since.replace(hour=DIGEST_SLOT[0], minute=DIGEST_SLOT[1], second=0, microsecond=0)
    if since < slot:
        slot -= timedelta(days=1)
    end = (slot + timedelta(days=1)).replace(
        hour=NIGHT_END_SLOT[0], minute=0, second=0, microsecond=0
    )
    return slot, end


def parse_iso_moment(value: str) -> datetime:
    """ISO-время → московское (naive трактуется как МСК)."""
    text = value.strip().replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:  # noqa: BLE001
        raise argparse.ArgumentTypeError(f"не разобрано время: {value!r}") from exc
    if moment.tzinfo is None:
        return moment.replace(tzinfo=MSK)
    return moment.astimezone(MSK)


def journal_rows(
    path: Path,
    *,
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Строки журнала расхода в окне (``ts`` приводится к МСК)."""
    if not path.exists():
        return []
    rows: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        stamp = record.get("ts")
        if not stamp:
            continue
        try:
            moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        except ValueError:
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=MSK)
        else:
            moment = moment.astimezone(MSK)
        if since is not None and moment < since:
            continue
        if until is not None and moment > until:
            continue
        rows.append(record)
    return rows


def paid_calls(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Платные вызовы в окне: по движку и по метке."""
    by_engine: Counter = Counter()
    by_label: Counter = Counter()
    failures: Counter = Counter()
    for record in rows:
        engine = str(record.get("engine") or "?")
        label = str(record.get("label") or "?")
        by_engine[engine] += 1
        if engine == "deepseek":
            by_label[label] += 1
        if not record.get("ok", False):
            failures[str(record.get("reason") or "без причины")] += 1
    return {
        "by_engine": dict(by_engine),
        "deepseek_by_label": dict(by_label),
        "paid_total": by_label_total(by_label),
        "failures": dict(failures),
    }


def by_label_total(counter: Counter) -> int:
    return int(sum(counter.values()))


def engine_calls(rows: List[Dict[str, Any]], label: str = "") -> Dict[str, Any]:
    """Вызовы движка в окне: успехи и отказы по причинам."""
    ok = 0
    failed = 0
    reasons: Counter = Counter()
    engines: Counter = Counter()
    for record in rows:
        if label and str(record.get("label") or "") != label:
            continue
        engines[str(record.get("engine") or "?")] += 1
        if record.get("ok", False):
            ok += 1
        else:
            failed += 1
            reasons[str(record.get("reason") or "без причины")] += 1
    return {
        "ok": ok,
        "failed": failed,
        "reasons": dict(reasons),
        "engines": dict(engines),
    }


def redis_snapshot(broker_url: str) -> Dict[str, Any]:
    """Хвост ``unacked``, очереди и состав хвоста по задачам."""
    from kombu import Connection

    with Connection(broker_url) as conn:
        client = conn.default_channel.client
        raw = client.hgetall("unacked")
        queues = {name: int(client.llen(name)) for name in QUEUES}

    composition: Dict[str, int] = {}
    lenta = 0
    night = 0
    for payload in raw.values():
        try:
            task, args, kwargs = payload_parts(payload)
        except Exception:  # noqa: BLE001 — битое сообщение не должно ронять отчёт
            task, args, kwargs = "<не разобрано>", [], {}
        composition[task] = composition.get(task, 0) + 1
        if is_lenda_task(args, kwargs):
            lenta += 1
        if is_night_publication(task, args, kwargs):
            night += 1
    return {
        "unacked": len(raw),
        "unacked_by_task": composition,
        "lenda": lenta,
        "night_publication": night,
        "queues": queues,
    }


def is_lenda_task(args: List[Any], kwargs: Dict[str, Any]) -> bool:
    """Лента хаба? Тик волны `region_code="copy"`, `theme="setka"`.

    Отличается от волновых задач **региона** тем, что лента ходит раз в пять
    минут весь день (06:00–23:00), а волны региона — веером по слоту. В хвосте
    `unacked` лента копится весь день и к ночи отношения не имеет.
    """
    region = str(kwargs.get("region_code") or (args[0] if args else ""))
    theme = str(kwargs.get("theme") or (args[1] if len(args) > 1 else ""))
    return region == "copy" and theme == "setka"


def payload_parts(payload: bytes) -> Tuple[str, List[Any], Dict[str, Any]]:
    """Задача, позиционные аргументы и kwargs из сообщения kombu.

    ``restore_unacked.describe`` отдаёт только kwargs, а вечерняя волна
    приходит позиционными аргументами (``args=[region, theme]``) — поэтому
    разбираем тело сообщения сами.
    """
    import base64
    import json as _json

    from kombu.utils.json import loads

    message, _exchange, _routing = loads(payload)
    headers = message.get("headers") or {}
    task = str(headers.get("task") or "?")
    args: List[Any] = []
    kwargs: Dict[str, Any] = {}
    try:
        body = _json.loads(base64.b64decode(message["body"]))
        args = list(body[0] or [])
        kwargs = dict(body[1] or {})
    except Exception:  # noqa: BLE001 — битое сообщение не должно ронять отчёт
        pass
    return task, args, kwargs


def is_night_publication(task: str, args: List[Any], kwargs: Dict[str, Any]) -> bool:
    """Задача **этой ночи** — сводка или вечерняя волна?

    В хвосте `unacked` весь день лежит **дневная** работа: региональные задачи
    волны `novost` (20:40, окно разведения 50 мин) и тики ленты хаба. Живой
    замер 29.11 19:41→20:14: хвост вырос с 33 до 62 задач **до слота сводки** —
    гейт «в хвосте нет волн/сводки» краснел на ночи, которая даже не
    началась (тот же класс, что P260: критерий неверно).

    Поэтому в хвосте ночи считаются только задачи ночи: сводка
    (``publish_daily_digest_region``), мамы вечерних волн
    (``run_all_regions_theme``) и их региональные задачи (темы `admin`,
    `sport`). Дневные волны и лента хаба в счёт не входят.
    """
    leaf = task.rsplit(".", 1)[-1]
    if leaf in ("publish_daily_digest_region", "run_all_regions_theme"):
        return True
    if leaf == "parse_and_publish_theme":
        theme = str(kwargs.get("theme") or (args[1] if len(args) > 1 else ""))
        return theme in NIGHT_WAVE_THEMES
    return False


def publication_tasks_count(composition: Dict[str, int], lenta: int = 0) -> int:
    """Сколько в хвосте `unacked` сообщений волн и сводки — **грубая оценка**.

    ⚠️ **Гейт приёмки эту функцию не использует:** ему нужен точный счёт задач
    **этой ночи** — по аргументам сообщения (``redis_snapshot`` →
    ``night_publication``, см. ``is_night_publication``). Здесь — состав хвоста
    для отчёта.

    Хвост колышется: периодические задачи (`dispatch_ad_reposts`,
    `dispatch_broadcasts`, `scan_suggested_ads`) в нём **живут минутами** — они
    в работе, и через минуту будут подтверждены. 27.11 хвост гулял 10 → 13 →
    10 → 14 за час. Считать гейтом весь хвост — значит ловить эту чехарду и
    получать ложную тревогу; ловить надо **только то, что означает потерю
    публикации этой ночи**.

    ``composition`` — счётчик «задача → сколько», ``lenta`` — сколько из них
    пришлось на ленту хаба (её тики раз в пять минут весь день; в хвосте ночи
    их нет — после 23:52 они не приходят, а до слота сводки это дневная
    очередь, а не ночная потеря).
    """
    total = 0
    for task, count in (composition or {}).items():
        if classify_task(task) in ("wave", "digest"):
            total += int(count)
    return max(0, total - int(lenta or 0))


def memory_free_mb() -> Optional[int]:
    """Сколько памяти свободно (МБ). ``None`` — не смогли измерить."""
    try:
        import psutil

        return int(psutil.virtual_memory().available / (1024 * 1024))
    except Exception:  # noqa: BLE001 — метрика не должна ронять отчёт
        return None


def load_baseline(
    path: Path,
    night: str,
    since: Optional[datetime],
) -> Optional[Dict[str, Any]]:
    """База хвоста ``unacked``, записанная **для этой ночи**.

    База нужна, потому что «хвост пуст» как критерий приёмки не работает: хвост
    прошлой ночи лежит в ``unacked`` часами (задачи ждут возврата), и без базы
    гейт красный ещё до начала ночи. Сравнивать надо **не вырос ли** хвост.

    База другой ночи не берётся: сравнивать хвост после волн с хвостом,
    снятым вчерашним вечером, — бессмысленно. Протухшая тоже.
    """
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    stamp = data.get("ts")
    if not stamp:
        return None
    if data.get("publication") is None:
        # База старого формата (без счёта волн/сводки) — она измеряла весь хвост,
        # а весь хвост колышется. Такая база не годится: считаем заново.
        return None
    if data.get("definition") != BASELINE_DEFINITION:
        # База снята по **старому** правилу (хвост целиком, включая ленту хаба) —
        # с новым правилом она несопоставима: переснимаем (живой замер 29.11:
        # хвост вырос с 33 до 58 ещё до слота сводки, и гейт краснел на здоровой
        # ночи, которая ещё не началась).
        return None
    if data.get("night") and str(data["night"]) != night:
        return None
    try:
        moment = datetime.fromisoformat(str(stamp))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=MSK)
    if since is not None and moment < since - BASELINE_MAX_AGE:
        return None
    return data


def save_baseline(
    path: Path,
    night: str,
    unacked: int,
    publication: int,
    now: datetime,
) -> None:
    """Записать базу хвоста ``unacked`` (файл в ``logs/`` переживает рестарт)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "night": night,
                "ts": now.isoformat(),
                "unacked": int(unacked),
                "publication": int(publication),
                "definition": BASELINE_DEFINITION,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def broker_url() -> str:
    url = os.environ.get("CELERY_BROKER_URL") or os.environ.get("REDIS_URL") or ""
    if not url.startswith("redis"):
        url = "redis://127.0.0.1:6379/0"
    return url


def load_env_files() -> int:
    """Подхватить env-файл стенда (на Windows — единственный источник)."""
    if not os.environ.get("SETKA_ENV_FILES"):
        default = REPO_ROOT / "config" / "local-stand.env"
        if default.exists():
            os.environ["SETKA_ENV_FILES"] = str(default)
    try:
        from infra.windows.local_env import load_local_env
    except ImportError:
        return 0
    return load_local_env()


def gate_status(gate: Dict[str, Any]) -> str:
    """Состояние гейта: «пройден», «провален» или «нечем судить».

    Читает и новый формат (поле ``status``), и старый, где состояний было два:
    ``ok=False`` при ``judged=False`` — это и есть «нечем судить». Старые
    отчёты остаются читаемыми, новые — совместимы со старым парсером.
    """
    status = gate.get("status")
    if status in (GATE_PASS, GATE_FAIL, GATE_UNKNOWN):
        return status
    if not gate.get("judged", True):
        return GATE_UNKNOWN
    return GATE_PASS if gate.get("ok") else GATE_FAIL


def _gate(
    gate_id: str,
    title: str,
    value: Any,
    expect: Any,
    ok: bool,
    judged: bool,
    note: str,
    reason: str = "",
) -> Dict[str, Any]:
    """Гейт в общем виде: два состояния + третье («нечем судить»).

    Старые поля (``ok``, ``judged``) остаются на месте — старый парсер должен
    открывать новый отчёт (P260, правка 01.12).
    """
    if not judged:
        status = GATE_UNKNOWN
    elif ok:
        status = GATE_PASS
    else:
        status = GATE_FAIL
    return {
        "id": gate_id,
        "title": title,
        "value": value,
        "expect": expect,
        "ok": bool(ok),
        "judged": bool(judged),
        "status": status,
        "reason": reason,
        "note": note,
    }


def log_span(name: str, lines: Iterable[str]) -> Dict[str, Any]:
    """Размах журнала юнита: с какой по какую строку он дотягивается.

    Берутся **все** строки файла, а не только строки окна: так видно, что
    журнал был обнулён на рестарте (P257) и ночь не покрыта. Обнулённый
    журнал — это не «нулевой отчёт», а **нет данных**.
    """
    stats = scan_lines(lines)
    return {
        "name": name,
        "first_ts": stats["first_ts"],
        "last_ts": stats["last_ts"],
        "lines_total": stats["lines_total"],
    }


def span_covers_window(
    span: Dict[str, Any],
    since: datetime,
    until: Optional[datetime],
) -> bool:
    """Покрывает ли журнал окно ночи целиком.

    Допуск — в пределах окна слота (10 минут): журнал может начаться парой
    минут позже слота сводки, это ещё не «обнуление на рестарте».
    """
    first_ts = span.get("first_ts")
    last_ts = span.get("last_ts")
    if first_ts is None or last_ts is None:
        return False
    if first_ts > since + SLOT_WINDOW:
        return False
    if until is not None and last_ts < until - SLOT_WINDOW:
        return False
    return True


def span_covers_slot(span: Dict[str, Any], slot: datetime) -> bool:
    """Покрыт ли слот журналом: в нём есть строки и до слота, и после него."""
    first_ts = span.get("first_ts")
    last_ts = span.get("last_ts")
    if first_ts is None or last_ts is None:
        return False
    return first_ts <= slot <= last_ts


def journal_first_moment(path: Path) -> Optional[datetime]:
    """Момент самой ранней строки журнала расхода (None — журнала нет).

    Журнал переживает рестарт, но **не** живёт вечно: он начинается с какого-то
    момента. Если ночь была раньше начала журнала, то «0 платных вызовов» —
    не факт, а отсутствие данных: судить нельзя.
    """
    if not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                stamp = record.get("ts")
                if not stamp:
                    continue
                try:
                    moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
                except ValueError:
                    continue
                if moment.tzinfo is None:
                    moment = moment.replace(tzinfo=MSK)
                return moment
    except OSError:
        return None
    return None


def build_coverage(
    *,
    spans: List[Dict[str, Any]],
    expected_logs: Iterable[str],
    since: datetime,
    until: Optional[datetime],
    slots: List[Dict[str, Any]],
    digest_db: Optional[Dict[str, Any]],
    digest_source: str = "",
    digest_db_reason: str = "",
    baseline: Optional[Dict[str, Any]] = None,
    redis_stats: Optional[Dict[str, Any]] = None,
    neural_journal_exists: bool = False,
    neural_journal_since: Optional[datetime] = None,
    window_reached: bool = True,
) -> Dict[str, Any]:
    """Покрытие ночи данными: что читалось, что пусто и чем это мешает судить.

    **Зачем.** Гейт, для которого данных нет, должен говорить «нечем судить»,
    а не «провал». Но «нечем судить» без объяснения — тоже ложь: человек
    должен видеть, **какой** источник пуст и **почему** (журнал обнулён на
    рестарте, база не снята, окно не наступило).
    """
    if not window_reached:
        # Окно ночи ещё не наступило: данных нет и быть не может — судить не о чем.
        sources = {
            source_id: {
                "read": False,
                "usable": False,
                "reason": "окно ночи ещё не наступило",
            }
            for source_id in SOURCE_ORDER
        }
        sources["wave_log"]["slots"] = {str(slot.get("name")): False for slot in slots}
        return {"sources": sources, "window_reached": False}

    found_names = {span["name"] for span in spans}
    missing = [name for name in expected_logs if name not in found_names]
    uncovered = [span["name"] for span in spans if not span_covers_window(span, since, until)]

    logs_reason = ""
    if missing:
        logs_reason = "лог юнита не найден: %s" % ", ".join(missing)
    elif uncovered:
        logs_reason = "журнал не покрывает ночь (обнулён на рестарте, P257): %s" % ", ".join(
            uncovered
        )
    logs_usable = bool(spans) and not missing and not uncovered

    wave_spans = [span for span in spans if "wave" in span["name"]]
    covered_slots: Dict[str, bool] = {}
    for slot in slots:
        moment = parse_iso_moment(str(slot.get("slot")))
        covered_slots[str(slot.get("name"))] = any(
            span_covers_slot(span, moment) for span in wave_spans
        )

    wave_reason = ""
    if not wave_spans:
        wave_reason = "лог волнового юнита не найден"
    elif not span_covers_window(wave_spans[0], since, until):
        wave_reason = "журнал волнового юнита не покрывает ночь (обнулён на рестарте, P257)"

    digest_reason = ""
    if digest_db is not None:
        digest_reason = ""
    elif digest_source:
        digest_reason = "прочитано вне живой базы: %s" % digest_source
    elif logs_usable:
        # Базы нет, но журнал воркеров жив: сборники считаются по нему — это
        # запасной источник, и покрытие должно говорить об этом прямо.
        # Причина отказа (если названа) идёт следом: «нечем судить» без причины
        # читается как «ночь неполная», а не как «прибор не смог прочитать».
        digest_reason = "живая база недоступна%s — сборники посчитаны по журналу воркеров" % (
            (" (%s)" % digest_db_reason) if digest_db_reason else "",
        )
    else:
        digest_reason = "живая база недоступна%s — журнал публикаций не прочитан" % (
            (" (%s)" % digest_db_reason) if digest_db_reason else "",
        )

    redis_stats = redis_stats or {}
    redis_ok = bool(redis_stats) and "error" not in redis_stats

    journal_reason = ""
    journal_ok = bool(neural_journal_exists)
    if not journal_ok:
        journal_reason = "журнала расхода нет на диске"
    elif neural_journal_since is not None and neural_journal_since > since:
        # Журнал начался позже окна ночи: «0 платных вызовов» тогда — не факт,
        # а отсутствие данных. Судить нельзя.
        journal_ok = False
        journal_reason = (
            "журнал расхода начался позже окна ночи (%s)"
            % neural_journal_since.strftime("%d.%m %H:%M")
        )

    sources = {
        "worker_logs": {
            "read": bool(spans),
            "usable": logs_usable,
            "reason": logs_reason,
        },
        "wave_log": {
            "read": bool(wave_spans),
            "usable": bool(wave_spans) and not wave_reason,
            "reason": wave_reason,
            "slots": covered_slots,
        },
        "publications_db": {
            "read": digest_db is not None or bool(digest_source),
            "usable": digest_db is not None or bool(digest_source),
            "reason": digest_reason,
        },
        "baseline": {
            "read": baseline is not None,
            "usable": baseline is not None,
            "reason": (
                "" if baseline is not None else "база не снята (окно 19:40–21:40 пропущено)"
            ),
        },
        "redis": {
            "read": redis_ok,
            "usable": redis_ok,
            "reason": "" if redis_ok else "хвост и очереди недоступны",
        },
        "neural_journal": {
            "read": bool(neural_journal_exists),
            "usable": journal_ok,
            "reason": journal_reason,
        },
    }
    return {"sources": sources, "window_reached": True}


def coverage_summary(coverage: Dict[str, Any], gates: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Сколько гейтов судимо и какие остались «нечем судить»."""
    total = len(gates)
    unknown = [gate["id"] for gate in gates if gate_status(gate) == GATE_UNKNOWN]
    failed = [gate["id"] for gate in gates if gate_status(gate) == GATE_FAIL]
    judged = total - len(unknown)
    pct = (100.0 * judged / total) if total else 0.0
    summary = dict(coverage or {})
    summary.update(
        {
            "gates_total": total,
            "gates_judged": judged,
            "gates_unknown": len(unknown),
            "gates_failed": len(failed),
            "judged_pct": round(pct, 1),
            "unknown_gates": unknown,
            "failed_gates": failed,
            "min_judged_pct": MIN_JUDGED_PCT,
            "complete": pct >= MIN_JUDGED_PCT,
        }
    )
    return summary


def build_gates(
    log_stats: Dict[str, Any],
    redis_stats: Dict[str, Any],
    paid: Dict[str, Any],
    *,
    expect_waves: int,
    expect_regions: int,
    baseline: Optional[Dict[str, Any]] = None,
    slots: Optional[List[Dict[str, Any]]] = None,
    digest_regions: Optional[int] = None,
    coverage: Optional[Dict[str, Any]] = None,
    digest_source: str = "",
) -> List[Dict[str, Any]]:
    """Гейты приёмки — те, что в будильнике, но с разделением классов.

    У каждого гейта **три** состояния: пройден, провален и «нечем судить»
    (данных нет). Гейт нечем судить остаётся в отчёте и в счётчике — меняется
    его вердикт, а не его наличие (P260, правка 01.12).
    """
    revoked = log_stats.get("revoked_by_class") or {"wave": 0, "digest": 0, "other": 0}
    diagnostics = int(log_stats.get("p253_diagnostics") or 0)
    slots = slots or []
    published_log = int(log_stats.get("digest_published") or 0)
    # Сборники сводки считаем по журналу публикаций: он переживает обнуление
    # логов на рестарте (P257). Лог — только сверка.
    published = published_log if digest_regions is None else int(digest_regions)
    publication = int(redis_stats.get("publication", 0))
    base_publication = (baseline or {}).get("publication")

    sources = (coverage or {}).get("sources") or {}
    legacy = coverage is None
    covered_slots = (sources.get("wave_log") or {}).get("slots") or {}

    def usable(source_id: str) -> bool:
        source = sources.get(source_id)
        if source is None:
            return True  # покрытие не задано (старый вызов) — источник считаем годным
        return bool(source.get("usable", True))

    def why(source_id: str, fallback: str) -> str:
        source = sources.get(source_id) or {}
        return str(source.get("reason") or fallback)

    logs_usable = usable("worker_logs")
    logs_reason = why("worker_logs", "логи воркеров не покрывают ночь")

    # --- слоты вечерних волн: каждый покрыт своим журналом ------------------
    slot_states: List[Dict[str, Any]] = []
    for slot in slots:
        name = str(slot.get("name"))
        covered = True if legacy else bool(covered_slots.get(name, False))
        if not covered:
            state = "НЕЧЕМ СУДИТЬ"
        elif slot.get("ok"):
            state = "ок"
        else:
            state = "НЕ ВЫПОЛНЕН"
        slot_states.append(
            {
                "name": name,
                "ok": bool(slot.get("ok")),
                "judged": covered,
                "state": state,
            }
        )
    slots_done = sum(1 for item in slot_states if item["judged"] and item["ok"])
    slots_failed = [item for item in slot_states if item["judged"] and not item["ok"]]
    slots_unknown = [item for item in slot_states if not item["judged"]]
    slots_note = ", ".join("%s — %s" % (item["name"], item["state"]) for item in slot_states)

    if slots_failed:
        waves_status = GATE_FAIL
        waves_reason = ""
    elif slots_unknown or not slot_states:
        # Ни один слот не судится — журнала нет или он не покрывает ночь.
        # Это «нечем судить», а не провал: доказательств провала нет.
        waves_status = GATE_UNKNOWN
        waves_reason = why(
            "wave_log",
            "журнал волнового юнита не покрывает слот (обнулён на рестарте, P257)",
        )
    else:
        waves_status = GATE_PASS
        waves_reason = ""

    # --- гейт по хвосту: без базы сравнивать не с чем -----------------------
    redis_usable = usable("redis")
    if base_publication is None:
        unacked_gate = _gate(
            "unacked",
            "в хвосте нет волн/сводки",
            publication,
            0,
            False,
            False,
            "база не записана в этом окне: запустите скрипт ДО волн, "
            "чтобы он записал базу, и судите по второму прогону",
            reason=why("baseline", "база хвоста не снята (окно 19:40–21:40 пропущено)"),
        )
    elif not redis_usable:
        unacked_gate = _gate(
            "unacked",
            "в хвосте нет волн/сводки",
            publication,
            int(base_publication),
            False,
            False,
            "хвост недоступен — сравнивать не с чем",
            reason=why("redis", "хвост и очереди недоступны"),
        )
    else:
        unacked_gate = _gate(
            "unacked",
            "в хвосте нет волн/сводки",
            publication,
            int(base_publication),
            publication <= int(base_publication),
            True,
            "не вырос относительно базы, записанной до волн",
        )

    digest_usable = usable("publications_db") or logs_usable
    paid_usable = usable("neural_journal")

    digest_note = (
        "регионов со сборником по журналу публикаций (в логе — %d); "
        "журнал переживает обнуление логов" % published_log
    )
    if digest_source:
        digest_note += "; источник: %s" % digest_source

    return [
        _gate(
            "p253",
            "диагностика общего event-loop",
            diagnostics,
            0,
            diagnostics == 0,
            logs_usable,
            "коллизии P253 в логах воркеров",
            reason="" if logs_usable else logs_reason,
        ),
        _gate(
            "revoked_publication",
            "отброшены волны или сводка",
            revoked["wave"] + revoked["digest"],
            0,
            (revoked["wave"] + revoked["digest"]) == 0,
            logs_usable,
            "потеря публикации; отбрасывание копий периодики (ad_reposts, "
            "broadcasts) считается отдельно и гейтом не является",
            reason="" if logs_usable else logs_reason,
        ),
        _gate(
            "waves",
            "вечерние волны выполнены",
            slots_done,
            expect_waves,
            slots_done >= expect_waves,
            waves_status != GATE_UNKNOWN,
            "слоты по расписанию: %s" % slots_note,
            reason=waves_reason,
        ),
        _gate(
            "digest",
            "сборники сводки опубликованы",
            published,
            expect_regions,
            published >= expect_regions,
            digest_usable,
            digest_note,
            reason=(
                "" if digest_usable else why("publications_db", "журнал публикаций недоступен")
            ),
        ),
        unacked_gate,
        _gate(
            "paid",
            "платных вызовов DeepSeek",
            paid["paid_total"],
            0,
            paid["paid_total"] == 0,
            paid_usable,
            "окно ночи; движок должен отвечать сам",
            reason="" if paid_usable else why("neural_journal", "журнала расхода нет"),
        ),
    ]


def decide_verdict(report: Dict[str, Any]) -> str:
    """Вердикт ночи.

    Краснеет **только** настоящий провал. «Нечем судить» — отдельная строка,
    а не молчаливый ноль; неполный вердикт никогда не «зелёный».
    """
    mode = report.get("mode")
    ready_at = str(report.get("ready_at") or "")
    if mode == "prepare":
        return "базовый прогон: ночь %s начнётся в 21:40 — суд после %s" % (
            report.get("night"),
            ready_at[11:16] or "23:50",
        )
    if mode == "active":
        return "ночь не закончена: последняя волна разводит регионы до %s — суд позже" % (
            ready_at[11:16] or "23:50"
        )
    if not (report.get("coverage") or {}).get("window_reached", True):
        # Окно ночи ещё не наступило — судить не о чем, и краснить не за что.
        return "неполный: окно ночи ещё не наступило (ночь %s) — данных нет" % report.get("night")

    gates = report.get("gates") or []
    coverage = report.get("coverage") or {}
    failed = [gate for gate in gates if gate_status(gate) == GATE_FAIL]
    unknown = [gate for gate in gates if gate_status(gate) == GATE_UNKNOWN]
    total = coverage.get("gates_total", len(gates)) or len(gates)
    judged = coverage.get("gates_judged", total - len(unknown))
    pct = coverage.get("judged_pct", 100.0 if not unknown else 0.0)

    if failed:
        verdict = "провалы: " + ", ".join(str(gate["id"]) for gate in failed)
        if unknown:
            verdict += " (нечем судить: %s)" % ", ".join(str(gate["id"]) for gate in unknown)
        return verdict
    if unknown:
        text = "неполный: нечем судить %s — судимо %d из %d гейтов" % (
            ", ".join(str(gate["id"]) for gate in unknown),
            judged,
            total,
        )
        if pct < MIN_JUDGED_PCT:
            text += " (меньше половины гейтов)"
        return text
    if pct < MIN_JUDGED_PCT:
        return "неполный: судимо %d из %d гейтов (меньше половины гейтов)" % (
            judged,
            total,
        )
    return "pass"


def verdict_exit_code(verdict: str) -> int:
    """Код возврата: 0 — зелёно, 1 — настоящий провал, 2 — данных не хватило."""
    if verdict == "pass":
        return 0
    if verdict.startswith("провалы"):
        return 1
    return 2


def render(report: Dict[str, Any]) -> str:
    """Человекочитаемый отчёт."""
    lines: List[str] = []
    window = report["window"]
    lines.append("=== Срез боевой ночи стенда ===")
    lines.append("окно: %s … %s (МСК)" % (window["since"], window["until"] or "сейчас"))
    if report.get("night"):
        lines.append(
            "ночь: %s, режим: %s, суд с %s"
            % (
                report.get("night"),
                report.get("mode"),
                (report.get("ready_at") or "")[11:16],
            )
        )
    lines.append("логи: %s" % ", ".join(window["logs"]))
    lines.append(
        "строк в окне: %d (всего %d, без времени %d)"
        % (
            report["logs"]["lines_in_window"],
            report["logs"]["lines_total"],
            report["logs"]["lines_without_ts"],
        )
    )
    first_ts = report["logs"].get("first_ts")
    if first_ts:
        last_ts = report["logs"].get("last_ts") or first_ts
        lines.append(
            "покрытие логов: с %s по %s"
            % (first_ts.strftime("%d.%m %H:%M"), last_ts.strftime("%d.%m %H:%M"))
        )
    lines.append("")
    lines.append("--- гейты ---")
    for gate in report["gates"]:
        status = gate_status(gate)
        if status == GATE_PASS:
            mark = "ОК"
        elif status == GATE_FAIL:
            mark = "ПРОВАЛ"
        else:
            mark = "НЕЧЕМ СУДИТЬ"
        note = gate.get("note") or ""
        if status == GATE_UNKNOWN and gate.get("reason"):
            note = "НЕЧЕМ СУДИТЬ: %s; %s" % (gate["reason"], note)
        lines.append(
            "  [%s] %-38s %s (ожидалось %s) — %s"
            % (mark, gate["title"], gate["value"], gate["expect"], note)
        )
    lines.append("")
    lines.append("--- покрытие ---")
    coverage = report.get("coverage") or {}
    sources = coverage.get("sources") or {}
    for source_id in SOURCE_ORDER:
        source = sources.get(source_id) or {}
        title = SOURCE_TITLES.get(source_id, source_id)
        if source.get("usable"):
            state = "прочитан"
        elif source.get("read"):
            state = "прочитан частично"
        else:
            state = "пусто"
        reason = source.get("reason") or ""
        lines.append("  %-42s %s%s" % (title + ":", state, (" — " + reason) if reason else ""))
    judged = coverage.get("gates_judged", 0)
    total = coverage.get("gates_total", 0)
    pct = coverage.get("judged_pct", 0.0)
    lines.append(
        "  судимо гейтов: %d из %d (%.0f%%) — зелёным вердикт быть не может, "
        "если судимо меньше %d%%" % (judged, total, pct, int(MIN_JUDGED_PCT))
    )
    unknown = coverage.get("unknown_gates") or []
    if unknown:
        lines.append("  нечем судить: %s" % ", ".join(unknown))
    failed = coverage.get("failed_gates") or []
    if failed:
        lines.append("  настоящий провал: %s" % ", ".join(failed))
    if (report.get("baseline") or {}).get("created"):
        lines.append("")
        lines.append(
            ">>> БАЗОВЫЙ ПРОГОН: снята база хвоста (%s) и снимок логов."
            % report["baseline"].get("value")
        )
        lines.append(
            ">>> Окно широкое (с прошлого слота 21:40) — суд по второму прогону, " "после волн."
        )
    lines.append("")
    lines.append("--- подробности ---")
    budget = report.get("budget")
    if budget:
        lines.extend(budget_lines(budget))
        worker_logs = ((report.get("coverage") or {}).get("sources") or {}).get("worker_logs") or {}
        if worker_logs and not worker_logs.get("usable", True):
            lines.append(
                "  ⚠ бюджет не измерен: %s — числа бюджета не показательны"
                % (worker_logs.get("reason") or "журнал воркеров не покрывает ночь")
            )
    slots = report.get("slots") or []
    if slots:
        covered = (((report.get("coverage") or {}).get("sources") or {}).get("wave_log") or {}).get(
            "slots"
        ) or {}

        def _slot_state(slot: Dict[str, Any]) -> str:
            name = str(slot.get("name"))
            if covered and not covered.get(name, True):
                return "НЕЧЕМ СУДИТЬ"
            return "ок" if slot.get("ok") else "НЕ ВЫПОЛНЕН"

        lines.append(
            "слоты волн: "
            + ", ".join("%s %s" % (slot["name"], _slot_state(slot)) for slot in slots)
        )
    digest_db = report.get("digest_db") or {}
    if digest_db:
        publications = digest_db.get("publications")
        lines.append(
            "сборники сводки по журналу публикаций: регионов=%d%s"
            % (
                digest_db.get("regions", 0),
                (
                    ", публикаций=%d" % publications
                    if publications is not None
                    else " (число публикаций неизвестно)"
                ),
            )
        )
        if digest_db.get("source"):
            lines.append("источник журнала публикаций: %s" % digest_db["source"])
    lines.append(
        "отброшено: волна=%d сводка=%d прочее=%d"
        % (
            report["logs"]["revoked_by_class"]["wave"],
            report["logs"]["revoked_by_class"]["digest"],
            report["logs"]["revoked_by_class"]["other"],
        )
    )
    other = report["logs"]["revoked_other_tasks"]
    if other:
        lines.append(
            "прочее по задачам: "
            + ", ".join("%s=%d" % (task, count) for task, count in other.most_common(5))
        )
    if report["logs"]["digest_fanout_regions"] is not None:
        lines.append(
            "веер сводки: регионов=%d, опубликовано=%d, регионов в логе=%d"
            % (
                report["logs"]["digest_fanout_regions"],
                report["logs"]["digest_published"],
                report["logs"]["digest_regions_seen"],
            )
        )
    else:
        lines.append("веер сводки: строки нет — слот 21:40 не разложил регионы")
    redis_stats = report.get("redis") or {}
    if redis_stats:
        lines.append(
            "unacked: %d (волн/сводки: %d) | очереди: %s"
            % (
                redis_stats.get("unacked", -1),
                redis_stats.get("publication", 0),
                ", ".join(
                    "%s=%d" % (name, count)
                    for name, count in sorted((redis_stats.get("queues") or {}).items())
                ),
            )
        )
        composition = redis_stats.get("unacked_by_task") or {}
        if composition:
            lines.append(
                "хвост по задачам: "
                + ", ".join("%s=%d" % (task, count) for task, count in composition.items())
            )
    paid = report["paid"]
    lines.append(
        "платные вызовы: %d (по меткам: %s)"
        % (
            paid["paid_total"],
            ", ".join(f"{k}={v}" for k, v in paid["deepseek_by_label"].items()) or "—",
        )
    )
    engine = report.get("engine_discovery") or {}
    if engine:
        lines.append(
            "движок, метка discovery: успешно=%d отказов=%d %s"
            % (
                engine.get("ok", 0),
                engine.get("failed", 0),
                (
                    (
                        "причины: "
                        + ", ".join(f"{k}={v}" for k, v in engine.get("reasons", {}).items())
                    )
                    if engine.get("reasons")
                    else ""
                ),
            )
        )
    memory = report.get("memory_free_mb")
    if memory is not None:
        lines.append(
            "память свободно: %d МБ%s"
            % (
                memory,
                " (мало!)" if memory < report["thresholds"]["min_free_mb"] else "",
            )
        )
    if report["logs"]["p253_samples"]:
        lines.append("--- образцы диагностики P253 ---")
        for sample in report["logs"]["p253_samples"]:
            lines.append("  %s" % sample)
    if report["logs"]["revoked_samples"]:
        lines.append("--- образцы отбрасываний ---")
        for sample in report["logs"]["revoked_samples"]:
            lines.append("  %s" % sample)
    lines.append("")
    lines.append("ИТОГ: %s" % ("ГОДЕН" if report["verdict"] == "pass" else report["verdict"]))
    return "\n".join(lines)


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Срез боевой ночи локального стенда по критериям приёмки P253."
    )
    parser.add_argument(
        "--since",
        default="",
        help="начало окна (МСК); по умолчанию — слот сводки 21:40 текущей ночи",
    )
    parser.add_argument("--until", default="", help="конец окна (МСК), по умолчанию — сейчас")
    parser.add_argument("--logs", default=str(REPO_ROOT / "logs"), help="каталог логов")
    parser.add_argument(
        "--expect-waves",
        type=int,
        default=len(EVENING_WAVE_SLOTS),
        help="сколько вечерних слотов волн ждём (по умолчанию — все по расписанию)",
    )
    parser.add_argument(
        "--expect-regions", type=int, default=84, help="сколько сборников сводки ждём"
    )
    parser.add_argument(
        "--min-free-mb",
        type=int,
        default=1000,
        help="ниже этого — предупреждение о памяти",
    )
    parser.add_argument("--no-redis", action="store_true", help="не опрашивать Redis")
    parser.add_argument("--no-snapshot", action="store_true", help="не снимать снимок логов")
    parser.add_argument("--no-db", action="store_true", help="не спрашивать журнал публикаций")
    parser.add_argument(
        "--baseline",
        default="",
        help="файл базы хвоста unacked (по умолчанию logs/night_cut_baseline.json)",
    )
    parser.add_argument("--out", default="", help="куда положить JSON-отчёт")
    parser.add_argument(
        "--mode",
        default="auto",
        choices=["auto", "prepare", "active", "verdict", "day"],
        help=(
            "режим окна; auto — по часам. Значение в обход часов нужно, чтобы "
            "пересчитать вердикт за прошлую ночь (восстановление пропущенной)"
        ),
    )
    parser.add_argument(
        "--digest-regions",
        type=int,
        default=-1,
        help=(
            "число регионов со сборником сводки — вручную (например, из дампа "
            "базы, когда живая база недоступна); -1 — считать по базе"
        ),
    )
    parser.add_argument(
        "--digest-source",
        default="",
        help="откуда взят --digest-regions (пишется в отчёт: источник данных)",
    )
    parser.add_argument(
        "--slots",
        type=int,
        default=DEFAULT_SLOTS,
        help="сколько мест публикации у волнового юнита (по умолчанию — %d)" % DEFAULT_SLOTS,
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    load_env_files()

    now = datetime.now(MSK)
    window = night_window(now)
    if args.since:
        since = parse_iso_moment(args.since)
        night = since.strftime("%Y-%m-%d")
        mode = "verdict" if now >= window["ready_at"] else "active"
    else:
        since = window["start"]
        night = window["night"]
        mode = window["mode"]
    if args.mode and args.mode != "auto":
        mode = args.mode
    until = parse_iso_moment(args.until) if args.until else min(now, window["end"])
    # Ручной счёт сборников — когда живая база недоступна (например, вердикт
    # за прошлую ночь восстанавливают из дампа). Отчёт обязан сказать, откуда
    # взято число, поэтому источник передаётся отдельным флагом.
    digest_override = args.digest_regions if args.digest_regions >= 0 else None
    # Окно ночи ещё не наступило (вердикт запросили заранее): данных нет и
    # быть не может — это «нечем судить», а не провал.
    window_reached = until is None or until <= now

    logs_dir = Path(args.logs)
    baseline_path = Path(args.baseline) if args.baseline else logs_dir / "night_cut_baseline.json"
    baseline = load_baseline(baseline_path, night, since)
    found: List[Path] = []
    for name in WORKER_LOGS:
        candidate = logs_dir / name
        if candidate.exists():
            found.append(candidate)

    report: Dict[str, Any] = {
        "generated_at": now.isoformat(),
        "night": night,
        "mode": mode,
        "ready_at": window["ready_at"].isoformat(),
        "window": {
            "since": since.isoformat(),
            "until": until.isoformat() if until else None,
            "logs": [str(path) for path in found],
        },
        "thresholds": {
            "expect_waves": args.expect_waves,
            "expect_regions": args.expect_regions,
            "min_free_mb": args.min_free_mb,
        },
    }

    if not found:
        report["logs"] = scan_lines([])
        report["redis"] = {}
        report["paid"] = {
            "by_engine": {},
            "deepseek_by_label": {},
            "paid_total": 0,
            "failures": {},
        }
        report["engine_discovery"] = {}
        report["memory_free_mb"] = memory_free_mb()
        report["slots"] = []
        coverage = build_coverage(
            spans=[],
            expected_logs=WORKER_LOGS,
            since=since,
            until=until,
            slots=[],
            digest_db=None,
            digest_source=args.digest_source if digest_override is not None else "",
            baseline=baseline,
            redis_stats={},
            neural_journal_exists=(logs_dir / "neural_usage.jsonl").exists(),
            neural_journal_since=journal_first_moment(logs_dir / "neural_usage.jsonl"),
            window_reached=window_reached,
        )
        report["gates"] = build_gates(
            report["logs"],
            report["redis"],
            report["paid"],
            expect_waves=args.expect_waves,
            expect_regions=args.expect_regions,
            digest_regions=digest_override,
            coverage=coverage,
            digest_source=args.digest_source,
        )
        report["coverage"] = coverage_summary(coverage, report["gates"])
        report["verdict"] = decide_verdict(report)
        print(render(report))
        return verdict_exit_code(report["verdict"])
    # Снимок логов — до разбора: рестарт юнита обнулит их (P257), а доказательства
    # ночи нужны после рестарта.
    snapshot_dir: Optional[Path] = None
    if not args.no_snapshot:
        stamp = now.strftime("%Y%m%d-%H%M%S")
        snapshot_dir = logs_dir / ("night_cut_" + stamp)
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        for path in found:
            try:
                shutil.copy2(path, snapshot_dir / path.name)
            except OSError:
                pass
        report["window"]["snapshot"] = str(snapshot_dir)

    lines: List[str] = []
    spans: List[Dict[str, Any]] = []
    file_lines: Dict[str, List[str]] = {}
    for path in found:
        rows = path.read_text(encoding="utf-8", errors="replace").splitlines()
        file_lines[path.name] = rows
        spans.append(log_span(path.name, rows))
        lines.extend(rows)
    report["logs"] = scan_lines(lines, since=since, until=until)
    # Бюджет считаем по логу **волнового** юнита: только он держит места
    # публикации. Общий воркер обслуживает очередь `celery`, и его задачи в
    # бюджет публикации не входят — иначе в спрос попадает чужое.
    publishing_logs = [path for path in found if "wave" in path.name] or found
    publishing_lines: List[str] = []
    for path in publishing_logs:
        publishing_lines.extend(file_lines.get(path.name, []))
    report["budget"] = slot_budget(
        scan_lines(publishing_lines, since=since, until=until),
        since,
        until,
        slots=int(args.slots),
        # Ёмкость — от ВСЕЙ ночи (21:40→05:00), а не от прошедшей части окна:
        # вердикт, снятый в 23:53, иначе выглядел бы переполненным на 107 %
        # при фактических 32 % (дефект найден на живой ночи 29.11).
        night_window=night_bounds(since),
    )
    report["budget"]["source"] = [path.name for path in publishing_logs]
    report["slots"] = wave_slot_status(
        report["logs"]["succeeded_moments"],
        since,
        received_moments=report["logs"].get("received_moments"),
        succeeded_events=report["logs"].get("succeeded_events"),
    )

    redis_stats: Dict[str, Any] = {}
    if not args.no_redis:
        try:
            redis_stats = redis_snapshot(broker_url())
        except Exception as exc:  # noqa: BLE001 — отчёт без redis хуже, но не пустой
            redis_stats = {"error": "%s: %s" % (type(exc).__name__, exc)}
    report["redis"] = redis_stats
    if "unacked_by_task" in redis_stats:
        # Гейт «в хвосте нет волн/сводки» считает **задачи этой ночи** (сводка,
        # мамы вечерних волн и их региональные задачи). Дневные волны и лента
        # хаба в хвосте лежат весь день и к ночи отношения не имеют — иначе
        # критерий краснеет ещё до слота сводки (живой замер 29.11).
        redis_stats["publication"] = int(redis_stats.get("night_publication") or 0)

    # База хвоста: без неё гейт «в хвосте нет волн/сводки» не судим (хвост
    # прошлой ночи лежит часами). База пишется один раз — в окне подготовки,
    # до слота сводки; переписывать её позже нельзя, иначе сравнение теряет
    # смысл: в хвосте уже будут задачи этой ночи.
    baseline_created = False
    if baseline is None and mode == "prepare" and "unacked" in redis_stats:
        save_baseline(
            baseline_path,
            night,
            int(redis_stats["unacked"]),
            int(redis_stats.get("publication", 0)),
            now,
        )
        baseline_created = True
        baseline = {
            "night": night,
            "ts": now.isoformat(),
            "unacked": int(redis_stats["unacked"]),
            "publication": int(redis_stats.get("publication", 0)),
        }
    report["baseline"] = {
        "path": str(baseline_path),
        "night": night,
        "created": baseline_created,
        "value": (baseline or {}).get("publication"),
        "unacked_total": (baseline or {}).get("unacked"),
        "ts": (baseline or {}).get("ts"),
    }

    neural_rows = journal_rows(logs_dir / "neural_usage.jsonl", since=since, until=until)
    report["paid"] = paid_calls(neural_rows)

    minimax_rows = journal_rows(logs_dir / "minimax_usage.jsonl", since=since, until=until)
    report["engine_discovery"] = engine_calls(minimax_rows, label="discovery")
    report["memory_free_mb"] = memory_free_mb()

    digest_db: Optional[Dict[str, Any]] = None
    digest_db_reason = ""
    if not args.no_db and digest_override is None:
        digest_db, digest_db_reason = digest_publications_db(since, until)
    report["digest_db"] = digest_db or {}
    if digest_db_reason:
        report["digest_db_reason"] = digest_db_reason
    if digest_override is not None:
        report["digest_db"] = {
            "regions": digest_override,
            "publications": None,
            "source": args.digest_source,
        }

    coverage = build_coverage(
        spans=spans,
        expected_logs=WORKER_LOGS,
        since=since,
        until=until,
        slots=report["slots"],
        digest_db=digest_db,
        digest_source=args.digest_source if digest_override is not None else "",
        digest_db_reason=digest_db_reason,
        baseline=baseline,
        redis_stats=redis_stats,
        neural_journal_exists=(logs_dir / "neural_usage.jsonl").exists(),
        neural_journal_since=journal_first_moment(logs_dir / "neural_usage.jsonl"),
        window_reached=window_reached,
    )
    report["gates"] = build_gates(
        report["logs"],
        report["redis"],
        report["paid"],
        expect_waves=args.expect_waves,
        expect_regions=args.expect_regions,
        baseline=baseline if not baseline_created else None,
        slots=report["slots"],
        digest_regions=(
            digest_override if digest_override is not None else (digest_db or {}).get("regions")
        ),
        coverage=coverage,
        digest_source=args.digest_source,
    )
    report["coverage"] = coverage_summary(coverage, report["gates"])
    report["verdict"] = decide_verdict(report)

    out_path = (
        Path(args.out) if args.out else ((snapshot_dir / "report.json") if snapshot_dir else None)
    )
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        report["report_path"] = str(out_path)

    print(render(report))
    return verdict_exit_code(report["verdict"])


if __name__ == "__main__":
    raise SystemExit(main())
