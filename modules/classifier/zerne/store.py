"""Хранилище сети ЗЕРНО — один файл, атомарная запись.

**Почему файл, а не таблица БД.** Модель меняется на каждой правке оператора,
значит она не должна быть частью схемы: миграция на каждый чих не нужна, а
правка данных — гейт, который в проекте требует подтверждения человека. Файл
переписывается целиком и атомарно, и его можно снести одним движением, если
сеть поведёт себя плохо.

**Почему атомарно.** Запись идёт во временный файл рядом, потом — замена.
Обрыв на середине (свет выключили, процесс убили) не оставит после себя
полупрозрачную модель: либо старая целая, либо новая целая. Модель, которую
нельзя прочитать, — это молчаливый отказ: классификатор продолжил бы работать
по старым правилам, а «новая» сеть молчала бы в углу.

**Формат.** JSON-шапка (классы, пороги, ростки, статистика) + двоичные блобы
в base64. В блобе — целые числа: идентификатор гранулы и её счётчик. Фон
(сколько раз гранула встречается во всех створках) не хранится: он
пересобирается при чтении из самих счётчиков, и потому разойтись не может.
"""

from __future__ import annotations

import base64
import json
import os
import struct
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from modules.classifier.zerne.net import HEAD_ACTION, HEAD_THEME, Head, Sprout, Zerne

#: Версия формата: при изменении структуры — новая цифра.
#: zerne/2 (23.12.2026) добавил размер класса в документах: без него
#: нормированный подъём не отличить от старого сырого, а старую модель
#: нельзя молча читать «как будто новая» — порядок полей и смысл другие.
FORMAT = "zerne/2"

#: Куда сеть кладётся по умолчанию. Каталог ``classifier_run/`` уже в
#: ``.gitignore`` — это рабочие файлы прогонов, и модель туда по делу.
DEFAULT_RELATIVE = Path("classifier_run") / "zerne" / "model.zrn"

#: Сколько самых редких гранул хранить в таблице частот. Редкие — значит
#: характерные; частые (привет, спасибо) для ростков не годятся.
DF_LIMIT = 4096


class ZerneStoreError(RuntimeError):
    """Модель есть, но её нельзя прочитать."""


def default_path() -> Path:
    """Путь к модели: переменная окружения или путь по умолчанию."""
    env = os.getenv("ZERNE_MODEL_PATH")
    if env:
        return Path(env)
    root = Path(__file__).resolve().parents[3]
    return root / DEFAULT_RELATIVE


# --- Упаковка весов --------------------------------------------------------


def _pack_head(head: Head) -> bytes:
    """Упаковать голову: классы, пороги и счётчики свидетелей.

    Формат блоба: ``uint16`` число классов, по ``float32`` порог на класс,
    по ``uint32`` размер класса в документах, затем по ``uint16`` число
    свидетелей класса и пары ``uint32`` гранула + ``uint16`` счётчик,
    в конце — полный фон (``uint32`` число гранул, пары ``uint32`` гранула +
    ``uint16`` счётчик).
    """
    out = bytearray()
    out += struct.pack("<H", len(head.classes))
    for threshold in head.thresholds:
        out += struct.pack("<f", float(threshold))
    for size in head.sizes:
        out += struct.pack("<I", max(0, min(0xFFFFFFFF, int(size))))
    for table in head.counts:
        out += struct.pack("<H", len(table))
        for gid in sorted(table):
            out += struct.pack("<IH", gid, min(65535, table[gid]))
    # Фон храним явно: он — счёт гранулы по ВСЕМУ корпусу, включая гранулы,
    # выброшенные обрезкой. Собрать его из уцелевших свидетелей — значит
    # считать подъём по усечённому корпусу (замер: 91,6 % → 71,3 % на том же
    # покрытии).
    out += struct.pack("<I", len(head.background))
    for gid in sorted(head.background):
        out += struct.pack("<IH", gid, min(65535, head.background[gid]))
    return bytes(out)


def _unpack_head(name: str, blob: bytes) -> Head:
    """Разобрать голову из блоба (обратно ``_pack_head``)."""
    head = Head(name=name)
    offset = 0
    (n_classes,) = struct.unpack_from("<H", blob, offset)
    offset += 2
    head.classes = []
    head.thresholds = []
    for _ in range(n_classes):
        (threshold,) = struct.unpack_from("<f", blob, offset)
        offset += 4
        head.thresholds.append(threshold)
        head.classes.append("")
    for _ in range(n_classes):
        (size,) = struct.unpack_from("<I", blob, offset)
        offset += 4
        head.sizes.append(size)
    head.counts = []
    for _ in range(n_classes):
        (n_entries,) = struct.unpack_from("<H", blob, offset)
        offset += 2
        table: Dict[int, int] = {}
        for _ in range(n_entries):
            gid, count = struct.unpack_from("<IH", blob, offset)
            offset += 6
            table[gid] = count
        head.counts.append(table)
    if offset < len(blob):
        (n_bg,) = struct.unpack_from("<I", blob, offset)
        offset += 4
        for _ in range(n_bg):
            gid, count = struct.unpack_from("<IH", blob, offset)
            offset += 6
            head.background[gid] = count
    else:
        # Модель, собранная вручную без фона: собрать из счётчиков — лучше,
        # чем упасть.
        for table in head.counts:
            for gid, count in table.items():
                head.background[gid] = head.background.get(gid, 0) + count
    return head


def _pack_df(df: Dict[int, int]) -> bytes:
    """Упаковать таблицу частот гранул (идентификатор — 32 бита)."""
    out = bytearray()
    out += struct.pack("<H", len(df))
    for gid in sorted(df):
        out += struct.pack("<IH", gid, min(65535, df[gid]))
    return bytes(out)


def _unpack_df(blob: bytes) -> Dict[int, int]:
    out: Dict[int, int] = {}
    offset = 0
    (count,) = struct.unpack_from("<H", blob, offset)
    offset += 2
    for _ in range(count):
        gid, freq = struct.unpack_from("<IH", blob, offset)
        offset += 6
        out[gid] = freq
    return out


# --- Сеть целиком ----------------------------------------------------------


def pack_net(net: Zerne) -> bytes:
    """Упаковать сеть в байты файла модели."""
    heads: Dict[str, Any] = {}
    for name, head in net.heads.items():
        heads[name] = {
            "classes": list(head.classes),
            "blob": base64.b64encode(_pack_head(head)).decode("ascii"),
        }
    payload: Dict[str, Any] = {
        "format": FORMAT,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "margin": net.margin,
        "max_repeat": net.max_repeat,
        "heads": heads,
        "stats": dict(net.stats),
        "sprouts": [
            {
                "id": sprout.id,
                "seeds": list(sprout.seeds),
                "count": sprout.count,
                "examples": list(sprout.examples),
                "status": sprout.status,
                "name": sprout.name,
            }
            for sprout in net.sprouts.values()
        ],
    }
    rare = {gid: count for gid, count in net.df.items() if count <= 64}
    if len(rare) > DF_LIMIT:
        rare = dict(sorted(rare.items(), key=lambda pair: (pair[1], pair[0]))[:DF_LIMIT])
    if rare:
        payload["df"] = base64.b64encode(_pack_df(rare)).decode("ascii")
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def unpack_net(data: bytes) -> Zerne:
    """Разобрать сеть из байтов файла модели."""
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ZerneStoreError(f"модель не читается: {exc}") from exc
    if payload.get("format") != FORMAT:
        raise ZerneStoreError(f"неизвестный формат модели: {payload.get('format')!r}")
    net = Zerne(
        margin=float(payload.get("margin", 1.0)),
        max_repeat=int(payload.get("max_repeat", 2)),
    )
    for name, blob in (payload.get("heads") or {}).items():
        head = _unpack_head(name, base64.b64decode(blob["blob"]))
        head.classes = list(blob.get("classes") or head.classes)
        net.heads[name] = head
    net.heads.setdefault(HEAD_ACTION, Head(name=HEAD_ACTION))
    net.heads.setdefault(HEAD_THEME, Head(name=HEAD_THEME))
    if payload.get("df"):
        net.df = _unpack_df(base64.b64decode(payload["df"]))
    net.stats = dict(payload.get("stats") or {})
    for raw in payload.get("sprouts") or []:
        sprout = Sprout(
            id=str(raw.get("id")),
            seeds=list(raw.get("seeds") or []),
            count=int(raw.get("count") or 0),
            examples=list(raw.get("examples") or []),
            status=str(raw.get("status") or "proposed"),
            name=str(raw.get("name") or ""),
        )
        net.sprouts[sprout.id] = sprout
    net._sprout_seq = max(
        (int(s.id[1:]) for s in net.sprouts.values() if s.id[1:].isdigit()), default=0
    )
    return net


def save_net(net: Zerne, path: Optional[Path] = None) -> Path:
    """Записать сеть в файл атомарно (временный файл рядом + замена)."""
    target = Path(path) if path else default_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    data = pack_net(net)
    handle, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=target.name, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, str(target))
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return target


def load_net(path: Optional[Path] = None) -> Optional[Zerne]:
    """Прочитать сеть. Нет файла — ``None``; файл есть, но битый — исключение."""
    target = Path(path) if path else default_path()
    if not target.is_file():
        return None
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise ZerneStoreError(f"модель не читается: {exc}") from exc
    return unpack_net(data)


def load_net_safe(path: Optional[Path] = None) -> Optional[Zerne]:
    """Прочитать сеть, не бросая исключений.

    Для горячих путей (хук обучения): битая модель не должна ронять работу
    оператора — её надо молча пропустить и сказать в журнал.
    """
    try:
        return load_net(path)
    except ZerneStoreError:
        return None


def model_bytes(path: Optional[Path] = None) -> int:
    """Размер файла модели в байтах (0 — файла нет)."""
    target = Path(path) if path else default_path()
    if not target.is_file():
        return 0
    return target.stat().st_size


def dump_json(net: Zerne) -> str:
    """Разложить сеть в читаемый JSON (для разбора глазами)."""
    heads: Dict[str, Any] = {}
    for name, head in net.heads.items():
        per_class: Dict[str, Dict[str, int]] = {}
        for index, table in enumerate(head.counts):
            if index >= len(head.classes):
                continue
            if table:
                per_class[head.classes[index]] = {
                    str(gid): count for gid, count in sorted(table.items())
                }
        heads[name] = {
            "classes": list(head.classes),
            "thresholds": [round(value, 3) for value in head.thresholds],
            "witnesses": per_class,
        }
    payload = {
        "classes": heads,
        "grains": net.grain_count(),
        "witnesses": net.witness_count(),
        "sprouts": [
            {"id": s.id, "count": s.count, "status": s.status, "name": s.name}
            for s in net.sprouts.values()
        ],
        "stats": dict(net.stats),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


__all__ = [
    "DEFAULT_RELATIVE",
    "DF_LIMIT",
    "FORMAT",
    "ZerneStoreError",
    "default_path",
    "dump_json",
    "load_net",
    "load_net_safe",
    "model_bytes",
    "pack_net",
    "save_net",
    "unpack_net",
]
