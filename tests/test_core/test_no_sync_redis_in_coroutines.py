"""В корутинах нет блокирующего обращения к Redis (P253).

**Что проверяем.** Синхронный клиент redis-py при первом обращении
соединяется с сервером и повторяет попытки с ретраями
(``connect_check_health`` → ``retry.call_with_retry``). Пока идёт connect,
поток петли **стоит**: другие корутины не идут, таймеры не срабатывают, а
очередь задач копится. Живой замер P253 (27.11 06:47) снял именно это:
держателем общего event-loop оказался поток, сидящий в
``redis/connection.py`` — то есть петлю держал не честный конкурент, а
блокирующее I/O внутри корутины.

**Два способа узнать правду.**

1. **Статика (этот файл).** Разбор дерева исходников: внутри ``async def``
   нельзя создавать sync-клиент Redis и нельзя звать функцию модуля, который
   работает через sync-клиент. Обход делается по AST, с разрешением имён
   (импорт функции, импорт модуля, локальная функция) и с исключением
   ``asyncio.to_thread(...)`` — там вызов уходит в поток, и блокировать
   поток петли он не может.
2. **Сторож в рантайме** (``utils/redis_guard.py``): синхронный Redis из
   корутины — отказ с текстом, а не тихая блокировка.

**Про остаток.** Класс ``NotificationsStorage`` (``modules/notifications/
storage.py``) — sync-клиент, который создают **внутри** async-обработчиков
(веб-панель уведомлений, отбор в волне). Он остаётся отдельной работой
(запись в P253), и пока он есть, из него тоже можно дойти до Redis из
корутины. Поэтому у сканера есть **белый список остатка**: он назван
явно, и тест падает, если появится что-то СВЕРХ него. Когда остаток
закроют — строка уйдёт из списка, и гейт станет строже.

Форма проверки — та же, что у остальных сторожей проекта: мало убедиться,
что «сейчас зелёно». Ловится **появление** нового места.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import pytest

ROOT = Path(__file__).resolve().parents[2]

#: Пакеты проекта. ``scripts/`` и ``infra/`` — не приложение (там живут
#: одноразовые пробы и обвязка юнитов), ``tests/`` — тесты.
PROJECT_PACKAGES = (
    "modules",
    "tasks",
    "utils",
    "config",
    "web",
    "database",
    "middleware",
    "monitoring",
    "gateway_mcp",
)

#: Места, где sync-Redis из корутины **ещё** есть. Каждая строка — файл и
#: что именно там достают; причина и что нужно — в P253 («Что осталось
#: открытым»).
#:
#: Пустой список означает «в проекте нет ни одного такого места» — и тогда
#: белый список надо удалить, чтобы гейт не разрешал забытое.
KNOWN_REMAINING: Set[Tuple[str, str]] = {
    # Веб-панель уведомлений: 13 обработчиков создают sync-клиент прямо в
    # корутине. Петля здесь — веб-приложения, а не общий цикл воркера, так
    # что это другой класс отказа (см. P253).
    ("web/api/notifications.py", "modules.notifications.storage.NotificationsStorage"),
}


# ---------------------------------------------------------------------------
# Разбор дерева
# ---------------------------------------------------------------------------


def _project_files() -> List[Path]:
    out: List[Path] = []
    for package in PROJECT_PACKAGES:
        base = ROOT / package
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "__pycache__"]
            for name in filenames:
                if name.endswith(".py"):
                    out.append(Path(dirpath) / name)
    return sorted(out)


def _module_name(path: Path) -> str:
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _uses_sync_redis(tree: ast.Module) -> bool:
    """Модуль работает через **синхронный** пакет redis.

    ``redis.asyncio`` — другой клиент (async), он поток петли не блокирует
    и в этот список не попадает.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "redis":
                    return True
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "redis":
                return True
            if module.startswith("redis.") and module != "redis.asyncio":
                return True
    return False


def _top_level_names(tree: ast.Module) -> Set[str]:
    """Имена функций и классов верхнего уровня модуля."""
    names: Set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
    return names


def _async_names(tree: ast.Module) -> Set[str]:
    return {node.name for node in tree.body if isinstance(node, ast.AsyncFunctionDef)}


#: Синхронные функции, которые внутри дотягиваются до sync-Redis (движок
#: MiniMax берёт слот вызова в Redis) или держат поток петли на процессе
#: CLI. Их нельзя звать из корутины напрямую — только через
#: ``asyncio.to_thread``.
#:
#: Имя — пара ``(модуль, функция)``: для функции того же модуля (пересказ
#: сводки) тоже — вызов идёт по короткому имени.
BLOCKING_ENGINE_CALLS: Set[Tuple[str, str]] = {
    ("modules.classifier.headless", "classify_posts"),
    ("modules.classifier.headless", "classify_chunk"),
    ("modules.classifier.headless", "chat"),
    ("modules.publisher.daily_digest", "summarize"),
    ("modules.publisher.rewriter", "rewrite_posts"),
    ("modules.publisher.rewriter", "rewrite_post"),
    ("modules.publisher.rewriter", "rewrite_batch"),
    ("modules.publisher.rewriter", "rewrite_batch_safe"),
}


class _Aliases(ast.NodeVisitor):
    """Кто на что ссылается: sync-алиасы redis, модули, импорты функций."""

    def __init__(self, sync_modules: Set[str]) -> None:
        self.redis_names: Set[str] = set()
        self.module_aliases: Dict[str, str] = {}
        self.from_imports: Dict[str, Tuple[str, str]] = {}
        self.sync_modules = sync_modules

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name == "redis":
                self.redis_names.add(alias.asname or "redis")
            elif alias.name.startswith("redis.") and alias.name != "redis.asyncio":
                self.redis_names.add(alias.asname or alias.name)
            elif alias.name.split(".")[0] in PROJECT_PACKAGES:
                self.module_aliases[alias.asname or alias.name.split(".")[0]] = alias.name
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ""
        if module == "redis" or (module.startswith("redis.") and module != "redis.asyncio"):
            for alias in node.names:
                self.redis_names.add(alias.asname or alias.name)
        elif module.split(".")[0] in PROJECT_PACKAGES:
            for alias in node.names:
                self.from_imports[alias.asname or alias.name] = (module, alias.name)
                # ``from modules import task_timings`` — привязка ПОДМОДУЛЯ.
                full = f"{module}.{alias.name}"
                if full in self.sync_modules:
                    self.module_aliases[alias.asname or alias.name] = full
        self.generic_visit(node)


def _dotted(node: ast.AST) -> Optional[str]:
    """``redis.Redis`` → ``"redis.Redis"``; ``не понятно`` → ``None``."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _is_to_thread_argument(node: ast.Call) -> bool:
    """Этот вызов — аргумент ``asyncio.to_thread(...)``?

    Там вызов уходит в отдельный поток, и поток петли он не блокирует.
    """
    func = node.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "to_thread"
        and isinstance(func.value, ast.Name)
        and func.value.id == "asyncio"
    )


class _AsyncCalls(ast.NodeVisitor):
    """Все вызовы внутри ``async def`` — с разрешением, куда они ведут."""

    def __init__(
        self,
        path: Path,
        aliases: _Aliases,
        own_module: str,
        sync_modules: Dict[str, Set[str]],
    ) -> None:
        self.path = path
        self.aliases = aliases
        self.own_module = own_module
        self.sync_modules = sync_modules
        self.hits: List[Tuple[str, str]] = []
        self._stack: List[str] = []

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._stack.append(node.name)
        self.generic_visit(node)
        self._stack.pop()

    def _resolve(self, node: ast.Call) -> List[str]:
        name = _dotted(node.func)
        if not name:
            return []
        parts = name.split(".")
        root = parts[0]

        # R1: прямой sync-клиент Redis создаётся прямо здесь.
        if root in self.aliases.redis_names and len(parts) >= 2:
            return [f"{name} (sync-клиент Redis)"]

        # R2: функция/класс модуля, который работает через sync-клиент.
        hit = self.aliases.from_imports.get(root)
        if hit and len(parts) == 1:
            module, original = hit
            if original in self.sync_modules.get(module, ()):  # type: ignore[operator]
                return [f"{module}.{original}"]
        module_alias = self.aliases.module_aliases.get(root)
        if module_alias and len(parts) >= 2:
            key = ".".join(parts[1:])
            if key in self.sync_modules.get(module_alias, ()):  # type: ignore[operator]
                return [f"{module_alias}.{key}"]
        # Локальная функция/класс того же модуля.
        own = self.sync_modules.get(self.own_module, ())
        if len(parts) == 1 and root in own:  # type: ignore[operator]
            return [f"{self.own_module}.{root}"]

        # R3: известные блокирующие вызовы движка.
        # ⚠️ Ключ в BLOCKING_ENGINE_CALLS — ПАРА (модуль, функция), и сравнение
        # идёт по паре. Раньше здесь стояло строковое сравнение
        # (``"модуль.функция" in BLOCKING_ENGINE_CALLS``) ⇒ оно никогда не
        # срабатывало, правило R3 было мёртвым: живой отказ 02.12 22:05
        # (пересказ сводки из корутины, P253) прошёл гейт незамеченным.
        if module_alias and len(parts) >= 2:
            key = ".".join(parts[1:])
            if (module_alias, key) in BLOCKING_ENGINE_CALLS:
                return [f"{module_alias}.{key}"]
        hit = self.aliases.from_imports.get(root)
        if hit and len(parts) == 1:
            module, original = hit
            if (module, original) in BLOCKING_ENGINE_CALLS:
                return [f"{module}.{original}"]
        # Локальная функция того же модуля (``summarize(...)``) — она тоже
        # может быть блокирующей: пересказ сводки тянет движок.
        if len(parts) == 1:
            if (self.own_module, root) in BLOCKING_ENGINE_CALLS:
                return [f"{self.own_module}.{root}"]
        return []

    def visit_Call(self, node: ast.Call) -> None:
        if self._stack and not _is_to_thread_argument(node):
            for target in self._resolve(node):
                self.hits.append((str(self.path.relative_to(ROOT)).replace("\\", "/"), target))
        self.generic_visit(node)


def _scan() -> List[Tuple[str, str]]:
    """Все места, где sync-Redis достают из корутины."""
    trees: Dict[Path, ast.Module] = {}
    sync_modules: Dict[str, Set[str]] = {}
    for path in _project_files():
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        trees[path] = tree
        if _uses_sync_redis(tree):
            names = _top_level_names(tree)
            # Асинхронные функции модуля не блокируют: sync-клиент внутри
            # них допустим только если он async (см. R1).
            sync_modules[_module_name(path)] = names - _async_names(tree)

    hits: List[Tuple[str, str]] = []
    for path, tree in trees.items():
        aliases = _Aliases(set(sync_modules))
        aliases.visit(tree)
        scanner = _AsyncCalls(path, aliases, _module_name(path), sync_modules)
        scanner.visit(tree)
        hits.extend(scanner.hits)
    return sorted(set(hits))


# ---------------------------------------------------------------------------
# Тесты
# ---------------------------------------------------------------------------


def test_no_sync_redis_from_coroutine_except_known_remaining() -> None:
    """В корутинах нет блокирующего обращения к Redis — кроме известного остатка.

    Проверка по списку, а не «сейчас зелёно»: гейт падает, когда появится
    **новое** место. Оставшийся остаток назван явно (``KNOWN_REMAINING``) —
    причина и что нужно описаны в P253.
    """
    hits = _scan()
    unexpected = [
        (where, target) for where, target in hits if (where, target) not in KNOWN_REMAINING
    ]
    assert (
        not unexpected
    ), "синхронный Redis из корутины — он блокирует поток петли (P253):\n" + "\n".join(
        f"  {where}: {target}" for where, target in unexpected
    )


def test_known_remaining_is_actually_still_present() -> None:
    """Белый список остатка не должен пухнуть: забытая строка — тоже гейт.

    Иначе «остаток» превращается в резиновую пробку: закрыли место, забыли
    убрать строку — и гейт молча разрешает всё новое.
    """
    hits = set(_scan())
    stale = sorted(entry for entry in KNOWN_REMAINING if entry not in hits)
    assert not stale, "остаток закрыт, но строка осталась в белом списке — убери её:\n" + "\n".join(
        f"  {where}: {target}" for where, target in stale
    )


def test_known_remaining_is_not_empty() -> None:
    """Пока остаток не пуст — он должен быть назван, а не спрятан.

    Тест-памятка: когда ``NotificationsStorage`` переедет на async-клиент,
    белый список опустеет, и этот тест напомнит удалить его совсем.
    """
    if not KNOWN_REMAINING:
        pytest.skip("остаток закрыт — белый список можно удалить")
    assert KNOWN_REMAINING, "остаток должен быть назван явно"


@pytest.mark.parametrize(
    "module_name",
    ["modules.minimax_capacity", "modules.wave_lock", "modules.task_timings"],
)
def test_sync_redis_modules_refuse_to_work_inside_a_coroutine(module_name: str) -> None:
    """Сторож: из корутины синхронный Redis — отказ, а не тихая блокировка.

    Три точки из P253: слот вызова CLI, замок волны, прибор длительностей.
    Отказ — с текстом, потому что молчаливая блокировка выглядит снаружи
    как «петля занята» (P253, 26.11: 47 отказов ленты хаба за сутки).
    """
    import importlib

    module = importlib.import_module(module_name)

    async def _from_coroutine() -> None:
        if module_name == "modules.minimax_capacity":
            module.lease()
        elif module_name == "modules.wave_lock":
            module.acquire("mi")
        else:
            module.record("some.task", 1.0)

    import asyncio

    with pytest.raises(RuntimeError, match="синхронный Redis из корутины запрещён"):
        asyncio.run(_from_coroutine())


def test_guard_allows_sync_redis_outside_a_coroutine() -> None:
    """Сторож не стреляет в обычный синхронный вызов.

    Иначе «защита» просто выключила бы механику: волна обязана брать замок
    района, а прибор — писать длительность, и оба делают это из потока
    воркера, а не из корутины.
    """
    import asyncio

    from utils.redis_guard import forbid_sync_redis

    forbid_sync_redis("просто проверка")  # вне петли — молча

    async def _inside() -> None:
        forbid_sync_redis("просто проверка")

    with pytest.raises(RuntimeError, match="синхронный Redis из корутины запрещён"):
        asyncio.run(_inside())
