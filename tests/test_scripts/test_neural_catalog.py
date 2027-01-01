"""Тесты каталога локальных нейросетей и гейта версий."""

from __future__ import annotations

import json
from pathlib import Path

from scripts import neural_nets_gate as gate
from scripts.neural_catalog import bump, load_catalog, record_model_hash, validate_catalog


def _entry() -> dict:
    return {
        "id": "zernotest",
        "name": "ZernoTest",
        "version": "1.0.0",
        "status": "prod",
        "format": "zernotest/1",
        "purpose": "тест",
        "model_path": "classifier_run/zerne/test.zrn",
        "sources": ["modules/model.py"],
        "watched": ["modules/model.py"],
        "docs": ["neural_nets/ZernoTest.md"],
        "card": "neural_nets/ZernoTest.md",
        "train_command": "python train.py",
        "deploy": {"env": [], "restart": [], "health": [], "smoke": []},
        "rollback": "off",
        "updated_at": "2027-01-01",
    }


def _card() -> str:
    return "\n".join(
        [
            "# ZernoTest",
            "",
            "**Версия:** 1.0.0",
            "",
            "## Назначение",
            "test",
            "## Модель и версия",
            "model",
            "## Обучение",
            "train",
            "## Развёртывание",
            "deploy",
            "## Обновление и версии",
            "update",
            "## Ограничения",
            "limits",
        ]
    )


def _make_root(tmp_path: Path) -> Path:
    (tmp_path / "neural_nets").mkdir(parents=True)
    (tmp_path / "modules" / "classifier" / "zerne").mkdir(parents=True)
    (tmp_path / "modules" / "model.py").write_text('FORMAT = "zernotest/1"\n', encoding="utf-8")
    (tmp_path / "neural_nets" / "ZernoTest.md").write_text(_card(), encoding="utf-8")
    catalog = {"schema": 1, "updated_at": "2027-01-01", "networks": [_entry()]}
    (tmp_path / "neural_nets" / "catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return tmp_path


def test_validate_ok(tmp_path: Path):
    root = _make_root(tmp_path)
    assert validate_catalog(root) == []


def test_validate_catches_missing_source(tmp_path: Path):
    root = _make_root(tmp_path)
    (root / "modules" / "model.py").unlink()
    problems = validate_catalog(root)
    assert any("modules/model.py" in p for p in problems)


def test_bump_updates_catalog_and_card(tmp_path: Path):
    root = _make_root(tmp_path)
    old, new = bump("zernotest", "minor", "новая фича", root=root)
    assert old == "1.0.0" and new == "1.1.0"
    catalog = load_catalog(root)
    assert catalog["networks"][0]["version"] == "1.1.0"
    card = (root / "neural_nets" / "ZernoTest.md").read_text(encoding="utf-8")
    assert "**Версия:** 1.1.0" in card
    assert validate_catalog(root) == []


def test_hash_records_model(tmp_path: Path):
    root = _make_root(tmp_path)
    model = root / "classifier_run" / "zerne" / "test.zrn"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"model-bytes")
    info = record_model_hash("zernotest", root=root)
    assert info["model_bytes"] == len(b"model-bytes")
    assert len(info["model_sha256"]) == 64
    assert validate_catalog(root, check_models=True) == []


def test_gate_requires_version_bump_on_watched_change(tmp_path: Path):
    root = _make_root(tmp_path)
    catalog = load_catalog(root)
    base_map = {"zernotest": {"id": "zernotest", "version": "1.0.0"}}
    problems = gate.check_version_bumps(["modules/model.py"], catalog, base_map)
    assert problems and "версия" in problems[0]


def test_gate_accepts_bumped_version(tmp_path: Path):
    root = _make_root(tmp_path)
    bump("zernotest", "patch", "fix", root=root)
    catalog = load_catalog(root)
    base_map = {"zernotest": {"id": "zernotest", "version": "1.0.0"}}
    assert gate.check_version_bumps(["modules/model.py"], catalog, base_map) == []
