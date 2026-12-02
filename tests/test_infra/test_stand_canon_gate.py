"""Гейт живого контура: памятки выкатки не должны описывать удалённый VPS.

**Класс отказа.** После переезда (26.11) боевой контур — локальная
Windows-машина владельца, а боевого VPS больше нет (бокс удалён 30.11).
Канон при этом продолжал описывать выкатку на тот бокс: ``systemctl`` по
SSH-алиасу ``sarafan``, корень ``~/SETKA``, ``git pull`` через SSH. Агент,
выполняющий релиз по такой памятке, тратит ход в никуда, а читатель канона
принимает несуществующий прод за факт.

**Что держит этот тест.**

1. **Текущий канон — зелёный.** Живые памятки выкатки
   (``.claude/commands/reliz.md``, ``.claude/commands/close_session.md``,
   ``docs/OPERATIONS.md``, ``docs/START_HERE.md``) не содержат следов
   удалённого контура и содержат следы живого.
2. **Подставленный устаревший фрагмент — красный.** Сканер ловит именно тот
   класс, который вернулся бы при правке канона: команду выкатки на VPS.
3. **Вырезанный живой контур — тоже красный.** Чёрный список без белого
   проходит пустой файл; белый список это ловит.
4. **Порядок шагов выкатки — проверяется.** «Код → миграции → перезапуск →
   health → замер» — это контракт, а не оформление.

Проверка идёт через сам гейт (``scripts/stand_canon_gate.py``), а не через
его внутренности: тест проверяет поведение, а не устройство. Гейт
подключён к pre-commit (``.pre-commit-config.yaml``) — иначе он был бы
совещательным советом, который никто не читает.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import stand_canon_gate as gate  # noqa: E402

STALE_FRAGMENT = '\nssh sarafan "cd ~/SETKA && git pull --ff-only origin main"\n'


def _problems_for(rel: str, text: str) -> list[str]:
    """Все нарушения гейта для одного файла."""
    return gate.scan_text(rel, text) + gate.check_required(rel, text)


def _copy_scope_to(tmp_path: Path) -> None:
    """Скопировать проверяемые памятки во временный каталог."""
    for rel in gate.DEFAULT_SCOPE:
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((REPO_ROOT / rel).read_text(encoding="utf-8"), encoding="utf-8")


class TestCurrentCanonIsClean:
    """Живой канон проходит гейт."""

    def test_gate_is_green_on_current_canon(self) -> None:
        """Ни одна живая памятка выкатки не описывает удалённый VPS."""
        problems = gate.check_files(
            [REPO_ROOT / rel for rel in gate.DEFAULT_SCOPE], gate.DEFAULT_SCOPE
        )
        assert not problems, "живой канон не проходит гейт:\n" + "\n".join(problems)

    def test_gate_exit_code_is_zero_on_current_canon(self) -> None:
        """Скрипт гейта отвечает 0 на текущем каноне (а не «не смог посмотреть»)."""
        assert gate.main([]) == 0

    def test_scoped_files_exist(self) -> None:
        """Гейт проверяет файлы, которые существуют: иначе он молчал бы вхолостую."""
        for rel in gate.DEFAULT_SCOPE:
            assert (REPO_ROOT / rel).is_file(), f"в области проверки гейта нет файла: {rel}"

    def test_exempt_files_stay_exempt(self) -> None:
        """REMOTE_ACCESS.md и AGENTS.md вне области: правило «прод только по SSH» живёт."""
        for rel in ("docs/REMOTE_ACCESS.md", "AGENTS.md"):
            assert rel not in gate.DEFAULT_SCOPE, (
                f"{rel} вне области проверки гейта: правило «прод только по SSH» "
                "для будущего прода переписывать нельзя"
            )


class TestPlantedStaleFragmentFails:
    """Подставленный устаревший фрагмент даёт красный гейт."""

    def test_systemctl_command_is_caught(self) -> None:
        text = "Перезапуск: `sudo systemctl restart setka-celery-worker`\n"
        problems = _problems_for(".claude/commands/reliz.md", text)
        assert problems, "systemctl в памятке выкатки не пойман"
        assert "systemd-unit" in problems[0]

    def test_ssh_pull_to_vps_is_caught(self) -> None:
        text = 'ssh sarafan "cd ~/SETKA && git pull --ff-only origin main"\n'
        problems = _problems_for(".claude/commands/reliz.md", text)
        assert problems, "выкатка по SSH на VPS не поймана"
        assert any("vps-deploy-root" in p or "ssh-to-vps" in p for p in problems)

    def test_plain_ssh_to_vps_is_caught(self) -> None:
        text = "Проверка живости: ssh -o ConnectTimeout=10 sarafan " '"systemctl is-active setka"\n'
        problems = _problems_for(".claude/commands/reliz.md", text)
        assert problems, "SSH к удалённому боксу не пойман"

    def test_git_pull_over_ssh_is_caught(self) -> None:
        text = 'Код: ssh sarafan "git pull origin main"\n'
        problems = _problems_for(".claude/commands/reliz.md", text)
        assert problems, "git pull по SSH не пойман"
        assert any("git-pull-over-ssh" in p for p in problems)

    def test_planted_fragment_in_reliz_makes_gate_red(self, tmp_path: Path) -> None:
        """Красный гейт на подставленном фрагменте — целиком, через main().

        Фрагмент подставляется в **копию** памятки во временном каталоге:
        гейту всё равно, где файл лежит, но трогать рабочее дерево тест не
        должен — упавший тест иначе оставил бы канон с выдуманной командой
        выкатки.
        """
        _copy_scope_to(tmp_path)

        reliz = tmp_path / ".claude" / "commands" / "reliz.md"
        reliz.write_text(reliz.read_text(encoding="utf-8") + STALE_FRAGMENT, encoding="utf-8")

        assert (
            gate.main(["--root", str(tmp_path)]) == 1
        ), "гейт не покраснел на подставленном устаревшем фрагменте"

        # Откат фрагмента — гейт снова зелёный (проверка обратима).
        reliz.write_text(
            (REPO_ROOT / ".claude" / "commands" / "reliz.md").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        assert (
            gate.main(["--root", str(tmp_path)]) == 0
        ), "после отката фрагмента гейт обязан снова стать зелёным"


class TestMissingLiveContourFails:
    """Вырезанный живой контур ловится белым списком."""

    def test_missing_ports_fail_the_gate(self) -> None:
        text = "# Операции\n\nЗдесь ничего про порты.\n"
        problems = _problems_for("docs/OPERATIONS.md", text)
        assert problems, "вырезанные следы живого контура не пойманы"
        assert any("5433" in p for p in problems)

    def test_missing_release_steps_fail_the_gate(self) -> None:
        text = "# Релиз\n\nОдна строка без шагов.\n"
        problems = _problems_for(".claude/commands/reliz.md", text)
        assert problems, "вырезанные шаги выкатки не пойманы"

    def test_step_order_is_checked(self) -> None:
        """Порядок «код → миграции → перезапуск → health → замер» — контракт."""
        text = (
            "# Релиз\n"
            "git pull\n"
            "applied_migrations\n"
            "stop-unit.ps1\n"
            "127.0.0.1:8000/api/health/full\n"
            "local_status.py\n"
        )
        assert not gate.check_step_order(".claude/commands/reliz.md", text)

        scrambled = (
            "# Релиз\n"
            "local_status.py\n"
            "127.0.0.1:8000/api/health/full\n"
            "stop-unit.ps1\n"
            "applied_migrations\n"
            "git pull\n"
        )
        problems = gate.check_step_order(".claude/commands/reliz.md", scrambled)
        assert problems, "нарушенный порядок шагов выкатки не пойман"


class TestSessionMemosAreInScope:
    """Стартовая и проверочная памятки — тоже живые памятки выкатки.

    **Класс отказа.** `start.md` и `check.md` вели probe прод-бокса по SSH-алиасу
    и systemctl. Бокс удалён 30.11 — значит, первая же сессия на этой машине
    читала «прод не отвечает» вместо «прод описан неверно», и агент тратил ход
    на диагностику несуществующего сервера. Стартовая процедура — первое, что
    читает агент, поэтому её нельзя оставлять вне области гейта.
    """

    def test_session_memos_are_scoped(self) -> None:
        for rel in (".claude/commands/start.md", ".claude/commands/check.md"):
            assert rel in gate.DEFAULT_SCOPE, f"{rel} вне области гейта живого контура"

    def test_memos_carry_live_contour_traces(self) -> None:
        """В обеих памятках остались следы живого контура."""
        for rel in (".claude/commands/start.md", ".claude/commands/check.md"):
            text = (REPO_ROOT / rel).read_text(encoding="utf-8")
            assert not gate.check_required(rel, text), f"{rel}: потеряны следы живого контура"

    def test_planted_dead_prod_in_start_makes_gate_red(self, tmp_path: Path) -> None:
        """Подставленный в start.md кусок прод-бокса ловится гейтом."""
        _copy_scope_to(tmp_path)
        start = tmp_path / ".claude" / "commands" / "start.md"
        start.write_text(
            start.read_text(encoding="utf-8")
            + "\nПроба: ssh sarafan 'systemctl is-active setka'\n",
            encoding="utf-8",
        )
        assert gate.main(["--root", str(tmp_path)]) == 1


class TestGateIsRegisteredAsAGate:
    """Гейт подключён к pre-commit: иначе он остаётся советом."""

    def test_precommit_registers_the_gate(self) -> None:
        config = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
        assert "scripts/stand_canon_gate.py" in config, (
            "гейт живого контура не подключён к pre-commit — " "его не запустит ни один коммит"
        )
