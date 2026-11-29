"""Срез боевой ночи стенда (`scripts/stand_night_cut.py`).

Скрипт сводит критерии приёмки P253 к одному вердикту; здесь — проверка разбора:
окно, разделение двух классов отбрасывания, счёт волн и сводки, платные вызовы.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import stand_night_cut as snc  # noqa: E402

MSK = timezone(timedelta(hours=3))


def _line(ts: str, text: str) -> str:
    return "[%s: INFO/MainProcess] %s" % (ts, text)


def test_parse_ts_reads_celery_timestamp() -> None:
    moment = snc.parse_ts("[2026-11-27 08:08:14,146: INFO/MainProcess] Task ... succeeded")
    assert moment == datetime(2026, 11, 27, 8, 8, 14, 146000, tzinfo=MSK)


def test_parse_ts_none_for_foreign_line() -> None:
    assert snc.parse_ts("wave@PC79 ready.") is None


def test_classify_task_splits_classes() -> None:
    assert snc.classify_task("tasks.parsing_scheduler_tasks.run_all_regions_theme") == "wave"
    assert snc.classify_task("tasks.parsing_scheduler_tasks.parse_and_publish_theme") == "wave"
    assert snc.classify_task("tasks.digest_tasks.publish_daily_digest_region") == "digest"
    assert snc.classify_task("tasks.celery_app.dispatch_ad_reposts") == "other"
    assert snc.classify_task("tasks.broadcast_tasks.dispatch_broadcasts") == "other"


def test_scan_lines_counts_p253_signature() -> None:
    lines = [
        _line(
            "2026-11-27 08:00:00,000",
            "run_coro: общий event-loop занят другим потоком "
            "(holder_thread=Timer-1 holder_stack=...)",
        ),
        _line("2026-11-27 08:00:01,000", "This event loop is already running"),
    ]
    stats = snc.scan_lines(lines)
    assert stats["p253_diagnostics"] == 2
    assert stats["p253_samples"]


def test_revoked_periodic_copy_is_not_a_publication_loss() -> None:
    """Копия периодической задачи, вытесненная свежей, — не потеря публикации.

    Регрессия на формулировку критерия: «0 “Discarding revoked task”» без
    разделения классов даёт ложную тревогу (на стенде такие отбрасывания
    приходят от ``dispatch_ad_reposts``/``dispatch_broadcasts`` штатно).
    """
    lines = [
        _line(
            "2026-11-27 08:08:14,146",
            "Discarding revoked task: tasks.celery_app.dispatch_ad_reposts[d9466db3]",
        ),
        _line(
            "2026-11-27 08:08:16,195",
            "Discarding revoked task: tasks.broadcast_tasks.dispatch_broadcasts[9ed1613b]",
        ),
    ]
    stats = snc.scan_lines(lines)
    assert stats["revoked_by_class"]["other"] == 2
    assert stats["revoked_by_class"]["wave"] == 0
    assert stats["revoked_by_class"]["digest"] == 0


def test_revoked_wave_task_is_a_publication_loss() -> None:
    lines = [
        _line(
            "2026-11-27 22:20:04,000",
            "Discarding revoked task: tasks.parsing_scheduler_tasks.run_all_regions_theme[abc]",
        ),
        _line(
            "2026-11-27 23:00:00,000",
            "Discarding revoked task: tasks.digest_tasks.publish_daily_digest_region[def]",
        ),
    ]
    stats = snc.scan_lines(lines)
    assert stats["revoked_by_class"]["wave"] == 1
    assert stats["revoked_by_class"]["digest"] == 1


def test_scan_lines_counts_waves_and_digest_publications() -> None:
    lines = [
        _line(
            "2026-11-27 21:40:00,000", "daily digest: веер — регионов=84, окно разведения=3000 с"
        ),
        _line(
            "2026-11-27 22:00:00,000",
            "daily digest: регион=malmyzh опубликовано=True пунктов=12 знаков=900",
        ),
        _line(
            "2026-11-27 22:01:00,000",
            "daily digest: регион=kiymy опубликовано=True пунктов=8 знаков=700",
        ),
        _line(
            "2026-11-27 22:00:05,000",
            "Task tasks.parsing_scheduler_tasks.run_all_regions_theme[aaa] succeeded in 12.0s: {}",
        ),
    ]
    stats = snc.scan_lines(lines)
    assert stats["digest_fanout_regions"] == 84
    assert stats["digest_published"] == 2
    assert stats["waves_succeeded"] == 1


def test_scan_lines_respects_window() -> None:
    lines = [
        _line("2026-11-27 20:00:00,000", "daily digest: регион=old опубликовано=True"),
        _line("2026-11-27 22:00:00,000", "daily digest: регион=new опубликовано=True"),
    ]
    since = datetime(2026, 11, 27, 21, 40, tzinfo=MSK)
    stats = snc.scan_lines(lines, since=since)
    assert stats["digest_published"] == 1
    assert stats["lines_total"] == 2
    assert stats["lines_in_window"] == 1


def test_default_since_is_last_digest_slot() -> None:
    # 08:50 МСК — слот 21:40 ещё не наступил, окно берётся за вчера.
    morning = datetime(2026, 11, 27, 8, 50, tzinfo=MSK)
    assert snc.default_since(morning) == datetime(2026, 11, 26, 21, 40, tzinfo=MSK)
    # 23:30 МСК — слот сегодняшний.
    evening = datetime(2026, 11, 27, 23, 30, tzinfo=MSK)
    assert snc.default_since(evening) == datetime(2026, 11, 27, 21, 40, tzinfo=MSK)


def test_paid_calls_counts_deepseek_by_label() -> None:
    rows = [
        {"ts": "2026-11-27T00:10:00+00:00", "engine": "deepseek", "label": "headless", "ok": True},
        {"ts": "2026-11-27T00:20:00+00:00", "engine": "deepseek", "label": "headless", "ok": True},
        {"ts": "2026-11-27T00:30:00+00:00", "engine": "minimax", "label": "headless", "ok": True},
        {
            "ts": "2026-11-27T00:40:00+00:00",
            "engine": "minimax",
            "label": "headless",
            "ok": False,
            "reason": "engine_failed",
        },
    ]
    paid = snc.paid_calls(rows)
    assert paid["paid_total"] == 2
    assert paid["deepseek_by_label"] == {"headless": 2}
    assert paid["failures"] == {"engine_failed": 1}


def test_engine_calls_counts_failures_by_reason() -> None:
    rows = [
        {"engine": "minimax", "label": "discovery", "ok": True},
        {"engine": "minimax", "label": "discovery", "ok": False, "reason": "exec_failed"},
        {"engine": "minimax", "label": "headless", "ok": True},
    ]
    stats = snc.engine_calls(rows, label="discovery")
    assert stats["ok"] == 1
    assert stats["failed"] == 1
    assert stats["reasons"] == {"exec_failed": 1}


def test_build_gates_split_revocation_classes() -> None:
    log_stats = {
        "p253_diagnostics": 0,
        "revoked_by_class": {"wave": 0, "digest": 0, "other": 2},
    }
    redis_stats = {"unacked": 13, "publication": 10}
    paid = {"paid_total": 0}
    gates = snc.build_gates(
        log_stats,
        redis_stats,
        paid,
        expect_waves=3,
        expect_regions=84,
        baseline={
            "ts": "2026-11-27T21:30:00+03:00",
            "unacked": 13,
            "publication": 10,
        },
    )
    by_id = {gate["id"]: gate for gate in gates}
    assert by_id["revoked_publication"]["ok"] is True
    assert by_id["revoked_publication"]["value"] == 0
    assert by_id["waves"]["ok"] is False
    assert by_id["digest"]["ok"] is False


def test_build_gates_unacked_without_base_is_not_judged() -> None:
    """Без базы гейт по хвосту не судится: хвост прошлой ночи лежит часами."""
    gates = snc.build_gates(
        {"revoked_by_class": {}},
        {"unacked": 13, "publication": 10},
        {"paid_total": 0},
        expect_waves=3,
        expect_regions=84,
    )
    unacked = {gate["id"]: gate for gate in gates}["unacked"]
    assert unacked["judged"] is False
    assert unacked["ok"] is False


def test_build_gates_unacked_growth_fails_against_base() -> None:
    gates = snc.build_gates(
        {"revoked_by_class": {}},
        {"unacked": 16, "publication": 4},
        {"paid_total": 0},
        expect_waves=3,
        expect_regions=84,
        baseline={
            "ts": "2026-11-27T21:30:00+03:00",
            "unacked": 13,
            "publication": 3,
        },
    )
    unacked = {gate["id"]: gate for gate in gates}["unacked"]
    assert unacked["judged"] is True
    assert unacked["ok"] is False
    assert unacked["expect"] == 3


def test_publication_tasks_count_ignores_periodic_tail() -> None:
    """Гейт по хвосту считает только волны и сводку.

    Периодика в `unacked` живёт минутами (задача в работе) и колышет весь
    хвост: 27.11 он гулял 10 → 13 → 10 → 14 за час. Считать гейтом весь хвост —
    ловить чехарду.
    """
    composition = {
        "tasks.parsing_scheduler_tasks.parse_and_publish_theme": 6,
        "tasks.digest_tasks.publish_daily_digest_region": 4,
        "tasks.celery_app.dispatch_ad_reposts": 3,
        "tasks.broadcast_tasks.dispatch_broadcasts": 2,
        "tasks.celery_app.scan_suggested_ads": 1,
    }
    assert snc.publication_tasks_count(composition) == 10


def test_load_baseline_ignores_stale_file(tmp_path) -> None:
    path = tmp_path / "baseline.json"
    path.write_text(
        '{"night": "2026-11-27", "ts": "2026-11-20T21:30:00+03:00", '
        '"unacked": 5, "publication": 2, "definition": "night-own-v2"}',
        encoding="utf-8",
    )
    since = datetime(2026, 11, 27, 21, 40, tzinfo=MSK)
    assert snc.load_baseline(path, "2026-11-27", since) is None


def test_load_baseline_reads_fresh_file(tmp_path) -> None:
    path = tmp_path / "baseline.json"
    path.write_text(
        '{"night": "2026-11-27", "ts": "2026-11-27T21:30:00+03:00", '
        '"unacked": 13, "publication": 10, "definition": "night-own-v2"}',
        encoding="utf-8",
    )
    since = datetime(2026, 11, 27, 21, 40, tzinfo=MSK)
    data = snc.load_baseline(path, "2026-11-27", since)
    assert data is not None
    assert data["unacked"] == 13
    assert data["publication"] == 10


def test_load_baseline_ignores_old_format(tmp_path) -> None:
    """База без счёта волн/сводки измеряла весь хвост — а он колышется."""
    path = tmp_path / "baseline.json"
    path.write_text('{"ts": "2026-11-27T21:30:00+03:00", "unacked": 13}', encoding="utf-8")
    since = datetime(2026, 11, 27, 21, 40, tzinfo=MSK)
    assert snc.load_baseline(path, "2026-11-27", since) is None


def test_load_baseline_ignores_another_night(tmp_path) -> None:
    """База вчерашней ночи — не база этой: хвост сравнивать не с чем."""
    path = tmp_path / "baseline.json"
    path.write_text(
        '{"night": "2026-11-26", "ts": "2026-11-26T21:30:00+03:00", '
        '"unacked": 13, "publication": 10, "definition": "night-own-v2"}',
        encoding="utf-8",
    )
    since = datetime(2026, 11, 27, 21, 40, tzinfo=MSK)
    assert snc.load_baseline(path, "2026-11-27", since) is None


def test_save_baseline_round_trip(tmp_path) -> None:
    """Записанная база читается обратно — своей ночью и только своей."""
    path = tmp_path / "baseline.json"
    now = datetime(2026, 11, 27, 20, 30, tzinfo=MSK)
    snc.save_baseline(path, "2026-11-27", 13, 10, now)
    since = datetime(2026, 11, 27, 21, 40, tzinfo=MSK)
    data = snc.load_baseline(path, "2026-11-27", since)
    assert data is not None
    assert data["unacked"] == 13
    assert data["publication"] == 10
    assert data["night"] == "2026-11-27"
    # Та же запись, но ночь другая — не берётся.
    assert snc.load_baseline(path, "2026-11-28", since) is None


def test_night_window_modes() -> None:
    """Режимы ночного окна: подготовка → идёт → суд → днём суд за прошлую ночь."""
    prepare = snc.night_window(datetime(2026, 11, 27, 21, 30, tzinfo=MSK))
    assert prepare["mode"] == "prepare"
    assert prepare["night"] == "2026-11-27"
    assert prepare["start"] == datetime(2026, 11, 27, 21, 40, tzinfo=MSK)

    active = snc.night_window(datetime(2026, 11, 27, 22, 10, tzinfo=MSK))
    assert active["mode"] == "active"
    assert active["night"] == "2026-11-27"

    verdict = snc.night_window(datetime(2026, 11, 27, 23, 55, tzinfo=MSK))
    assert verdict["mode"] == "verdict"
    assert verdict["night"] == "2026-11-27"
    assert verdict["ready_at"] == datetime(2026, 11, 27, 23, 50, tzinfo=MSK)

    after_midnight = snc.night_window(datetime(2026, 11, 28, 2, 0, tzinfo=MSK))
    assert after_midnight["mode"] == "verdict"
    assert after_midnight["night"] == "2026-11-27"

    daytime = snc.night_window(datetime(2026, 11, 28, 9, 0, tzinfo=MSK))
    assert daytime["mode"] == "day"
    assert daytime["night"] == "2026-11-27"


def test_night_window_ends_at_five() -> None:
    """Ночь кончается в 05:00 — утренний слот novost 06:40 в ночь не входит."""
    window = snc.night_window(datetime(2026, 11, 27, 23, 55, tzinfo=MSK))
    assert window["end"] == datetime(2026, 11, 28, 5, 0, tzinfo=MSK)


def test_wave_slot_status_checks_each_slot() -> None:
    """Слот считается выполненным по своей задаче в своём окне."""
    night_start = datetime(2026, 11, 27, 21, 40, tzinfo=MSK)
    lines = [
        _line(
            "2026-11-27 22:02:10,000",
            "Task tasks.parsing_scheduler_tasks.parse_and_publish_theme[aaa] succeeded in 1.2s: {}",
        ),
        _line(
            "2026-11-27 22:20:44,000",
            "Task tasks.parsing_scheduler_tasks.run_all_regions_theme[bbb] succeeded in 40s: {}",
        ),
    ]
    stats = snc.scan_lines(lines, since=night_start)
    slots = snc.wave_slot_status(stats["succeeded_moments"], night_start)
    by_name = {slot["name"]: slot for slot in slots}
    assert by_name["копир 22:00"]["ok"] is True
    assert by_name["admin 22:20"]["ok"] is True
    assert by_name["sport 22:50"]["ok"] is False


def test_wave_slot_status_ignores_success_outside_window() -> None:
    """Успех волны вне своего окна — не её слот: 22:50 не закрывает 22:20."""
    night_start = datetime(2026, 11, 27, 21, 40, tzinfo=MSK)
    lines = [
        _line(
            "2026-11-27 22:55:00,000",
            "Task tasks.parsing_scheduler_tasks.run_all_regions_theme[bbb] succeeded in 40s: {}",
        ),
    ]
    stats = snc.scan_lines(lines, since=night_start)
    slots = snc.wave_slot_status(stats["succeeded_moments"], night_start)
    by_name = {slot["name"]: slot for slot in slots}
    assert by_name["admin 22:20"]["ok"] is False
    assert by_name["sport 22:50"]["ok"] is True


def test_build_gates_count_slots_and_digest_from_db() -> None:
    """Гейт волн — по слотам, гейт сборников — по журналу публикаций."""
    gates = snc.build_gates(
        {"p253_diagnostics": 0, "revoked_by_class": {"wave": 0, "digest": 0, "other": 0}},
        {"unacked": 13, "publication": 10},
        {"paid_total": 0},
        expect_waves=3,
        expect_regions=84,
        baseline={"night": "2026-11-27", "ts": "2026-11-27T21:30:00+03:00", "publication": 10},
        slots=[
            {"name": "копир 22:00", "ok": True},
            {"name": "admin 22:20", "ok": True},
            {"name": "sport 22:50", "ok": False},
        ],
        digest_regions=84,
    )
    by_id = {gate["id"]: gate for gate in gates}
    assert by_id["waves"]["value"] == 2
    assert by_id["waves"]["ok"] is False
    assert by_id["digest"]["value"] == 84
    assert by_id["digest"]["ok"] is True
    assert by_id["unacked"]["ok"] is True


@pytest.mark.parametrize(
    "value,expected",
    [
        ("2026-11-27 21:40", datetime(2026, 11, 27, 21, 40, tzinfo=MSK)),
        ("2026-11-27T18:40:00+00:00", datetime(2026, 11, 27, 21, 40, tzinfo=MSK)),
    ],
)
def test_parse_iso_moment(value: str, expected: datetime) -> None:
    assert snc.parse_iso_moment(value) == expected


# --- Бюджет слотов ночи ------------------------------------------------------
#
# Гейты отвечают на вопрос «вышли ли волны», но не отвечают на вопрос «почему
# не вышли»: без счёта занятых слотов ночь красная по следствию, а решение
# (фото в сборнике, второй юнит, сдвиг слота) приходится угадывать.


def test_scan_lines_collects_slot_time_by_class() -> None:
    """Слот-время считается по классам: сводка и волны — разные статьи расхода."""
    lines = [
        _line(
            "2026-11-28 21:45:00,000",
            "Task tasks.digest_tasks.publish_daily_digest_region[aaa] succeeded in 438.0s: {}",
        ),
        _line(
            "2026-11-28 22:02:10,000",
            "Task tasks.parsing_scheduler_tasks.parse_and_publish_theme[bbb] "
            "succeeded in 30.0s: {}",
        ),
    ]
    stats = snc.scan_lines(lines)
    assert stats["duration_by_class"]["digest"]["sec"] == 438.0
    assert stats["duration_by_class"]["digest"]["max"] == 438.0
    assert stats["duration_by_class"]["wave"]["sec"] == 30.0
    assert stats["duration_by_class"]["wave"]["n"] == 1


def test_slot_budget_measures_demand_against_capacity() -> None:
    """Ёмкость ночи — это места публикации, умноженные на окно."""
    since = datetime(2026, 11, 28, 21, 40, tzinfo=MSK)
    until = datetime(2026, 11, 29, 5, 0, tzinfo=MSK)
    lines = [
        _line(
            "2026-11-28 21:45:00,000",
            "Task tasks.digest_tasks.publish_daily_digest_region[aaa] succeeded in 3600.0s: {}",
        )
    ]
    stats = snc.scan_lines(lines, since=since, until=until)
    budget = snc.slot_budget(stats, since, until, slots=2)
    assert budget["capacity_sec"] == 2 * 26400  # окно 21:40→05:00 = 7 ч 20 мин
    assert budget["demand_sec"] == 3600.0
    assert budget["load_pct"] < 100


def test_slot_budget_counts_lost_publications_into_demand() -> None:
    """Пропавшая по сроку задача тоже занимала бы слот.

    Регрессия на смысл замера: без этой добавки ночь 28.11→29.11 выглядела бы
    зелёной по загрузке (39 000 с из 52 800), хотя 227 волн истекли в очереди.
    """
    since = datetime(2026, 11, 28, 21, 40, tzinfo=MSK)
    until = datetime(2026, 11, 29, 5, 0, tzinfo=MSK)
    lines = [
        _line(
            "2026-11-28 22:02:00,000",
            "Task tasks.parsing_scheduler_tasks.parse_and_publish_theme[aaa] "
            "succeeded in 100.0s: {}",
        ),
        _line(
            "2026-11-28 22:30:00,000",
            "Discarding revoked task: tasks.parsing_scheduler_tasks.parse_and_publish_theme[bbb]",
        ),
    ]
    stats = snc.scan_lines(lines, since=since, until=until)
    budget = snc.slot_budget(stats, since, until, slots=2)
    wave = budget["classes"]["wave"]
    assert wave["succeeded"] == 1
    assert wave["lost"] == 1
    assert wave["lost_sec"] == 100.0
    assert budget["demand_sec"] == 200.0


def test_slot_budget_reports_how_many_publication_slots_are_needed() -> None:
    """Вопрос «сколько мест публикации нужно» — это и есть цена решения."""
    since = datetime(2026, 11, 28, 21, 40, tzinfo=MSK)
    until = datetime(2026, 11, 29, 5, 0, tzinfo=MSK)
    lines = [
        _line(
            "2026-11-28 21:45:00,000",
            "Task tasks.digest_tasks.publish_daily_digest_region[aaa] succeeded in %0.1fs: {}"
            % (2 * 26400),
        )
    ]
    stats = snc.scan_lines(lines, since=since, until=until)
    budget = snc.slot_budget(stats, since, until, slots=2)
    assert budget["load_pct"] == 100.0
    assert budget["needed_slots"] == 2


def test_slot_budget_reports_idle_tail_after_last_publication() -> None:
    """Простой хвоста — слоты свободны, а спрос уже не пришёл.

    Это и есть «воронка» ночи: волны истекли в очереди, а слоты стояли
    свободными после последней публикации.
    """
    since = datetime(2026, 11, 28, 21, 40, tzinfo=MSK)
    until = datetime(2026, 11, 29, 5, 0, tzinfo=MSK)
    lines = [
        _line(
            "2026-11-29 03:07:53,000",
            "Task tasks.digest_tasks.publish_daily_digest_region[aaa] succeeded in 400.0s: {}",
        ),
        _line(
            "2026-11-29 04:59:00,000",
            "Task tasks.celery_app.some_periodic[zzz] succeeded in 1.0s: {}",
        ),
    ]
    stats = snc.scan_lines(lines, since=since, until=until)
    budget = snc.slot_budget(stats, since, until, slots=2)
    # Простой считается от последней ПУБЛИКАЦИИ, а не от последней задачи:
    # периодика слот публикации не занимает.
    assert 6700 < budget["idle_tail_sec"] < 6800


def test_budget_lines_are_human_readable() -> None:
    """Отчёт читает человек, а не машина: в строках есть и роли, и числа."""
    since = datetime(2026, 11, 28, 21, 40, tzinfo=MSK)
    until = datetime(2026, 11, 29, 5, 0, tzinfo=MSK)
    lines = [
        _line(
            "2026-11-28 21:45:00,000",
            "Task tasks.digest_tasks.publish_daily_digest_region[aaa] succeeded in 3600.0s: {}",
        ),
    ]
    stats = snc.scan_lines(lines, since=since, until=until)
    budget = snc.slot_budget(stats, since, until, slots=2)
    text = "\n".join(snc.budget_lines(budget))
    assert "бюджет ночи" in text
    assert "digest" in text
    assert "место(а) публикации" in text


def test_slot_budget_capacity_is_the_whole_night_not_the_elapsed_part() -> None:
    """Ёмкость берётся от всей ночи, а спрос — от прошедшей её части.

    Регрессия на живой ночи 29.11 (вердикт снят в 23:53): при ёмкости,
    посчитанной по прошедшим 2,2 ч, ночь выглядела переполненной на 107 %
    при фактических 32 %. Ночь живёт 21:40→05:00 — сравнивать надо с ней.
    """
    since = datetime(2026, 11, 29, 21, 40, tzinfo=MSK)
    until = datetime(2026, 11, 29, 23, 53, tzinfo=MSK)
    night = (datetime(2026, 11, 29, 21, 40, tzinfo=MSK), datetime(2026, 11, 30, 5, 0, tzinfo=MSK))
    lines = [
        _line(
            "2026-11-29 22:00:00,000",
            "Task tasks.digest_tasks.publish_daily_digest_region[aaa] succeeded in 3000.0s: {}",
        ),
    ]
    stats = snc.scan_lines(lines, since=since, until=until)
    budget = snc.slot_budget(stats, since, until, slots=2, night_window=night)
    assert budget["night_sec"] == 26400
    assert budget["capacity_sec"] == 2 * 26400
    assert budget["measured_sec"] < budget["night_sec"]
    assert budget["load_pct"] == pytest.approx(100.0 * 3000.0 / (2 * 26400))
    # «Мест публикации нужно» — от полной ночи, а не от прошедшей части.
    assert budget["needed_slots"] == 1


def test_night_bounds_belongs_to_previous_evening_after_midnight() -> None:
    """Окно после полуночи принадлежит ночи предыдущего дня (21:40→05:00)."""
    start, end = snc.night_bounds(datetime(2026, 11, 30, 2, 30, tzinfo=MSK))
    assert start == datetime(2026, 11, 29, 21, 40, tzinfo=MSK)
    assert end == datetime(2026, 11, 30, 5, 0, tzinfo=MSK)
    start, end = snc.night_bounds(datetime(2026, 11, 29, 22, 10, tzinfo=MSK))
    assert start == datetime(2026, 11, 29, 21, 40, tzinfo=MSK)
    assert end == datetime(2026, 11, 30, 5, 0, tzinfo=MSK)


def test_region_spread_reads_env_not_hardcoded_default(monkeypatch) -> None:
    """Окно готовности суда — из env, а не из жёсткой копии дефолта.

    Регрессия на находку роли «эффективность и дублям»: с жёсткой копией
    смена ``CLASSIFIER_WAVE_REGION_SPREAD_SECONDS`` сдвигала окно суда, и срез
    выносил вердикт не по той ночи — молча.
    """
    monkeypatch.setenv("CLASSIFIER_WAVE_REGION_SPREAD_SECONDS", "600")
    assert snc._region_spread_seconds() == 600
    monkeypatch.setenv("CLASSIFIER_WAVE_REGION_SPREAD_SECONDS", "3000")
    assert snc._region_spread_seconds() == 3000


def test_lenta_task_is_recognised_by_arguments() -> None:
    """Лента хаба — тик волны `region_code="copy"`, `theme="setka"`.

    Живой замер 29.11: её задачи копятся в хвосте `unacked` весь день, и гейт
    «в хвосте нет волн/сводки» краснел ещё до слота сводки — то есть на ночи,
    которая даже не началась.
    """
    assert snc.is_lenda_task([], {"region_code": "copy", "theme": "setka"}) is True
    assert snc.is_lenda_task(["copy", "setka"], {}) is True
    assert snc.is_lenda_task(["oparino", "admin"], {}) is False
    assert snc.is_lenda_task([], {}) is False


def test_night_publication_counts_only_night_tasks() -> None:
    """В хвосте ночи — сводка и вечерние волны; дневные волны и лента — нет.

    Живой замер 29.11 19:41→20:14: хвост вырос с 33 до 62 задач **до слота
    сводки** — это были региональные задачи дневной волны `novost`. Считать
    их «хвостом ночи» нельзя: критерий краснеет на ночи, которая не началась.
    """
    digest = "tasks.digest_tasks.publish_daily_digest_region"
    wave = "tasks.parsing_scheduler_tasks.parse_and_publish_theme"
    assert snc.is_night_publication(digest, ["oparino"], {}) is True
    assert (
        snc.is_night_publication("tasks.parsing_scheduler_tasks.run_all_regions_theme", [], {})
        is True
    )
    assert snc.is_night_publication(wave, ["oparino", "admin"], {}) is True
    assert snc.is_night_publication(wave, ["oparino", "sport"], {}) is True
    assert snc.is_night_publication(wave, ["oparino", "novost"], {}) is False
    assert snc.is_night_publication(wave, [], {"region_code": "copy", "theme": "setka"}) is False
    assert snc.is_night_publication("tasks.celery_app.dispatch_ad_reposts", [], {}) is False


def test_publication_tasks_count_excludes_lenta() -> None:
    """В хвосте ночи считаются волны и сводка — без дневной очереди ленты."""
    composition = {"tasks.parsing_scheduler_tasks.parse_and_publish_theme": 33}
    assert snc.publication_tasks_count(composition) == 33
    assert snc.publication_tasks_count(composition, lenta=33) == 0
    assert snc.publication_tasks_count(composition, lenta=5) == 28


def test_baseline_of_old_definition_is_not_taken(tmp_path) -> None:
    """База, снятая по старому правилу, несопоставима — её переснимают."""
    path = tmp_path / "baseline.json"
    path.write_text(
        '{"night": "2026-11-29", "ts": "2026-11-29T19:41:00+03:00", '
        '"unacked": 33, "publication": 33}',
        encoding="utf-8",
    )
    since = datetime(2026, 11, 29, 21, 40, tzinfo=MSK)
    assert snc.load_baseline(path, "2026-11-29", since) is None
    snc.save_baseline(path, "2026-11-29", 58, 2, since)
    assert snc.load_baseline(path, "2026-11-29", since) is not None
