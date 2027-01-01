#!/usr/bin/env python3
"""Утилита каталога локальных нейросетей САРАФАНА (`neural_nets/`).

Команды:
  list                         — таблица сетей и версий;
  check [--models]             — проверить манифест, исходники, карточки, формат;
  bump <id> <major|minor|patch> [--note TEXT] — поднять версию и обновить карточку;
  hash <id>                    — зафиксировать sha256/размер текущего файла модели;
  bundle [--out PATH] [--sources-only] — собрать переносимый пакет (код+доки+модели).

Правила версий: major — смена формата/архитектуры/контракта; minor — признаки,
метки, гиперпараметры, правила обучения без смены формата; patch — доки/тесты.
Гейт `scripts/neural_nets_gate.py` требует поднять версию при изменении любого
watched-файла сети.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

CATALOG_REL = Path("neural_nets") / "catalog.json"
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
CARD_VERSION_RE = re.compile(r"(\*\*Версия:\*\*\s*)(\d+\.\d+\.\d+)")
CARD_HEADINGS = (
    "## Назначение",
    "## Модель и версия",
    "## Обучение",
    "## Развёртывание",
    "## Обновление и версии",
    "## Ограничения",
)
REQUIRED_FIELDS = (
    "id",
    "name",
    "version",
    "status",
    "format",
    "purpose",
    "model_path",
    "sources",
    "watched",
    "docs",
    "card",
    "train_command",
    "deploy",
    "rollback",
    "updated_at",
)
VALID_STATUSES = {"prod", "shadow", "experimental", "legacy"}


def catalog_path(root: Optional[Path] = None) -> Path:
    return (Path(root) if root else _ROOT) / CATALOG_REL


def load_catalog(root: Optional[Path] = None) -> Dict[str, Any]:
    path = catalog_path(root)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("catalog.json: ожидался объект")
    return data


def save_catalog(data: Dict[str, Any], root: Optional[Path] = None) -> None:
    path = catalog_path(root)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _entries(catalog: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw = catalog.get("networks")
    return [e for e in raw if isinstance(e, dict)] if isinstance(raw, list) else []


def _formats_in_sources(root: Path) -> Dict[str, str]:
    """FORMAT-константы из modules/classifier/zerne/*.py → файл."""
    out: Dict[str, str] = {}
    base = root / "modules" / "classifier" / "zerne"
    if not base.is_dir():
        return out
    for path in sorted(base.glob("*.py")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for match in re.finditer(r'^FORMAT\s*=\s*"([^"]+)"', text, re.MULTILINE):
            out.setdefault(match.group(1), str(path.relative_to(root).as_posix()))
    return out


def validate_catalog(root: Optional[Path] = None, *, check_models: bool = False) -> List[str]:
    """Проблемы каталога (пустой список — всё сошлось)."""
    root_path = Path(root) if root else _ROOT
    problems: List[str] = []
    try:
        catalog = load_catalog(root_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return [f"catalog.json не читается: {exc}"]
    if catalog.get("schema") != 1:
        problems.append(f"catalog.json: schema={catalog.get('schema')!r}, ожидается 1")
    entries = _entries(catalog)
    if not entries:
        problems.append("catalog.json: networks пуст")
    seen_ids: set = set()
    catalog_formats: set = set()
    for entry in entries:
        ident = str(entry.get("id") or "")
        if not ident:
            problems.append("запись без id")
            continue
        if ident in seen_ids:
            problems.append(f"{ident}: дублирующийся id")
        seen_ids.add(ident)
        for field in REQUIRED_FIELDS:
            if field not in entry:
                problems.append(f"{ident}: нет обязательного поля {field}")
        version = str(entry.get("version") or "")
        if not SEMVER_RE.match(version):
            problems.append(f"{ident}: версия {version!r} не semver")
        if str(entry.get("status") or "") not in VALID_STATUSES:
            problems.append(f"{ident}: статус {entry.get('status')!r} вне {sorted(VALID_STATUSES)}")
        fmt = str(entry.get("format") or "")
        if fmt:
            catalog_formats.add(fmt)
        for field in ("sources", "watched", "docs"):
            values = entry.get(field)
            if not isinstance(values, list) or not values:
                problems.append(f"{ident}: {field} должен быть непустым списком")
                continue
            for rel in values:
                if not isinstance(rel, str) or not rel:
                    problems.append(f"{ident}: пустой путь в {field}")
                    continue
                if not (root_path / rel).exists():
                    problems.append(f"{ident}: {field} — путь не существует: {rel}")
        card = str(entry.get("card") or "")
        if card:
            card_path = root_path / card
            if not card_path.is_file():
                problems.append(f"{ident}: карточка не найдена: {card}")
            else:
                text = card_path.read_text(encoding="utf-8")
                if f"**Версия:** {version}" not in text:
                    problems.append(
                        f"{ident}: версия в карточке не совпадает с catalog.json ({version})"
                    )
                for heading in CARD_HEADINGS:
                    if heading not in text:
                        problems.append(f"{ident}: в карточке нет раздела {heading!r}")
        if check_models:
            model_rel = str(entry.get("model_path") or "")
            model_path = root_path / model_rel
            if not model_rel:
                problems.append(f"{ident}: пустой model_path")
            elif model_path.is_file():
                expected = str(entry.get("model_sha256") or "")
                if expected:
                    actual = hashlib.sha256(model_path.read_bytes()).hexdigest()
                    if actual != expected:
                        problems.append(
                            f"{ident}: sha256 модели не совпадает с каталогом "
                            f"(кад. {expected[:12]}…, факт. {actual[:12]}…)"
                        )
    legacy = {str(x) for x in (catalog.get("legacy_formats") or [])}
    for fmt, path in _formats_in_sources(root_path).items():
        if fmt not in catalog_formats and fmt not in legacy:
            problems.append(
                f"формат {fmt} из {path} не заведён в neural_nets/catalog.json "
                "(или в legacy_formats)"
            )
    return problems


def bump_semver(version: str, part: str) -> str:
    major, minor, patch = (int(x) for x in version.split("."))
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def bump(net_id: str, part: str, note: str = "", root: Optional[Path] = None) -> Tuple[str, str]:
    """Поднять версию сети и обновить карточку. Возвращает (старая, новая)."""
    root_path = Path(root) if root else _ROOT
    catalog = load_catalog(root_path)
    entries = _entries(catalog)
    entry = next((e for e in entries if e.get("id") == net_id), None)
    if entry is None:
        raise SystemExit(f"нет сети с id={net_id!r}; есть: {[e.get('id') for e in entries]}")
    old = str(entry.get("version") or "0.0.0")
    if not SEMVER_RE.match(old):
        raise SystemExit(f"{net_id}: текущая версия {old!r} не semver")
    new = bump_semver(old, part)
    today = date.today().isoformat()
    entry["version"] = new
    entry["updated_at"] = today
    history = entry.setdefault("version_history", [])
    if isinstance(history, list):
        history.append({"version": new, "date": today, "note": note or "обновление"})
    catalog["updated_at"] = today
    save_catalog(catalog, root_path)
    card_rel = str(entry.get("card") or "")
    if card_rel:
        card_path = root_path / card_rel
        if card_path.is_file():
            text = card_path.read_text(encoding="utf-8")
            updated = CARD_VERSION_RE.sub(lambda m: m.group(1) + new, text, count=1)
            if updated != text:
                card_path.write_text(updated, encoding="utf-8")
    return old, new


def record_model_hash(net_id: str, root: Optional[Path] = None) -> Dict[str, Any]:
    """Зафиксировать sha256/размер текущего файла модели."""
    root_path = Path(root) if root else _ROOT
    catalog = load_catalog(root_path)
    entry = next((e for e in _entries(catalog) if e.get("id") == net_id), None)
    if entry is None:
        raise SystemExit(f"нет сети с id={net_id!r}")
    model_rel = str(entry.get("model_path") or "")
    model_path = root_path / model_rel
    if not model_path.is_file():
        raise SystemExit(f"{net_id}: файл модели не найден: {model_rel}")
    data = model_path.read_bytes()
    entry["model_sha256"] = hashlib.sha256(data).hexdigest()
    entry["model_bytes"] = len(data)
    entry["updated_at"] = date.today().isoformat()
    catalog["updated_at"] = date.today().isoformat()
    save_catalog(catalog, root_path)
    return {
        "id": net_id,
        "model_path": model_rel,
        "model_sha256": entry["model_sha256"],
        "model_bytes": len(data),
    }


def build_bundle(out_path: Path, *, root: Optional[Path] = None, with_models: bool = True) -> Path:
    """Собрать переносимый пакет: neural_nets/, исходники, документы, модели."""
    root_path = Path(root) if root else _ROOT
    catalog = load_catalog(root_path)
    files: List[str] = []
    for path in sorted((root_path / "neural_nets").rglob("*")):
        if path.is_file():
            files.append(path.relative_to(root_path).as_posix())
    for entry in _entries(catalog):
        for rel in (
            list(entry.get("sources") or [])
            + list(entry.get("docs") or [])
            + [str(entry.get("card") or "")]
        ):
            if rel and (root_path / rel).exists():
                files.append(str(rel))
        if with_models:
            model_rel = str(entry.get("model_path") or "")
            if model_rel and (root_path / model_rel).is_file():
                files.append(model_rel)
    unique = sorted(set(files))
    meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "catalog_updated_at": catalog.get("updated_at"),
        "networks": [
            {
                "id": e.get("id"),
                "name": e.get("name"),
                "version": e.get("version"),
                "format": e.get("format"),
            }
            for e in _entries(catalog)
        ],
        "files": unique,
    }
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in unique:
            zf.write(root_path / rel, arcname=rel)
        zf.writestr("BUNDLE_MANIFEST.json", json.dumps(meta, ensure_ascii=False, indent=2))
    return out


def _cmd_list() -> int:
    catalog = load_catalog()
    print(f"{'id':10} {'name':10} {'version':8} {'status':12} {'format':20} model")
    for e in _entries(catalog):
        print(
            f"{str(e.get('id')):10} {str(e.get('name')):10} {str(e.get('version')):8} "
            f"{str(e.get('status')):12} {str(e.get('format')):20} {e.get('model_path')}"
        )
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="каталог локальных нейросетей")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("list")
    p_check = sub.add_parser("check")
    p_check.add_argument(
        "--models", action="store_true", help="проверить sha256/размер файлов моделей"
    )
    p_bump = sub.add_parser("bump")
    p_bump.add_argument("id")
    p_bump.add_argument("part", choices=["major", "minor", "patch"])
    p_bump.add_argument("--note", default="")
    p_hash = sub.add_parser("hash")
    p_hash.add_argument("id")
    p_bundle = sub.add_parser("bundle")
    p_bundle.add_argument("--out", default="dist/neural_nets_bundle.zip")
    p_bundle.add_argument("--sources-only", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "list":
        return _cmd_list()
    if args.cmd == "check":
        problems = validate_catalog(check_models=args.models)
        if problems:
            print("neural-catalog: проблемы:", file=sys.stderr)
            for p in problems:
                print("  - " + p, file=sys.stderr)
            return 1
        print("neural-catalog: OK")
        return 0
    if args.cmd == "bump":
        old, new = bump(args.id, args.part, args.note)
        print(f"{args.id}: {old} → {new}")
        return 0
    if args.cmd == "hash":
        print(json.dumps(record_model_hash(args.id), ensure_ascii=False))
        return 0
    if args.cmd == "bundle":
        out = build_bundle(Path(args.out), with_models=not args.sources_only)
        print(f"bundle: {out} ({out.stat().st_size} Б)")
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
