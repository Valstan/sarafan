"""Гейт потолков служебных файлов памяти: потолок, который никто не проверяет, — не потолок.

**Класс отказа.** Решение владельца от 30.11 подняло потолки служебных файлов
памяти (handoff, индекс PENDING, журнал закрытого) и разошлось по проектам —
с требованием поднять их **и держать сторожем**. Без сторожа потолок остаётся
пожеланием: файл растёт, пока кто-то не посмотрит, и «мы подняли потолок»
оказывается правдой только на бумаге.

**Что держит этот тест.**

1. **Текущий канон — зелёный.** Реальные файлы проекта в потолке, гейт отвечает 0.
2. **Переполнение — красный.** Стикер больше 16 КБ и журнал закрытого больше
   300 КБ ловятся, и в сообщении сказано, **куда переносить**, а не только
   «уменьшите».
3. **Страховка 64 КБ на месте.** Файл, перешагнувший и стикер, и страховку,
   всё равно красный — граница формы не отменяет границу файла.
4. **«Не смог посмотреть» ≠ «сошлось».** Отсутствующий файл — код 2 и сообщение,
   а не тихий ноль.

Проверка идёт через сам гейт (``scripts/memory_ceilings_gate.py``): тест
проверяет поведение, а не устройство.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import memory_ceilings_gate as gate  # noqa: E402


def _make_tree(tmp_path: Path, *, handoff_bytes: int, closed_bytes: int) -> Path:
    """Дерево с файлами заданного размера (байты — «ы» и пробелы)."""
    (tmp_path / "docs" / "pending").mkdir(parents=True, exist_ok=True)
    (tmp_path / "docs" / "SESSION_HANDOFF.md").write_text(
        "ы" * handoff_bytes, encoding="utf-8"
    )
    (tmp_path / "docs" / "pending" / "CLOSED.md").write_text(
        "ы" * closed_bytes, encoding="utf-8"
    )
    return tmp_path


class TestCurrentCanonIsGreen:
    """Реальные файлы проекта в потолке."""

    def test_gate_exit_code_is_zero_on_current_canon(self) -> None:
        assert gate.main([]) == 0

    def test_no_problems_on_current_canon(self) -> None:
        result = gate.check_limits(REPO_ROOT)
        assert not result.problems, "текущие файлы памяти не в потолке:\n" + "\n".join(
            result.problems
        )
        assert not result.missing, "часть файлов памяти не посмотрена:\n" + "\n".join(
            result.missing
        )

    def test_handoff_is_a_sticker_not_a_journal(self) -> None:
        """handoff — стикер: 16 КБ (мандат brain 30.11)."""
        size = (REPO_ROOT / "docs" / "SESSION_HANDOFF.md").stat().st_size
        assert size <= gate.HANDOFF_STICKER_MAX_BYTES, (
            f"handoff {size} Б > {gate.HANDOFF_STICKER_MAX_BYTES} Б — "
            "перенеси содержимое в PENDING/ADR, стикер должен оставаться стикером"
        )

    def test_closed_log_within_ceiling(self) -> None:
        size = (REPO_ROOT / "docs" / "pending" / "CLOSED.md").stat().st_size
        assert size <= gate.CLOSED_MAX_BYTES


class TestOverflowIsRed:
    """Переполнение ловится, и сказано, куда переносить."""

    def test_sticker_overflow_is_red(self, tmp_path: Path) -> None:
        root = _make_tree(
            tmp_path,
            handoff_bytes=gate.HANDOFF_STICKER_MAX_BYTES + 1,
            closed_bytes=10,
        )
        assert gate.main(["--root", str(root)]) == 1

    def test_sticker_overflow_message_names_the_destination(self, tmp_path: Path) -> None:
        root = _make_tree(
            tmp_path,
            handoff_bytes=gate.HANDOFF_STICKER_MAX_BYTES + 1,
            closed_bytes=10,
        )
        result = gate.check_limits(root)
        assert result.problems
        joined = "\n".join(result.problems)
        assert "SESSION_HANDOFF.md" in joined
        assert "PENDING_FOLLOWUPS.md" in joined, "сказано, куда переносить, а не только «уменьшите»"

    def test_closed_log_overflow_is_red(self, tmp_path: Path) -> None:
        root = _make_tree(
            tmp_path,
            handoff_bytes=10,
            closed_bytes=gate.CLOSED_MAX_BYTES + 1,
        )
        assert gate.main(["--root", str(root)]) == 1

    def test_hard_ceiling_also_red_when_sticker_limit_is_bypassed(self, tmp_path: Path) -> None:
        """Страховка 64 КБ работает, даже если правило формы ослабили."""
        root = _make_tree(
            tmp_path,
            handoff_bytes=gate.HANDOFF_HARD_MAX_BYTES + 1,
            closed_bytes=10,
        )
        result = gate.check_limits(root)
        assert any(
            str(gate.HANDOFF_HARD_MAX_BYTES) in p for p in result.problems
        ), "страховка 64 КБ не сработала"


class TestFailureToLookIsNotSuccess:
    """«Не смог посмотреть» ≠ «сошлось»."""

    def test_missing_file_returns_code_two(self, tmp_path: Path) -> None:
        root = tmp_path / "empty"
        root.mkdir()
        assert gate.main(["--root", str(root)]) == 2

    def test_missing_root_returns_code_two(self, tmp_path: Path) -> None:
        assert gate.main(["--root", str(tmp_path / "nope")]) == 2

    def test_missing_file_is_reported(self, tmp_path: Path) -> None:
        root = _make_tree(tmp_path, handoff_bytes=10, closed_bytes=10)
        (root / "docs" / "pending" / "CLOSED.md").unlink()
        result = gate.check_limits(root)
        assert any("CLOSED.md" in p for p in result.missing)
        assert not result.problems, "отсутствие файла — не «превышение потолка», это другое"
        assert gate.main(["--root", str(root)]) == 2
