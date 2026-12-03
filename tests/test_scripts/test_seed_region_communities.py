"""Unit tests for ``scripts/seed_region_communities.py``.

Покрываем чистую функцию ``_split_by_community_confirmation`` — решение, кого
отсеять как не-сообщество (личный профиль / удалённый id) по подтверждённому
VK-множеству. Это seed-ветка защиты от протечки личных профилей в пул (парная
к фиксу ``_harvest_repost_owner_ids`` в discovery, brain 2026-06-30).

Скрипт — CLI-утилита вне устанавливаемого пакета, грузим напрямую через
importlib (как в ``tests/test_scripts/test_discover_scan.py``). Тяжёлые импорты
(БД / VK) в сидере ленивые — модуль-левел безопасен.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

_spec = importlib.util.spec_from_file_location(
    "seed_region_communities", REPO_ROOT / "scripts" / "seed_region_communities.py"
)
seed = importlib.util.module_from_spec(_spec)
sys.modules["seed_region_communities"] = seed
_spec.loader.exec_module(seed)


def _item(vk_abs: int, name: str = "grp"):
    return {"vk_abs": vk_abs, "category": "novost", "name": name, "screen_name": None}


def test_split_none_confirmed_keeps_all():
    """Валидация недоступна (None) → отсева нет, обратная совместимость."""
    parsed = [_item(111), _item(222)]
    keep, dropped = seed._split_by_community_confirmation(parsed, None)
    assert [p["vk_abs"] for p in keep] == [111, 222]
    assert dropped == []


def test_split_drops_ids_not_confirmed_as_community():
    """Личный профиль (333 не подтверждён VK как сообщество) отсеивается."""
    parsed = [_item(111), _item(222), _item(333, "личный профиль")]
    keep, dropped = seed._split_by_community_confirmation(parsed, {111, 222})
    assert [p["vk_abs"] for p in keep] == [111, 222]
    assert [p["vk_abs"] for p in dropped] == [333]


def test_split_empty_confirmed_drops_everything():
    """Пустое подтверждённое множество (VK ничего не признал сообществом) →
    ничего не сеем."""
    parsed = [_item(111), _item(222)]
    keep, dropped = seed._split_by_community_confirmation(parsed, set())
    assert keep == []
    assert [p["vk_abs"] for p in dropped] == [111, 222]


def test_split_empty_input():
    assert seed._split_by_community_confirmation([], {111}) == ([], [])
    assert seed._split_by_community_confirmation([], None) == ([], [])


def test_confirmed_ids_empty_input_returns_empty_set_without_vk():
    """Пустой вход id → пустое множество, VK не трогаем (возврат set, не None)."""
    assert seed._confirmed_community_ids([], token="любой") == set()
    assert seed._confirmed_community_ids([0, 0], token="любой") == set()


# ---------------------------------------------------------------------------
# Живой токен (03.12: отозванный токен выбивал весь пул в «не сообщества»)
# ---------------------------------------------------------------------------


class TestWorkingToken:
    """Сидер берёт **рабочий** токен, а не «первый непустой».

    **Класс отказа.** На боевой машине ``VK_TOKEN_VALSTAN`` отозван (VK error 5),
    а ``VKClient`` глотает ошибку и отдаёт пустой список. Отозванный токен
    выглядит как «ни одной группы не подтверждено» — и пул молча уходил в
    «не сообщества» целиком (dry-run: «skipped (не сообщество): 45»). Кандидаты
    были живые — токен был мёртв.
    """

    def test_probe_reports_dead_token(self, monkeypatch):
        """Отозванный токен виден как отказ, а не как «пустое подтверждение»."""
        monkeypatch.setattr(
            seed,
            "_probe_vk_token",
            lambda token: (False, "VK error 5: User authorization failed"),
        )
        alive, reason = seed._probe_vk_token("dead")
        assert alive is False
        assert "error 5" in reason

    def test_working_token_skips_dead_one(self, monkeypatch):
        """Мёртвый токен пропускается, рабочий берётся."""
        import config.runtime as runtime

        monkeypatch.setattr(
            runtime,
            "VK_TOKENS",
            {"VALSTAN": "dead-token", "VITA": "good-token"},
            raising=False,
        )
        monkeypatch.setattr(
            seed,
            "_probe_vk_token",
            lambda token: (token == "good-token", "жив" if token == "good-token" else "error 5"),
        )
        token, report = seed._working_vk_token()
        assert token == "good-token"
        assert "VITA" in report

    def test_no_working_token_is_reported(self, monkeypatch):
        """Рабочих токенов нет → сидер обязан остановиться, а не сеять молча."""
        import config.runtime as runtime

        monkeypatch.setattr(runtime, "VK_TOKENS", {"VALSTAN": "dead"}, raising=False)
        monkeypatch.setattr(seed, "_probe_vk_token", lambda token: (False, "error 5"))
        token, report = seed._working_vk_token()
        assert token is None
        assert "рабочий токен не найден" in report
        assert "VALSTAN" in report


# ---------------------------------------------------------------------------
# Гейт «свой район или не его» (P229)
# ---------------------------------------------------------------------------


class _Verdict:
    """Заглушка вердикта разбора (у настоящего — dataclass GroupVerdict)."""

    def __init__(self, verdict: str):
        self.verdict = verdict
        self.is_foreign = verdict == "foreign"
        self.is_unknown = verdict == "unknown"


def test_partition_keeps_own_and_unknown_but_drops_foreign():
    """Кандидат из чужого района в пул не попадает; «не знаю» — попадает."""
    parsed = [_item(111), _item(222), _item(333)]
    verdicts = {
        111: _Verdict("own"),
        222: _Verdict("foreign"),
        333: _Verdict("unknown"),
    }
    keep, foreign, unknown = seed.partition_by_locality(parsed, verdicts)
    assert [p["vk_abs"] for p in keep] == [111, 333]
    assert [p["vk_abs"] for p in foreign] == [222]
    assert [p["vk_abs"] for p in unknown] == [333]


def test_partition_without_verdicts_keeps_everything():
    """Разбора не было (нет VK-токена) → гейт молчит, засев идёт как раньше."""
    parsed = [_item(111), _item(222)]
    keep, foreign, unknown = seed.partition_by_locality(parsed, {})
    assert [p["vk_abs"] for p in keep] == [111, 222]
    assert foreign == []
    assert unknown == []
