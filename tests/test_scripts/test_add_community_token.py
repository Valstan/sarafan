"""Unit tests для ``scripts/add_community_token.py``.

Скрипт принимает значение community-ключа **только из файла** и наружу его не
выпускает — поэтому проверяем именно чистые решения: маску, отпечаток и разбор
прав, которые ВК отдаёт двумя разными формами.

Скрипт — CLI-утилита вне устанавливаемого пакета, грузим напрямую через
importlib (как ``test_activate_regions.py``).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

_spec = importlib.util.spec_from_file_location(
    "add_community_token", REPO_ROOT / "scripts" / "add_community_token.py"
)
add_community_token = importlib.util.module_from_spec(_spec)
sys.modules["add_community_token"] = add_community_token
_spec.loader.exec_module(add_community_token)


def test_mask_never_shows_whole_token():
    token = "vk1.abcdefghijklmnopqrstuvwxyz"
    masked = add_community_token.mask(token)
    assert token not in masked
    assert masked.startswith("vk1.abc")
    assert masked.endswith("wxyz")


def test_mask_of_short_value_is_opaque():
    assert add_community_token.mask("short") == "<короткий>"
    assert add_community_token.mask("") == "<короткий>"


def test_fingerprint_is_stable_and_short():
    token = "vk1.abcdefghijklmnopqrstuvwxyz"
    fp = add_community_token.fingerprint(token)
    assert len(fp) == 8
    assert fp == add_community_token.fingerprint(token)
    assert fp != add_community_token.fingerprint(token + "x")


def test_parse_permissions_from_dict_form():
    payload = {"response": {"permissions": {"messages": 1, "wall": 1}}}
    assert add_community_token.parse_permissions(payload) == ["messages", "wall"]


def test_parse_permissions_from_list_form():
    payload = {"response": {"permissions": [{"name": "wall"}, {"type": "messages"}]}}
    assert add_community_token.parse_permissions(payload) == ["messages", "wall"]


def test_parse_permissions_of_empty_answer():
    assert add_community_token.parse_permissions({}) == []
