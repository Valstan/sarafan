"""Автозапуск ночного среза (`tasks/night_cut_tasks.py`).

Прибор ночного среза (`scripts/stand_night_cut.py`) снимал вердикт ночи
**вручную**: его не звал ни один процесс, в расписании beat его не было, в
планировщике Windows его тоже не было — все следы в `logs/night_cut_*`
остались от ручных запусков, а за две ночи подряд вердикта не оказалось вовсе.

Тесты ниже фиксируют именно это: прибор ходит по расписанию, отчёт кладётся
вне git, добивка не плодит дубли, а сама задача синхронная (асинхронный
вариант занимал бы общий event-loop юнита — P253).
"""

from __future__ import annotations

import importlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tasks.celery_app import app

MSK = timezone(timedelta(hours=3))
TASK_NAME = "tasks.night_cut_tasks.run_night_cut"


@pytest.fixture()
def night_cut(monkeypatch, tmp_path):
    """Модуль задачи с подменёнными путями (отчёты — во временный каталог)."""
    module = importlib.import_module("tasks.night_cut_tasks")
    monkeypatch.setattr(module, "REPORTS_DIR", tmp_path / "night_cut")
    return module


def test_task_is_registered_in_celery():
    """Задача зарегистрирована в приложении — иначе beat её не найдёт."""
    importlib.import_module("tasks.night_cut_tasks")
    assert TASK_NAME in app.tasks


def test_night_cut_is_in_beat_schedule():
    """Прибор есть в расписании beat: без записи вердикта не будет вовсе."""
    schedule = app.conf.beat_schedule
    for name in (
        "stand-night-cut-prepare",
        "stand-night-cut-verdict",
        "stand-night-cut-catchup",
    ):
        assert name in schedule, "нет записи расписания: %s" % name
        assert schedule[name]["task"] == TASK_NAME


def test_prepare_runs_before_the_digest_slot():
    """База хвоста снимается до слота сводки 21:40 (окно 19:40–21:40)."""
    entry = app.conf.beat_schedule["stand-night-cut-prepare"]
    hour, minute = entry["schedule"].hour, entry["schedule"].minute
    assert isinstance(hour, set)
    assert hour == {19}
    assert minute == {45}


def test_verdict_runs_after_the_night_is_closed():
    """Вердикт — после 23:50: раньше последняя волна ещё разводит регионы."""
    entry = app.conf.beat_schedule["stand-night-cut-verdict"]
    assert entry["schedule"].hour == {23}
    assert entry["schedule"].minute == {55}


def test_reports_go_outside_the_repository():
    """Отчёты автозапуска — в `logs/` (вне git): рабочее дерево машины чистое."""
    module = importlib.import_module("tasks.night_cut_tasks")
    assert module.REPORTS_DIR.parts[-2:] == ("logs", "night_cut")
    assert module.REPORTS_DIR.is_relative_to(module.REPO_ROOT)
    gitignore = (module.REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "logs/" in gitignore


def test_report_path_carries_night_and_mode(night_cut):
    path = night_cut.report_path("2026-11-30", "verdict", "20261130-235500")
    assert path.name == "2026-11-30-verdict-20261130-235500.json"


def test_catchup_skips_night_that_already_has_a_verdict(night_cut, monkeypatch):
    """Добивка утром не переснимает ночь, вердикт по которой уже есть."""
    night_cut.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (night_cut.REPORTS_DIR / "2026-11-30-verdict-20261130-235500.json").write_text(
        json.dumps({"night": "2026-11-30", "mode": "verdict"}), encoding="utf-8"
    )
    assert night_cut.existing_verdict("2026-11-30") is not None
    assert night_cut.existing_verdict("2026-12-01") is None


def test_task_runs_the_instrument_and_reports_the_verdict(night_cut, monkeypatch):
    """Задача зовёт прибор и возвращает его вердикт и путь отчёта."""
    calls = []

    class FakeInstrument:
        MSK = MSK
        datetime = datetime

        @staticmethod
        def night_window(now=None):
            return {
                "start": datetime(2026, 11, 30, 21, 40, tzinfo=MSK),
                "end": datetime(2026, 12, 1, 5, 0, tzinfo=MSK),
                "ready_at": datetime(2026, 11, 30, 23, 50, tzinfo=MSK),
                "mode": "verdict",
                "night": "2026-11-30",
            }

        @staticmethod
        def main(argv):
            calls.append(list(argv))
            out = Path(argv[argv.index("--out") + 1])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(
                json.dumps({"night": "2026-11-30", "mode": "verdict", "verdict": "pass"}),
                encoding="utf-8",
            )
            return 0

    monkeypatch.setattr(night_cut, "load_instrument", lambda: FakeInstrument)
    result = night_cut.run_night_cut()
    assert calls, "прибор не был вызван"
    assert result["mode"] == "verdict"
    assert result["night"] == "2026-11-30"
    assert result["verdict"] == "pass"
    assert result["code"] == 0
    assert Path(result["report"]).exists()


def test_task_does_not_break_the_worker_when_the_instrument_fails(night_cut, monkeypatch):
    """Сбой прибора — не сбой планировщика: задача возвращает факт, а не исключение."""

    class BrokenInstrument:
        MSK = MSK
        datetime = datetime

        @staticmethod
        def night_window(now=None):
            return {
                "start": datetime(2026, 11, 30, 21, 40, tzinfo=MSK),
                "end": datetime(2026, 12, 1, 5, 0, tzinfo=MSK),
                "ready_at": datetime(2026, 11, 30, 23, 50, tzinfo=MSK),
                "mode": "verdict",
                "night": "2026-11-30",
            }

        @staticmethod
        def main(argv):
            raise RuntimeError("логи недоступны")

    monkeypatch.setattr(night_cut, "load_instrument", lambda: BrokenInstrument)
    result = night_cut.run_night_cut()
    assert "error" in result
    assert result["night"] == "2026-11-30"


def test_task_is_synchronous():
    """Тело задачи — обычная функция: общий event-loop юнита не занимается.

    Асинхронный вариант здесь означал бы ровно тот дефект, который прибор
    ночного среза как раз и ловит (P253 — коллизии общего event-loop).
    """
    module = importlib.import_module("tasks.night_cut_tasks")
    assert not module.run_night_cut.__wrapped__.__code__.co_flags & 0x80  # CO_COROUTINE
