# -*- coding: utf-8 -*-
"""Чистка накопившихся сессий и записей прод-контура SARAFAN.

Зачем
-----
Прод-контур (рабочая область MiniMax Code `minimax-accounts\\work`) каждый день
складывает сотни завершённых сессий (payload на диске) и десятки мегабайт
журналов/снапшотов в `logs\\`. Ни штатный `delete_sessions.py` (работает с
`~/.minimax`, десктоп) ни `purge_pending_delete.py` этот контур не чистят:
в нём у всех сессий `archived=0`, поэтому ничего не выбирается.

Что делает скрипт
-----------------
1. `sessions` — выбирает отработанные сессии (по времени последнего обновления),
   пишет **бэкап метаданных вне прод-контура**, переводит их в `archived=1`
   (штатное состояние рантайма), затем удаляет строки из таблиц `session_id`
   и payload-каталоги на диске.
2. `logs` — ротирует и выносит вне контура накопившиеся записи:
   старые `logs\\night_cut_*` снапшоты, крупные логи (`setka-*.log`,
   `wiki_cache.json`) и старые записи журналов (`minimax_usage.jsonl`,
   `neural_usage.jsonl`).

Безопасность
------------
* По умолчанию работает в режиме `--plan`: только печатает план, ничего не трогает.
* Удаление — только с `--apply`.
* Текущая/активная сессия и любые сессии, обновлённые меньше `--protect-minutes`
  назад, а также сессии под локом — защищены и никогда не удаляются.
* Боевые данные (посты, published_posts, classification_rules, ad_network_rules,
  content_classifications) не затрагиваются: скрипт НЕ ходит в PostgreSQL вообще.
* Перед удалением метаданные сессии (id, статус, заголовок, таймстемпы,
  перечень файлов с размерами, счётчики строк) пишутся в backup-каталог.

Примеры
-------
    python scripts/cleanup_prod_contour.py sessions --plan
    python scripts/cleanup_prod_contour.py sessions --apply --keep-hours 24
    python scripts/cleanup_prod_contour.py logs --apply --keep-night-cut 3
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

DEFAULT_BACKUP_ROOT = Path(r"D:\valstan\autopilot-backup\deleted-sessions")
DEFAULT_REPO = Path(__file__).resolve().parents[1]

IDLE_STATUSES = ("idle", "aborted", "error")


def now_ms() -> int:
    return int(time.time() * 1000)


def iso(ts_ms: int | None) -> str | None:
    if not ts_ms:
        return None
    return datetime.fromtimestamp(ts_ms / 1000).strftime("%Y-%m-%d %H:%M:%S")


def dir_stats(path: Path) -> tuple[int, int, list]:
    """(bytes, files, [ {rel, size} ]) по каталогу."""
    total = 0
    files = 0
    items = []
    for root, _dirs, names in os.walk(path):
        for name in names:
            fp = Path(root) / name
            try:
                size = fp.stat().st_size
            except OSError:
                continue
            total += size
            files += 1
            items.append({"rel": str(fp.relative_to(path)), "size": size})
    return total, files, items


def backup_dir_for(kind: str, backup_root: Path, stamp: str) -> Path:
    target = backup_root / stamp / kind
    target.mkdir(parents=True, exist_ok=True)
    return target


def copy_json(src: Path, dst: Path) -> None:
    try:
        shutil.copy2(src, dst)
    except OSError:
        pass


# --------------------------------------------------------------------------
# sessions
# --------------------------------------------------------------------------


def session_tables(con: sqlite3.Connection) -> list:
    out = []
    for (name,) in con.execute("select name from sqlite_master where type='table'").fetchall():
        cols = [r[1] for r in con.execute("pragma table_info('%s')" % name)]
        if "session_id" in cols:
            out.append(name)
    return out


def payload_index(payload_root: Path) -> dict:
    index = {}
    if not payload_root.exists():
        return index
    for root, _dirs, files in os.walk(payload_root):
        if "manifest.json" in files:
            try:
                with open(Path(root) / "manifest.json", "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except Exception:
                continue
            sid = data.get("sessionId")
            if sid:
                index[sid] = Path(root)
    return index


def locked_sessions(con: sqlite3.Connection) -> set:
    locked = set()
    try:
        for (sid,) in con.execute("select session_id from local_runtime_session_locks").fetchall():
            locked.add(sid)
    except sqlite3.Error:
        pass
    return locked


def collect_sessions(root: Path, keep_hours: float, protect_minutes: float) -> dict:
    db = root / "data" / "v2" / "sqlite" / "runtime-state.sqlite"
    payload_root = root / "data" / "v2" / "sessions"
    con = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    con.execute("pragma busy_timeout=30000")
    tables = session_tables(con)
    idx = payload_index(payload_root)
    locked = locked_sessions(con)

    cutoff = now_ms() - int(keep_hours * 3600 * 1000)
    protect_cutoff = now_ms() - int(protect_minutes * 60 * 1000)

    candidates = []
    protected = []
    for row in con.execute(
        "select session_id, status, title, created_at_ms, updated_at_ms, "
        "archived, workspace_dir from local_runtime_sessions"
    ).fetchall():
        sid, status, title, created_ms, updated_ms, archived, ws = row
        payload = idx.get(sid)
        updated = updated_ms or created_ms or 0
        reason = None
        if sid in locked:
            reason = "под локом рантайма"
        elif updated > protect_cutoff:
            reason = "обновлена меньше %g мин назад" % protect_minutes
        elif updated > cutoff:
            reason = "в окне хранения (%g ч)" % keep_hours
        elif status not in IDLE_STATUSES:
            reason = "статус %s" % status
        if reason:
            protected.append({"session_id": sid, "status": status, "why": reason})
            continue
        size, files, items = dir_stats(payload) if payload else (0, 0, [])
        candidates.append(
            {
                "session_id": sid,
                "status": status,
                "title": title,
                "created_at": iso(created_ms),
                "updated_at": iso(updated_ms),
                "archived": archived,
                "workspace_dir": ws,
                "payload_dir": str(payload) if payload else None,
                "payload_bytes": size,
                "payload_files": files,
                "payload_items": items,
            }
        )
    con.close()
    candidates.sort(key=lambda x: x["updated_at"] or "")
    return {
        "db": str(db),
        "payload_root": str(payload_root),
        "tables": tables,
        "candidates": candidates,
        "protected": protected,
    }


def backup_session_metadata(candidates: list, target: Path) -> Path:
    target.mkdir(parents=True, exist_ok=True)
    meta_path = target / "sessions-meta.jsonl"
    with open(meta_path, "w", encoding="utf-8") as fh:
        for item in candidates:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    manifests = target / "manifests"
    manifests.mkdir(exist_ok=True)
    for item in candidates:
        p = item.get("payload_dir")
        if not p:
            continue
        src = Path(p) / "manifest.json"
        if src.exists():
            copy_json(src, manifests / ("%s.json" % item["session_id"]))
    return meta_path


def apply_sessions(plan: dict, target: Path) -> dict:
    candidates = plan["candidates"]
    ids = [c["session_id"] for c in candidates]
    result = {
        "requested": len(ids),
        "deleted": 0,
        "skipped": {},
        "rows_deleted": {},
        "bytes_freed": 0,
        "payload_dirs_removed": 0,
    }
    if not ids:
        return result

    meta_path = backup_session_metadata(candidates, target)
    result["metadata_backup"] = str(meta_path)

    db = Path(plan["db"])
    con = sqlite3.connect(db, timeout=60)
    con.execute("pragma busy_timeout=60000")
    tables = plan["tables"]
    eligible = []
    for sid in ids:
        row = con.execute(
            "select archived, status from local_runtime_sessions " "where session_id = ?", (sid,)
        ).fetchone()
        if row is None:
            result["skipped"][sid] = "нет в БД"
            continue
        eligible.append(sid)
        con.execute("update local_runtime_sessions set archived = 1 where session_id = ?", (sid,))
    con.commit()

    chunk = 200
    for i in range(0, len(eligible), chunk):
        part = eligible[i : i + chunk]
        qs = ",".join("?" * len(part))
        for t in tables:
            try:
                cur = con.execute("delete from '%s' where session_id in (%s)" % (t, qs), part)
                if cur.rowcount and cur.rowcount > 0:
                    result["rows_deleted"][t] = result["rows_deleted"].get(t, 0) + cur.rowcount
            except sqlite3.Error as exc:
                result["skipped"][t] = "SQL: %s" % exc
    con.commit()
    con.close()

    for item in candidates:
        p = item.get("payload_dir")
        if not p or not os.path.exists(p):
            continue
        try:
            shutil.rmtree(p, ignore_errors=False)
            result["payload_dirs_removed"] += 1
            result["bytes_freed"] += item["payload_bytes"]
        except OSError as exc:
            result["skipped"][item["session_id"]] = "rmtree: %s" % exc
    result["deleted"] = result["payload_dirs_removed"]

    try:
        vac = sqlite3.connect(db, timeout=120)
        vac.execute("pragma busy_timeout=120000")
        before = db.stat().st_size
        vac.execute("vacuum")
        vac.close()
        result["vacuum"] = {"db_bytes_before": before, "db_bytes_after": db.stat().st_size}
    except sqlite3.Error as exc:
        result["skipped"]["vacuum"] = str(exc)
    return result


# --------------------------------------------------------------------------
# logs
# --------------------------------------------------------------------------


def collect_logs(repo: Path, keep_night_cut: int, keep_journal_days: int) -> dict:
    logs = repo / "logs"
    items = {"night_cut": [], "files": [], "journals": []}
    if not logs.exists():
        return items

    cuts = sorted([p for p in logs.glob("night_cut_*") if p.is_dir()], key=lambda p: p.name)
    for p in cuts[:-keep_night_cut] if keep_night_cut > 0 else cuts:
        size, files, _ = dir_stats(p)
        items["night_cut"].append({"path": str(p), "bytes": size, "files": files})

    # ⚠️ Живые файлы runtime трогать НЕЛЬЗЯ. Проверено на боевой машине
    # 08.12.2026: `celerybeat-schedule.dat` — рабочее состояние celery beat;
    # вынос его в 23:31 убил beat (FileNotFoundError, задача упала в Ready).
    # `setka-*.log` пишутся перенаправлением из запускающего скрипта — файл
    # держится открытым, и после выноса новые строки уходят в архив.
    # Поэтому в вынос попадают только закрытые файлы.
    big_files = [
        "wiki_cache.json",
    ]
    for name in big_files:
        p = logs / name
        if p.exists() and p.is_file():
            items["files"].append({"path": str(p), "bytes": p.stat().st_size})

    for name in ("minimax_usage.jsonl", "neural_usage.jsonl"):
        p = logs / name
        if not p.exists():
            continue
        old_bytes = 0
        old_lines = 0
        total_lines = 0
        cutoff = time.time() - keep_journal_days * 86400
        with open(p, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                total_lines += 1
                ts = _journal_ts(line)
                if ts is not None and ts < cutoff:
                    old_bytes += len(line.encode("utf-8", "replace")) + 1
                    old_lines += 1
        items["journals"].append(
            {
                "path": str(p),
                "bytes": p.stat().st_size,
                "old_lines": old_lines,
                "old_bytes": old_bytes,
                "total_lines": total_lines,
            }
        )
    return items


def _journal_ts(line: str):
    try:
        data = json.loads(line)
    except Exception:
        return None
    for key in ("ts", "timestamp", "time", "created_at", "at"):
        val = data.get(key)
        if isinstance(val, (int, float)):
            v = float(val)
            return v / 1000 if v > 1e11 else v
        if isinstance(val, str) and val:
            try:
                return datetime.fromisoformat(val.replace("Z", "+00:00")).timestamp()
            except ValueError:
                return None
    return None


def apply_logs(plan: dict, target: Path, keep_journal_days: int) -> dict:
    result = {"moved": [], "skipped": {}, "bytes_freed": 0}
    target.mkdir(parents=True, exist_ok=True)

    for item in plan["night_cut"]:
        src = Path(item["path"])
        dst_dir = target / "night_cut"
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst = dst_dir / src.name
        try:
            shutil.move(str(src), str(dst))
            result["moved"].append({"from": str(src), "to": str(dst), "bytes": item["bytes"]})
            result["bytes_freed"] += item["bytes"]
        except OSError as exc:
            result["skipped"][str(src)] = str(exc)

    files_dir = target / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    for item in plan["files"]:
        src = Path(item["path"])
        dst = files_dir / src.name
        try:
            shutil.move(str(src), str(dst))
            result["moved"].append({"from": str(src), "to": str(dst), "bytes": item["bytes"]})
            result["bytes_freed"] += item["bytes"]
        except OSError as exc:
            result["skipped"][str(src)] = "занят/недоступен: %s" % exc

    journals_dir = target / "journals"
    journals_dir.mkdir(parents=True, exist_ok=True)
    for item in plan["journals"]:
        src = Path(item["path"])
        if item["old_lines"] == 0:
            continue
        cutoff = time.time() - keep_journal_days * 86400
        keep_lines = []
        old_lines = []
        with open(src, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.rstrip("\n")
                if not line.strip():
                    continue
                ts = _journal_ts(line)
                if ts is not None and ts < cutoff:
                    old_lines.append(line)
                else:
                    keep_lines.append(line)
        out = journals_dir / ("%s.old.jsonl" % src.name)
        try:
            with open(out, "w", encoding="utf-8") as fh:
                for line in old_lines:
                    fh.write(line + "\n")
            tmp = src.with_suffix(src.suffix + ".tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                for line in keep_lines:
                    fh.write(line + "\n")
            os.replace(tmp, src)
            result["moved"].append(
                {
                    "from": str(src),
                    "to": str(out),
                    "bytes": item["old_bytes"],
                    "note": "старые записи вынесены, свежие оставлены",
                }
            )
        except OSError as exc:
            result["skipped"][str(src)] = str(exc)
    return result


# --------------------------------------------------------------------------


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Чистка сессий и записей прод-контура SARAFAN")
    sub = parser.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("sessions", help="сессии рабочей области")
    s.add_argument(
        "--root",
        required=True,
        help="корень области MiniMax Code (передаётся внешним исполнителем)",
    )
    s.add_argument("--keep-hours", type=float, default=24.0)
    s.add_argument("--protect-minutes", type=float, default=60.0)
    s.add_argument("--backup-root", default=str(DEFAULT_BACKUP_ROOT))
    s.add_argument("--apply", action="store_true", help="реально удалить (по умолчанию план)")
    s.add_argument("--stamp", default="")

    logs_parser = sub.add_parser("logs", help="журналы и снапшоты logs/")
    logs_parser.add_argument("--repo", default=str(DEFAULT_REPO))
    logs_parser.add_argument("--keep-night-cut", type=int, default=3)
    logs_parser.add_argument("--keep-journal-days", type=int, default=7)
    logs_parser.add_argument("--backup-root", default=str(DEFAULT_BACKUP_ROOT))
    logs_parser.add_argument("--apply", action="store_true")
    logs_parser.add_argument("--stamp", default="")

    args = parser.parse_args(argv)
    stamp = args.stamp or datetime.now().strftime("%Y%m%d-%H%M%S")
    target = backup_dir_for(args.cmd, Path(args.backup_root), stamp)

    if args.cmd == "sessions":
        plan = collect_sessions(Path(args.root), args.keep_hours, args.protect_minutes)
        if not args.apply:
            total = sum(c["payload_bytes"] for c in plan["candidates"])
            print(
                json.dumps(
                    {
                        "mode": "plan",
                        "db": plan["db"],
                        "candidates": len(plan["candidates"]),
                        "protected": len(plan["protected"]),
                        "payload_bytes_total": total,
                        "backup_dir": str(target),
                        "oldest": (
                            plan["candidates"][0]["updated_at"] if plan["candidates"] else None
                        ),
                        "newest": (
                            plan["candidates"][-1]["updated_at"] if plan["candidates"] else None
                        ),
                        "sample": plan["candidates"][:3],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        result = apply_sessions(plan, target)
        report = target / "sessions-cleanup-report.json"
        report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    plan = collect_logs(Path(args.repo), args.keep_night_cut, args.keep_journal_days)
    if not args.apply:
        total = (
            sum(i["bytes"] for i in plan["night_cut"])
            + sum(i["bytes"] for i in plan["files"])
            + sum(i["old_bytes"] for i in plan["journals"])
        )
        print(
            json.dumps(
                {"mode": "plan", "bytes_total": total, "backup_dir": str(target), **plan},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    result = apply_logs(plan, target, args.keep_journal_days)
    report = target / "logs-cleanup-report.json"
    report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
