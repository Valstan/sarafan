#!/usr/bin/env python3
"""Гейт каталога локальных нейросетей (`neural_nets/`).

Проверяет:
  1. каталог и карточки согласованы (validate_catalog из neural_catalog.py);
  2. каждый FORMAT модели из modules/classifier/zerne/*.py заведён в каталоге;
  3. если watched-файл сети изменён относительно базы ветки — версия сети
     поднята (сравнение с catalog.json из базы). Иначе обновление сети
     останется вне каталога — ровно тот молчаливый отказ, который ловим.

Запуск:
    python scripts/neural_nets_gate.py --scope tree --verbose
    python scripts/neural_nets_gate.py --scope commit --base origin/main

Коды: 0 — сошлось; 1 — проблема; 2 — не смог посмотреть.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.neural_catalog import CATALOG_REL, load_catalog, validate_catalog  # noqa: E402

DEFAULT_BASES: Tuple[str, ...] = ("origin/main", "refs/remotes/origin/main", "main")


class GateError(Exception):
    """Не смог посмотреть — это не «сошлось»."""


def _git(root: Path, args: Sequence[str]) -> Tuple[int, str, str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, proc.stdout, proc.stderr


def resolve_base(root: Path, explicit: Optional[str]) -> Optional[str]:
    candidates: List[str] = []
    if explicit:
        candidates.append(explicit)
    env_base = os.environ.get("NEURAL_GATE_BASE")
    if env_base:
        candidates.append(env_base)
    candidates.extend(DEFAULT_BASES)
    for candidate in candidates:
        code, _out, _err = _git(
            root, ["rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}"]
        )
        if code == 0:
            return candidate
    return None


def changed_paths(root: Path, base: str, scope: str) -> List[str]:
    code, out, err = _git(root, ["merge-base", base, "HEAD"])
    if code != 0:
        raise GateError(f"не смог найти общую базу с {base}: {err.strip()}")
    merge_base = out.strip()
    if not merge_base:
        raise GateError(f"пустая общая база с {base}")
    code, out, err = _git(root, ["diff", "--name-only", merge_base])
    if code != 0:
        raise GateError(f"git diff не отработал: {err.strip()}")
    paths = {line.strip() for line in out.splitlines() if line.strip()}
    if scope == "tree":
        code, out, err = _git(root, ["ls-files", "--others", "--exclude-standard"])
        if code != 0:
            raise GateError(f"git ls-files не отработал: {err.strip()}")
        paths.update(line.strip() for line in out.splitlines() if line.strip())
    return sorted(paths)


def base_entries(root: Path, base: str) -> Dict[str, Dict[str, Any]]:
    """Записи каталога в базе ветки; пусто, если каталога в базе ещё нет."""
    code, out, err = _git(root, ["show", f"{base}:{CATALOG_REL.as_posix()}"])
    if code != 0:
        return {}
    try:
        data = json.loads(out)
    except json.JSONDecodeError as exc:
        raise GateError(f"catalog.json в базе {base} не разбирается: {exc}") from exc
    if not isinstance(data, dict):
        raise GateError(f"catalog.json в базе {base} — не объект")
    raw = data.get("networks")
    if not isinstance(raw, list):
        return {}
    return {str(e.get("id")): e for e in raw if isinstance(e, dict)}


def check_version_bumps(
    changed: Sequence[str],
    catalog: Dict[str, Any],
    base_map: Dict[str, Dict[str, Any]],
) -> List[str]:
    problems: List[str] = []
    raw = catalog.get("networks")
    entries = [e for e in raw if isinstance(e, dict)] if isinstance(raw, list) else []
    for entry in entries:
        ident = str(entry.get("id") or "")
        watched = [str(x) for x in (entry.get("watched") or [])]
        hits = [path for path in watched if path in changed]
        if not hits:
            continue
        old_entry = base_map.get(ident)
        if not old_entry:
            continue  # новая сеть — версия уже в новой записи
        old_version = str(old_entry.get("version") or "")
        new_version = str(entry.get("version") or "")
        if old_version == new_version:
            shown = ", ".join(hits[:4]) + ("…" if len(hits) > 4 else "")
            problems.append(
                f"{ident}: изменены файлы сети ({shown}), "
                f"а версия осталась {new_version} — подними её: "
                f'scripts/neural_catalog.py bump {ident} minor --note "что изменилось"'
            )
    return problems


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="гейт каталога локальных нейросетей")
    ap.add_argument("--scope", choices=["commit", "tree"], default="tree")
    ap.add_argument("--base", default="")
    ap.add_argument(
        "--models",
        action="store_true",
        help="проверять sha256 моделей (не для CI/динамической ZernoSP)",
    )
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)
    root = ROOT
    problems: List[str] = []
    try:
        if not (root / CATALOG_REL).is_file():
            raise GateError("нет neural_nets/catalog.json — каталог нейросетей не заведён")
        problems.extend(validate_catalog(root, check_models=args.models))
        base = resolve_base(root, args.base or None)
        if base is None:
            raise GateError("не нашёл базу для сравнения (origin/main/main)")
        changed = changed_paths(root, base, args.scope)
        catalog = load_catalog(root)
        problems.extend(check_version_bumps(changed, catalog, base_entries(root, base)))
    except GateError as exc:
        print(f"neural-nets-gate: не смог посмотреть: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"neural-nets-gate: ошибка чтения: {exc}", file=sys.stderr)
        return 2
    if problems:
        print("neural-nets-gate: каталог нейросетей разошёлся с проектом", file=sys.stderr)
        for line in problems:
            print("  - " + line, file=sys.stderr)
        return 1
    if args.verbose:
        catalog = load_catalog(root)
        raw = catalog.get("networks")
        count = len([e for e in raw if isinstance(e, dict)]) if isinstance(raw, list) else 0
        print(f"neural-nets-gate: сетей {count}, база {base}, изменено файлов {len(changed)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
