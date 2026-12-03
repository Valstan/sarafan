"""Швы роутера: тесты пакета не видят ни Redis, ни боевого состояния машины.

Две разные зависимости от внешнего мира были у этого пакета, и обе выехали
в боевую машину (P278):

* ``pick()`` читает снапшот ``token_capabilities`` (Redis) — без заглушки каждый
  тест ждал бы коннект. Тест, которому нужна матрица, патчит
  ``_capabilities_matrix_safe`` сам (Этап 3, 2026-09-05).
* Порядок READ-кандидатов задаёт ключ ``(расход за сутки, last_used)``, а расход
  берётся из ``token_usage.get_calls_today()`` — это **живые** счётчики той
  машины, где продукт реально работает. Тест, который их читает, проверяет не
  код роутера, а загрузку стенда: на живой машине он красный, на CI зелёный.

Теперь оба края закрыты фикстурами пакета, а «забытый» Redis виден: вместо
тихого обхода боевого инстанса поднимается **поддельный RESP-сервер**, который
считает команды. Ноль команд — тесты в боевой Redis не ходят; любая команда —
прогон падает (см. фикстуру ``fake_redis_server``).
"""

from __future__ import annotations

import socket
import threading
from typing import List, Tuple

import pytest

# ---------------------------------------------------------------------------
# Поддельный Redis: считает команды, отвечает ошибкой
# ---------------------------------------------------------------------------


def _parse_resp(buf: bytes) -> Tuple[List[List[str]], bytes]:
    """Разобрать RESP-команды из буфера. Возвращает ``(команды, остаток)``.

    Разбираются оба вида запросов, которые шлёт redis-py: массив bulk-строк
    (``*2\r\n$3\r\nGET\r\n$1\r\nk\r\n``) и инлайн-команда. Остаток неполного
    запроса возвращается назад — команды могут прийти несколькими пакетами.
    """
    commands: List[List[str]] = []
    while buf:
        if not buf.startswith(b"*"):
            idx = buf.find(b"\r\n")
            if idx == -1:
                return commands, buf
            line = buf[:idx].decode("utf-8", "replace").strip()
            buf = buf[idx + 2 :]
            if line:
                commands.append(line.split())
            continue
        idx = buf.find(b"\r\n")
        if idx == -1:
            return commands, buf
        try:
            count = int(buf[1:idx])
        except ValueError:
            return commands, b""
        buf = buf[idx + 2 :]
        args: List[str] = []
        for _ in range(count):
            if not buf.startswith(b"$"):
                return commands, buf
            idx = buf.find(b"\r\n")
            if idx == -1:
                return commands, buf
            try:
                length = int(buf[1:idx])
            except ValueError:
                return commands, buf
            buf = buf[idx + 2 :]
            if len(buf) < length + 2:
                return commands, buf
            args.append(buf[:length].decode("utf-8", "replace"))
            buf = buf[length + 2 :]
        commands.append(args)
    return commands, buf


class _FakeRedisServer:
    """Поддельный Redis на свободном порту: считает команды, отвечает ошибкой.

    Ответ ``-ERR`` выбран не случайно: клиент, получивший ошибку, ведёт себя
    как клиент без Redis — тот же путь, что на проде при лежащем инстансе, —
    и при этом команда остаётся **видимой** в счётчике.
    """

    def __init__(self) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(8)
        self._sock.settimeout(0.5)
        self.host, self.port = self._sock.getsockname()
        self.commands: List[str] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    @property
    def url(self) -> str:
        return f"redis://{self.host}:{self.port}/0"

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=5)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                # Ожидание с таймаутом — просто опрос: сервер жив, клиентов нет.
                continue
            except OSError:
                return
            conn.settimeout(1.0)
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        buf = b""
        with conn:
            while not self._stop.is_set():
                try:
                    chunk = conn.recv(65536)
                except socket.timeout:
                    continue
                except OSError:
                    return
                if not chunk:
                    return
                buf += chunk
                commands, buf = _parse_resp(buf)
                for cmd in commands:
                    with self._lock:
                        self.commands.append(" ".join(cmd))
                    try:
                        conn.sendall(b"-ERR unknown command\r\n")
                    except OSError:
                        return


@pytest.fixture(scope="session")
def fake_redis_server():
    """Поддельный Redis на всё время сессии; в конце — проверка счёта команд.

    Счётчик **пустой** — доказательство, что тесты пакета в Redis не ходят.
    Любая команда означает, что кто-то снова подключился к боевому контуру:
    прогон падает здесь, а не на следующей машине.
    """
    server = _FakeRedisServer()
    server.start()
    yield server
    server.stop()
    if server.commands:
        raise AssertionError(
            "тесты пакета ходили в Redis (команды): " + "; ".join(server.commands[:20])
        )


@pytest.fixture(autouse=True)
def _redis_offline(monkeypatch, fake_redis_server):
    """Отрезать пакет от Redis: счётчики расхода — только память процесса.

    Три места, где тест мог бы увидеть боевое состояние:

    * ``token_usage._get_redis`` — счётчики расхода за сутки (порядок
      READ-кандидатов). Подменяем на ``None`` — учёт идёт в память процесса;
    * ``REDIS_URL`` в окружении и ``config.runtime.REDIS`` — на случай, если
      кто-то достроит клиента мимо ``token_usage`` (снапшот способностей,
      троттлы кабинета): адрес указывает на **поддельный** сервер, а не на
      боевой;
    * реестр имён и память ``token_usage`` — обнуляются до и после теста,
      чтобы состояние не протекало между тестами пакета.
    """
    import config.runtime as rt
    from modules.vk_monitor import token_usage

    monkeypatch.setenv("REDIS_URL", fake_redis_server.url)
    # ``config.runtime`` мог быть импортирован до фикстуры (на импорте модулей
    # пакета) — тогда его REDIS уже указывает на боевой инстанс. Переставляем
    # на поддельный, чтобы «забытый» клиент пошёл туда, а не в бой.
    monkeypatch.setattr(rt, "REDIS_URL", fake_redis_server.url, raising=False)
    monkeypatch.setattr(
        rt,
        "REDIS",
        {"host": fake_redis_server.host, "port": fake_redis_server.port, "db": 0, "ssl": False},
        raising=False,
    )
    monkeypatch.setattr(token_usage, "_get_redis", lambda: None)
    token_usage.reset_for_tests()
    yield
    token_usage.reset_for_tests()


@pytest.fixture(autouse=True)
def _capabilities_offline(monkeypatch):
    import modules.vk_token_router as router

    monkeypatch.setattr(router, "_capabilities_matrix_safe", lambda: None)
    monkeypatch.setitem(router._capabilities_cache, "at", None)
    monkeypatch.setitem(router._capabilities_cache, "matrix", None)
    yield
    router._capabilities_cache["at"] = None
    router._capabilities_cache["matrix"] = None
