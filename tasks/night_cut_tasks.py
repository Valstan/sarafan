"""Автозапуск ночного среза — прибора `scripts/stand_night_cut.py`.

**Зачем.** Прибор снимал «вердикт ночи» (выполнены ли вечерние волны,
опубликованы ли сборники сводки, не отброшены ли публикации, уложилась ли
ночь в бюджет слотов) **вручную**: его не звал ни один процесс, в расписании
beat его не было, в планировщике Windows его тоже не было — все следы в
`logs/night_cut_*` остались от ручных запусков. За две ночи подряд вердикта
не оказалось вовсе, и ночи было нечем принять.

Теперь прибор ходит сам, по расписанию beat (МСК):

* **19:45** — окно подготовки 19:40–21:40: снимок журналов воркеров и база
  хвоста `unacked` (пишется только в этом окне и только для своей ночи);
* **23:55** — вердикт: ночь закрывается в 23:50 (последний слот 22:50 плюс
  разведение регионов плюс запас);
* **06:05** — добивка: если ночной прогон пропущен (машина была выключена),
  вердикт за закрывшуюся ночь снимается утром.

**Задача синхронная, и это не случайно.** Тело задачи — обычная функция: при
пуле `threads` Celery выполняет её в рабочем потоке, общий event-loop юнита
не занимается. Асинхронный вариант здесь был бы ровно тем дефектом, который
прибор как раз и ловит (P253 — коллизии общего event-loop).

**Задача только читает.** Единственная запись — снимок журналов и JSON-отчёт в
`logs/night_cut/` (каталог вне git: рабочее дерево боевой машины не пачкается
отчётами, а гейт синхронизации git не злится).

**Включение в расписание живой машины — за владельцем** (гейт #025). Правка
в репозитории есть; что именно выполнит владелец — в
[`docs/ops/NIGHT_CUT.md`](../../docs/ops/NIGHT_CUT.md).
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from tasks.celery_app import app

logger = logging.getLogger(__name__)

#: Корень репозитория (каталог `tasks/` — на уровень выше).
REPO_ROOT = Path(__file__).resolve().parents[1]

#: Куда кладутся отчёты автозапуска: вне git (рабочее дерево боевой машины
#: не должно пачкаться отчётами — иначе гейт синхронизации git).
REPORTS_DIR = REPO_ROOT / "logs" / "night_cut"


def load_instrument():
    """Прибор живёт в `scripts/`, который не пакет — путь добавляем руками."""
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import stand_night_cut  # noqa: PLC0415

    return stand_night_cut


def report_path(night: str, mode: str, stamp: str) -> Path:
    """Путь отчёта автозапуска: `<ночь>-<режим>-<метка>.json`."""
    return REPORTS_DIR / ("%s-%s-%s.json" % (night, mode, stamp))


def existing_verdict(night: str) -> Optional[Path]:
    """Есть ли уже вердикт за эту ночь (чтобы добивка не плодила дубли)."""
    if not REPORTS_DIR.exists():
        return None
    for path in sorted(REPORTS_DIR.glob("%s-*.json" % night)):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if data.get("mode") == "verdict":
            return path
    return None


@app.task(name="tasks.night_cut_tasks.run_night_cut")
def run_night_cut() -> Dict[str, Any]:
    """Снять срез ночи: база хвоста (19:40–21:40) либо вердикт (после 23:50).

    Возвращает короткий итог: режим, ночь, куда положен отчёт и сам вердикт.
    Ошибка прибора **не** роняет задачу: отсутствие вердикта — это факт о
    ночи, а не о сбое планировщика.
    """
    snc = load_instrument()
    now = snc.datetime.now(snc.MSK)
    window = snc.night_window(now)
    mode = window["mode"]
    night = window["night"]

    if mode == "day":
        done = existing_verdict(night)
        if done is not None:
            logger.info("ночной срез: вердикт за ночь %s уже снят (%s)", night, done)
            return {"skipped": "вердикт за ночь %s уже снят" % night, "night": night}

    stamp = now.strftime("%Y%m%d-%H%M%S")
    out = report_path(night, mode, stamp)
    try:
        code = snc.main(["--out", str(out)])
    except Exception as exc:  # noqa: BLE001 — прибор не должен ронять юнит
        logger.exception("ночной срез не отработал: %s: %s", type(exc).__name__, exc)
        return {"error": "%s: %s" % (type(exc).__name__, exc), "night": night, "mode": mode}

    verdict = ""
    try:
        verdict = str(json.loads(out.read_text(encoding="utf-8")).get("verdict") or "")
    except (OSError, json.JSONDecodeError):
        verdict = ""
    logger.info(
        "ночной срез: ночь %s, режим %s, код %d, вердикт: %s (%s)",
        night,
        mode,
        code,
        verdict or "—",
        out,
    )
    return {
        "night": night,
        "mode": mode,
        "code": code,
        "verdict": verdict,
        "report": str(out),
    }
