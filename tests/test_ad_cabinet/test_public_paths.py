"""Страж: всё, что тянет кабинет рекламодателя, должно быть в белом списке бокса.

**Какой отказ это ловит.** 04.12 клиент нажал «🏠 Кабинет» в ВК-боте, перешёл
по ссылке ``https://сарафан.вмалмыже.рф/cabinet`` и получил 404 от nginx бокса
портала: путь не был в белом списке. Класс отказа — «путь забыли» — повторяем
не будем: тест сверяет пути, которые реально тянет страница и скрипт кабинета,
с эталоном ``config/nginx_sarafan_public_paths.conf``.

**Почему эталон в конфиге, а не в тесте.** Эталон — это то, что реально
ставится на бокс портала (``vMalmyzhe/deploy/nginx/sarafan-tls.conf``). Если
список путей держать в тесте, он разойдётся с боевым конфигом — и тест будет
зелёным на пустом месте. Здесь эталон один, и он проверяется на покрытие.

**Что тест НЕ проверяет.** Что эти пути на боксе действительно применены, и
что секрет подписи сессий совпадает у нас и у ЕСА — это проверяется живой
приёмкой (см. ``docs/experts/2026-12-04-kabinet-reklamodatelya-ssylka-vedet-v-404.md``).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = ROOT / "config" / "nginx_sarafan_public_paths.conf"
CABINET_HTML = ROOT / "web" / "templates" / "advertiser_cabinet.html"
CABINET_JS = ROOT / "web" / "static" / "js" / "advertiser_cabinet.js"

#: Точное совпадение: ``location = /путь {``.
_LOCATION_EXACT = re.compile(r"^\s*location\s*=\s*(\S+)\s*\{", re.MULTILINE)
#: Префиксное совпадение: ``location /префикс/ {``.
_LOCATION_PREFIX = re.compile(r"^\s*location\s+(?!=)(\S+)\s*\{", re.MULTILINE)

#: Абсолютные пути в разметке: ``href="/..."``, ``src="/..."``.
_HTML_PATH = re.compile(r"""(?:href|src)\s*=\s*["'](/[^"'?\s]*)""")
#: Абсолютные пути в скрипте: строковые литералы ``"/..."`` и ``'/...'``.
_JS_PATH = re.compile(r"""["'](/(?:api|cabinet|login|static|regions)[^"'?\s]*)""")


def _reference_paths() -> tuple[set[str], set[str]]:
    """Точные пути и префиксы из эталона белого списка."""
    text = REFERENCE.read_text(encoding="utf-8")
    exact = {p.rstrip("/") or "/" for p in _LOCATION_EXACT.findall(text)}
    prefix = {p for p in _LOCATION_PREFIX.findall(text)}
    return exact, prefix


def _cabinet_paths() -> set[str]:
    """Пути, которые браузер реально запрашивает у нашего домена."""
    paths: set[str] = set()
    for source in (
        CABINET_HTML.read_text(encoding="utf-8"),
        CABINET_JS.read_text(encoding="utf-8"),
    ):
        paths.update(_HTML_PATH.findall(source))
        paths.update(_JS_PATH.findall(source))
    # query-хвост у /cabinet?as_client=… не меняет путь
    return {p.split("?", 1)[0].rstrip("/") or "/" for p in paths}


def test_reference_parses():
    """Эталон читается: в нём есть и точные пути, и префиксы."""
    exact, prefix = _reference_paths()
    assert "/cabinet" in exact
    assert "/api/advertiser" in prefix
    assert "/static/" in prefix


def test_cabinet_paths_are_covered_by_reference():
    """Каждый путь кабинета закрыт белым списком — иначе ссылка ведёт в 404."""
    exact, prefix = _reference_paths()
    missing = sorted(
        path
        for path in _cabinet_paths()
        if path not in exact and not any(path.startswith(p) for p in prefix)
    )
    assert (
        not missing
    ), "пути кабинета не открыты на боксе портала — клиент получит 404: " + ", ".join(missing)


@pytest.mark.parametrize(
    "path",
    ["/cabinet", "/api/advertiser/me", "/api/advertiser/photos", "/api/auth/logout"],
)
def test_critical_paths_are_open(path: str):
    """Точечная проверка путей, без которых кабинет не работает вовсе."""
    exact, prefix = _reference_paths()
    assert path in exact or any(path.startswith(p) for p in prefix)
