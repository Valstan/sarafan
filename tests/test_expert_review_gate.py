"""Гейт «разбор обязателен»: сторож на то, ради чего он заведён.

Канон экспертов живёт в `AGENTS.md`, `docs/EXPERTS.md`, `docs/INTAKE.md` — и
проверяется на согласованность (`scripts/brain_gate.py`). Но **наличие разбора**
не проверял никто: канон на месте, реестр на месте, гейты зелёные — а разборов
нет с 30.11. Класс отказа молчаливый, потому что «разбора нет» неотличимо от
«задание ещё не начали».

Гвозди этого файла:

* `test_real_reviews_pass_validation` — главная проверка: разборы, которые уже
  лежат в репозитории, настоящие (шапка, разделы, видимые роли). Правило,
  которое краснеет на собственных разборах проекта, — не правило, а придирка;
* `test_code_change_without_review_is_caught` — правка кода без разбора не
  проходит молча, и гейт называет виновника;
* `test_corrupted_review_is_caught` — разбор есть, но он не разбор: гейт
  называет, чего не хватает;
* `test_docs_only_change_needs_no_review` — исключения узкие: документация
  разбора не требует, но и «всё подряд» исключением не считается;
* `test_whitespace_only_change_is_mechanical` — механическое изменение
  содержания не меняет и разбора не требует;
* `test_missing_canon_section_is_not_success` — «не смог посмотреть» обязано
  отличаться от «сошлось» (G375).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from scripts import expert_review_gate

REPO_ROOT = Path(__file__).resolve().parents[1]

#: Канон с разделом исключений — на каждый случай свой список.
CANON_WITH_EXCEPTIONS = """
# Реестр

### 8.2. Исключения: кому разбор не нужен

| Путь | Почему исключён |
|---|---|
| `docs/**` | документация проекта: правит словами, поведение продукта не меняет |
| `mailbox/**` | операционная переписка: письма о находках, а не изменения проекта |
| `*.md` | корневые документы проекта: `AGENTS.md`, `README.md` |
"""

#: Канон без раздела с исключениями — читать правило нечем.
CANON_WITHOUT_EXCEPTIONS = """
# Реестр

## 8. Куда писать опыт

| Что нашли | Куда писать |
|---|---|
| Опыт задания | `docs/experts/` |
"""

#: Настоящий разбор по шаблону `docs/INTAKE.md` §4 — сложная задача.
GOOD_REVIEW = """# Разбор задания: пример (2026-12-03)

**Промт:** раздел КАРМАНА «SARAFAN», промт #1116 (зачитка владельца)
**Маршрут:** сложная задача

## Разбор (координатор)

- **Суть:** пример разбора для тестов.

## Что уже знаем по теме (опыт проекта)

- Ничего.

## Факты (разведчик)

- Факты со ссылками.

## Совет

### Кого позвали и почему столько

- `[нужность]` — разбор нужен.

### Решение совета

- Решение.

## План

1. Шаг.

## Что сделал программист

- Файлы.

## Вердикт критика

- `[критик]` Всё сделано.

## Стенд (тестер)

| Ситуация | Результат |
|---|---|
| Проверка | решает задачу |

## Приёмка

- PR: #1 · гейт: pre-commit / pytest / CI
"""

#: Тот же разбор, но простая задача: разведка и совет не собирались.
GOOD_REVIEW_SIMPLE = (
    GOOD_REVIEW.replace("**Маршрут:** сложная задача", "**Маршрут:** простая задача")
    .replace("## Факты (разведчик)\n\n- Факты со ссылками.\n\n", "")
    .replace("- `[нужность]` — разбор нужен.", "- **Совет не собирался** — задача простая.")
)


def run(*argv) -> int:
    old = sys.argv
    sys.argv = ["expert_review_gate.py", *argv]
    try:
        return expert_review_gate.main()
    finally:
        sys.argv = old


def exceptions() -> list:
    """Исключения из канона тестов (без чтения настоящего репозитория)."""
    return expert_review_gate.parse_exceptions(CANON_WITH_EXCEPTIONS)


@pytest.fixture
def tree(tmp_path):
    """Макет дерева с одним настоящим разбором."""
    experts = tmp_path / "docs" / "experts"
    experts.mkdir(parents=True)
    review = experts / "2026-12-03-primer.md"
    review.write_text(GOOD_REVIEW, encoding="utf-8")
    return tmp_path


def git(root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=str(root), capture_output=True, text=True, encoding="utf-8"
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


@pytest.fixture
def git_repo(tmp_path):
    """Настоящий временный git-репозиторий: коммит, база и ветка."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", ".")
    git(root, "config", "user.email", "gate@example.test")
    git(root, "config", "user.name", "gate")
    (root / "modules").mkdir()
    (root / "modules" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "note.md").write_text("# заметка\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    git(root, "branch", "-M", "main")
    git(root, "checkout", "-qb", "feature")
    return root


class TestSound:
    def test_code_change_with_review_passes(self, tree):
        """Позитивный кейс: разбор есть — гейт зелёный."""
        changed = ["modules/app.py", "docs/experts/2026-12-03-primer.md"]
        problems = expert_review_gate.check_change(changed, changed, tree, exceptions())
        assert problems == []

    def test_docs_only_change_needs_no_review(self, tree):
        """Правка только документации разбора не требует."""
        changed = ["docs/note.md"]
        problems = expert_review_gate.check_change(changed, changed, tree, exceptions())
        assert problems == []

    def test_real_reviews_pass_validation(self):
        """Разборы, уже лежащие в репозитории, настоящие.

        Правило, которое краснеет на собственных разборах проекта, — не
        правило, а придирка: чинить придётся не код, а канон.
        """
        experts_dir = REPO_ROOT / "docs" / "experts"
        reviews = sorted(
            path
            for path in experts_dir.glob("*.md")
            if expert_review_gate.is_review_name(f"docs/experts/{path.name}")
        )
        assert reviews, "в репозитории нет ни одного разбора — правило нечем проверять"
        for path in reviews:
            text = path.read_text(encoding="utf-8")
            assert expert_review_gate.validate_review(f"docs/experts/{path.name}", text) == []

    def test_real_canon_has_exceptions(self):
        """Настоящий канон содержит список исключений — правило читается."""
        canon = (REPO_ROOT / "docs" / "EXPERTS.md").read_text(encoding="utf-8")
        parsed = expert_review_gate.parse_exceptions(canon)
        assert parsed
        patterns = {exception.pattern for exception in parsed}
        assert "docs/**" in patterns


class TestCatches:
    def test_code_change_without_review_is_caught(self, tree):
        """Правка кода без разбора — и гейт называет виновника."""
        changed = ["modules/app.py"]
        problems = expert_review_gate.check_change(changed, changed, tree, exceptions())
        assert problems
        assert "modules/app.py" in problems[0]
        assert "docs/experts/" in problems[0]

    def test_corrupted_review_is_caught(self, tree):
        """Разбор есть, но он не разбор — гейт говорит, чего не хватает."""
        path = tree / "docs" / "experts" / "2026-12-03-primer.md"
        path.write_text(GOOD_REVIEW.replace("## Вердикт критика", "## Ответ"), encoding="utf-8")
        changed = ["modules/app.py", "docs/experts/2026-12-03-primer.md"]
        problems = expert_review_gate.check_change(changed, changed, tree, exceptions())
        assert problems
        assert any("Вердикт критика" in problem for problem in problems)

    def test_review_without_route_is_caught(self, tree):
        path = tree / "docs" / "experts" / "2026-12-03-primer.md"
        path.write_text(GOOD_REVIEW.replace("**Маршрут:** сложная задача\n", ""), encoding="utf-8")
        changed = ["modules/app.py", "docs/experts/2026-12-03-primer.md"]
        problems = expert_review_gate.check_change(changed, changed, tree, exceptions())
        assert problems
        assert any("Маршрут" in problem for problem in problems)

    def test_complex_review_without_scout_is_caught(self, tree):
        """Сложная задача без разведки — это не приёмка по канону."""
        path = tree / "docs" / "experts" / "2026-12-03-primer.md"
        text = GOOD_REVIEW.replace("## Факты (разведчик)\n\n- Факты со ссылками.\n\n", "")
        path.write_text(text, encoding="utf-8")
        changed = ["modules/app.py", "docs/experts/2026-12-03-primer.md"]
        problems = expert_review_gate.check_change(changed, changed, tree, exceptions())
        assert problems
        assert any("развед" in problem.lower() for problem in problems)

    def test_complex_review_without_council_mark_is_caught(self, tree):
        """Совет без меток ролей — монолог, а не совет."""
        path = tree / "docs" / "experts" / "2026-12-03-primer.md"
        text = GOOD_REVIEW.replace("- `[нужность]` — разбор нужен.", "- Совет прошёл.")
        path.write_text(text, encoding="utf-8")
        changed = ["modules/app.py", "docs/experts/2026-12-03-primer.md"]
        problems = expert_review_gate.check_change(changed, changed, tree, exceptions())
        assert problems
        assert any("совета" in problem for problem in problems)

    def test_deleted_review_is_caught(self, tree):
        """Разбор удалён в этой же правке — разбор всё равно обязателен."""
        (tree / "docs" / "experts" / "2026-12-03-primer.md").unlink()
        changed = ["modules/app.py", "docs/experts/2026-12-03-primer.md"]
        problems = expert_review_gate.check_change(changed, changed, tree, exceptions())
        assert problems
        assert any("нет на диске" in problem for problem in problems)

    def test_simple_review_is_allowed(self, tree):
        """Простая задача: разведка не нужна, совет записан как «не собирался»."""
        path = tree / "docs" / "experts" / "2026-12-03-primer.md"
        path.write_text(GOOD_REVIEW_SIMPLE, encoding="utf-8")
        changed = ["modules/app.py", "docs/experts/2026-12-03-primer.md"]
        problems = expert_review_gate.check_change(changed, changed, tree, exceptions())
        assert problems == []


class TestExceptions:
    """Исключения узкие: «всё подряд» исключением не считается."""

    @pytest.mark.parametrize(
        "path",
        [
            "docs/PROJECT_LENS.md",
            "docs/pending/P265-note.md",
            "docs/experts/2026-12-03-primer.md",
            "mailbox/to-brain/2026-12-03-letter.md",
            "AGENTS.md",
            "README.md",
        ],
    )
    def test_excepted_paths(self, path):
        assert expert_review_gate.is_excepted(path, exceptions()) is not None

    @pytest.mark.parametrize(
        "path",
        [
            "modules/app.py",
            "tasks/celery_app.py",
            "web/api/regions.py",
            "scripts/deploy.py",
            "tests/test_app.py",
            "main.py",
            "docs_not_a_dir/app.py",
        ],
    )
    def test_not_excepted_paths(self, path):
        assert expert_review_gate.is_excepted(path, exceptions()) is None

    def test_root_pattern_does_not_match_nested(self):
        """``*.md`` — это корневые документы, а не любой markdown в проекте."""
        assert expert_review_gate.is_excepted("AGENTS.md", exceptions()) is not None
        assert expert_review_gate.is_excepted("web/templates/x.md", exceptions()) is None


class TestMechanical:
    """Механическое изменение содержания не меняет — обсуждать нечего."""

    def test_whitespace_only_change_is_mechanical(self, git_repo):
        (git_repo / "modules" / "app.py").write_text("VALUE = 1   \n", encoding="utf-8")
        git(git_repo, "add", "-A")
        changes = expert_review_gate.change_set(git_repo, "main")
        assert changes.all == ["modules/app.py"]
        assert changes.meaningful == []

    def test_content_change_is_meaningful(self, git_repo):
        (git_repo / "modules" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        git(git_repo, "add", "-A")
        changes = expert_review_gate.change_set(git_repo, "main")
        assert changes.meaningful == ["modules/app.py"]

    def test_mode_only_change_is_mechanical(self, git_repo):
        """Смена только режима файла — механическое изменение.

        Проверяется то, что важно для гейта: разбор такой правки **не**
        требует. В списке изменённых файл при этом может и не появиться: на
        Linux рабочее дерево сохраняет права как были, и дифф пуст, — поэтому
        утверждение про сам список платформенно-зависимо и здесь не делается.
        """
        git(git_repo, "update-index", "--chmod=+x", "modules/app.py")
        changes = expert_review_gate.change_set(git_repo, "main")
        assert "modules/app.py" not in changes.meaningful


class TestCannotLook:
    def test_missing_canon_section_is_not_success(self, tmp_path, monkeypatch):
        """Канон без списка исключений — это код 2, а не «сошлось»."""
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs" / "EXPERTS.md").write_text(CANON_WITHOUT_EXCEPTIONS, encoding="utf-8")
        assert run("--root", str(tmp_path)) == 2

    def test_missing_root_is_not_success(self, tmp_path):
        assert run("--root", str(tmp_path / "nope")) == 2

    def test_missing_base_is_not_success(self, tree, monkeypatch):
        """Базы для сравнения нет — сказать «разбор нужен или не нужен» нечем."""
        (tree / "docs" / "EXPERTS.md").write_text(CANON_WITH_EXCEPTIONS, encoding="utf-8")
        monkeypatch.setattr(expert_review_gate, "DEFAULT_BASES", ())
        monkeypatch.delenv("EXPERT_GATE_BASE", raising=False)
        assert run("--root", str(tree)) == 2
