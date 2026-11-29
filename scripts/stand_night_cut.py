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

Код возврата: **0** — все гейты зелёные, **1** — есть провалы, **2** — данных не
хватило, чтобы судить (логов нет или окно пустое).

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
    {"publish_daily_digest", "publish_daily_digest_fanout", "publish_daily_digest_region"}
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
    r"Task (?P<task>tasks\.[A-Za-z0-9_.]+)\[[^\]]+\] succeeded(?: in (?P<dur>[0-9.]+)s)?"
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

        succeeded = _SUCCEEDED_RE.search(raw)
        if succeeded:
            task = succeeded.group("task")
            leaf = task.rsplit(".", 1)[-1]
            out["succeeded_by_task"][task] += 1
            if ts is not None:
                out["succeeded_moments"].append((leaf, ts))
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
) -> Optional[Dict[str, Any]]:
    """Сколько регионов получили сборник сводки — по журналу публикаций.

    Логи воркеров обнуляются на рестарте юнита (P257), а журнал публикаций —
    нет. Поэтому число сборников берём из базы: рестарт посреди ночи не должен
    превращать зелёную ночь в красную только потому, что лог потерялся.

    ``published_at`` в базе — UTC без зоны; окно приводим туда же.
    """
    try:
        from sqlalchemy import text

        from database.connection import get_db_session_context
    except Exception:  # noqa: BLE001 — без базы отчёт не хуже, просто беднее
        return None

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
        return asyncio.run(_query())
    except Exception:  # noqa: BLE001 — база недоступна, суд продолжим по логам
        return None


def wave_slot_status(
    succeeded_moments: Iterable[Tuple[str, datetime]],
    night_start: datetime,
) -> List[Dict[str, Any]]:
    """Выполнены ли вечерние слоты волн (22:00 / 22:20 / 22:50).

    Слот считается выполненным, если задача слотa отработала успешно в
    окне ``[слот, слот + 10 мин]``. Проверка по слотам, а не «сколько всего
    волн успело»: счёт «3 волны» зависел от того, когда именно завершилась
    волна новостей 20:40, и потому краснел на здоровой ночи.
    """
    statuses: List[Dict[str, Any]] = []
    for name, (hour, minute), task in EVENING_WAVE_SLOTS:
        slot = night_start.replace(hour=hour, minute=minute, second=0, microsecond=0)
        limit = slot + SLOT_WINDOW
        ok = any(
            leaf == task and slot <= moment < limit
            for leaf, moment in succeeded_moments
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
) -> List[Dict[str, Any]]:
    """Гейты приёмки — те, что в будильнике, но с разделением классов."""
    revoked = log_stats.get("revoked_by_class") or {"wave": 0, "digest": 0, "other": 0}
    diagnostics = int(log_stats.get("p253_diagnostics") or 0)
    slots = slots or []
    slots_done = sum(1 for slot in slots if slot.get("ok"))
    published_log = int(log_stats.get("digest_published") or 0)
    # Сборники сводки считаем по журналу публикаций: он переживает обнуление
    # логов на рестарте (P257). Лог — только сверка.
    published = published_log if digest_regions is None else int(digest_regions)
    publication = int(redis_stats.get("publication", 0))
    base_publication = (baseline or {}).get("publication")
    if base_publication is None:
        unacked_gate = {
            "id": "unacked",
            "title": "в хвосте нет волн/сводки",
            "value": publication,
            "expect": 0,
            "ok": False,
            "judged": False,
            "note": (
                "база не записана в этом окне: запустите скрипт ДО волн, "
                "чтобы он записал базу, и судите по второму прогону"
            ),
        }
    else:
        unacked_gate = {
            "id": "unacked",
            "title": "в хвосте нет волн/сводки",
            "value": publication,
            "expect": int(base_publication),
            "ok": publication <= int(base_publication),
            "judged": True,
            "note": "не вырос относительно базы, записанной до волн",
        }
    return [
        {
            "id": "p253",
            "title": "диагностика общего event-loop",
            "value": diagnostics,
            "expect": 0,
            "ok": diagnostics == 0,
            "judged": True,
            "note": "коллизии P253 в логах воркеров",
        },
        {
            "id": "revoked_publication",
            "title": "отброшены волны или сводка",
            "value": revoked["wave"] + revoked["digest"],
            "expect": 0,
            "ok": (revoked["wave"] + revoked["digest"]) == 0,
            "judged": True,
            "note": (
                "потеря публикации; отбрасывание копий периодики (ad_reposts, "
                "broadcasts) считается отдельно и гейтом не является"
            ),
        },
        {
            "id": "waves",
            "title": "вечерние волны выполнены",
            "value": slots_done,
            "expect": expect_waves,
            "ok": slots_done >= expect_waves,
            "judged": True,
            "note": "слоты по расписанию: %s"
            % ", ".join(
                "%s%s" % (slot["name"], "" if slot.get("ok") else " — НЕ ВЫПОЛНЕН")
                for slot in slots
            ),
        },
        {
            "id": "digest",
            "title": "сборники сводки опубликованы",
            "value": published,
            "expect": expect_regions,
            "ok": published >= expect_regions,
            "judged": True,
            "note": (
                "регионов со сборником по журналу публикаций (в логе — %d); "
                "журнал переживает обнуление логов" % published_log
            ),
        },
        unacked_gate,
        {
            "id": "paid",
            "title": "платных вызовов DeepSeek",
            "value": paid["paid_total"],
            "expect": 0,
            "ok": paid["paid_total"] == 0,
            "judged": True,
            "note": "окно ночи; движок должен отвечать сам",
        },
    ]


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
        mark = "OK " if gate["ok"] else "ПРОВАЛ"
        lines.append(
            "  [%s] %-38s %s (ожидалось %s) — %s"
            % (mark, gate["title"], gate["value"], gate["expect"], gate["note"])
        )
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
    slots = report.get("slots") or []
    if slots:
        lines.append(
            "слоты волн: "
            + ", ".join(
                "%s %s" % (slot["name"], "ок" if slot.get("ok") else "НЕ ВЫПОЛНЕН")
                for slot in slots
            )
        )
    digest_db = report.get("digest_db") or {}
    if digest_db:
        lines.append(
            "сборники сводки по журналу публикаций: регионов=%d, публикаций=%d"
            % (digest_db.get("regions", 0), digest_db.get("publications", 0))
        )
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
            % (memory, " (мало!)" if memory < report["thresholds"]["min_free_mb"] else "")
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
        "--min-free-mb", type=int, default=1000, help="ниже этого — предупреждение о памяти"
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
    until = parse_iso_moment(args.until) if args.until else min(now, window["end"])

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
        report["paid"] = {"by_engine": {}, "deepseek_by_label": {}, "paid_total": 0, "failures": {}}
        report["engine_discovery"] = {}
        report["memory_free_mb"] = memory_free_mb()
        report["slots"] = []
        report["gates"] = build_gates(
            report["logs"],
            report["redis"],
            report["paid"],
            expect_waves=args.expect_waves,
            expect_regions=args.expect_regions,
        )
        report["verdict"] = "нет данных (логи воркеров не найдены)"
        print(render(report))
        return 2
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
    for path in found:
        lines.extend(path.read_text(encoding="utf-8", errors="replace").splitlines())
    report["logs"] = scan_lines(lines, since=since, until=until)
    # Бюджет считаем по логу **волнового** юнита: только он держит места
    # публикации. Общий воркер обслуживает очередь `celery`, и его задачи в
    # бюджет публикации не входят — иначе в спрос попадает чужое.
    publishing_logs = [path for path in found if "wave" in path.name] or found
    publishing_lines: List[str] = []
    for path in publishing_logs:
        publishing_lines.extend(path.read_text(encoding="utf-8", errors="replace").splitlines())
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
    report["slots"] = wave_slot_status(report["logs"]["succeeded_moments"], since)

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
    if not args.no_db:
        digest_db = digest_publications_db(since, until)
    report["digest_db"] = digest_db or {}

    report["gates"] = build_gates(
        report["logs"],
        report["redis"],
        report["paid"],
        expect_waves=args.expect_waves,
        expect_regions=args.expect_regions,
        baseline=baseline if not baseline_created else None,
        slots=report["slots"],
        digest_regions=(digest_db or {}).get("regions"),
    )
    failed = [gate for gate in report["gates"] if not gate["ok"]]
    unjudged = [gate for gate in report["gates"] if not gate.get("judged", True)]
    if mode == "prepare":
        report["verdict"] = "базовый прогон: ночь %s начнётся в 21:40 — суд после %s" % (
            night,
            window["ready_at"].strftime("%H:%M"),
        )
    elif mode == "active":
        report["verdict"] = (
            "ночь не закончена: последняя волна разводит регионы до %s — суд позже"
            % window["ready_at"].strftime("%H:%M")
        )
    elif report["logs"]["lines_in_window"] == 0:
        first = report["logs"].get("first_ts")
        coverage = (
            "логи с %s — ночь не покрыта (рестарт обнулил их, P257)" % first.strftime("%d.%m %H:%M")
            if first
            else "логи воркеров пусты"
        )
        report["verdict"] = "нет данных: %s" % coverage
    elif baseline is None:
        report["verdict"] = (
            "базы хвоста нет (прогон в окне 19:40–21:40 не состоялся) — "
            "гейт по хвосту не судится"
        )
    elif unjudged:
        report["verdict"] = (
            "база хвоста записана (волн/сводки: %d, всего сообщений: %d) — суд по "
            "второму прогону, после волн"
            % (
                report["baseline"].get("value") or 0,
                report["baseline"].get("unacked_total") or 0,
            )
        )
    elif failed:
        report["verdict"] = "провалы: " + ", ".join(gate["id"] for gate in failed)
    else:
        report["verdict"] = "pass"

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
    if report["verdict"] == "pass":
        return 0
    if report["verdict"].startswith("нет данных"):
        return 2
    if report["verdict"].startswith(("базовый прогон", "ночь не закончена")):
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
