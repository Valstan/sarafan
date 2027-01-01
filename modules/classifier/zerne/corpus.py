"""Корпус для сети ЗЕРНО — размеченные посты из боевой базы.

**Откуда данные.** ``content_classifications`` — вердикты большой модели с
текстом поста; ``classification_corrections`` — правки оператора. Правка
оператора — более ценный сигнал, чем согласие: она говорит, где сеть ошибается.
Согласие тоже полезно, но учит на уже сказанном.

**Разделение — по времени, а не случайно.** Сеть проверяется на постах,
которые пришли ПОСЛЕ обучающих: случайное перемешивание внутри одного дня
выдаёт «точность 92 %», которая на живом потоке разваливается сразу (G620
мозга: обучение на рамке задачи, бой — на другой). Разрезаем по дате: всё
старое — в обучение, всё свежее — в проверку.

**Молчание — не успех.** Если корпус пуст, скрипт обязан упасть с понятным
сообщением, а не отрисовать нули (G621 мозга: «примеров: 0» и слово «ГОТОВО»).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from modules.donor_local_only import extra_localities, is_local_post, rule_for_owner

#: Действия, которые сеть вообще различает.
ACTIONS: Tuple[str, ...] = ("publish", "delete", "hold")

#: Минимальная длина текста: короче — нечего разбирать (правило 7 постулатов).
MIN_TEXT_CHARS = 20


@dataclass
class LabeledPost:
    """Один размеченный пост."""

    lip: str
    text: str
    action: str
    theme: str = ""
    region_code: str = ""
    created_at: Optional[datetime] = None
    source: str = "ai"  # ai | operator
    reviewed_at: Optional[datetime] = None
    context: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_operator(self) -> bool:
        """Правку выбил человек, а не модель."""
        return self.source == "operator"


def _as_text(value: Any) -> str:
    """Достать строку из значения вердикта (строкой или объектом)."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("action", "theme", "value"):
            inner = value.get(key)
            if isinstance(inner, str) and inner:
                return inner
    return ""


async def fetch_operator_corrections(session) -> Dict[str, Dict[str, str]]:
    """Последняя правка оператора по каждому посту.

    По ``(lip, verdict_type)`` берётся последняя: оператор мог передумать, и
    учить на устаревшей правке — значит учить не тому, на чём остановился
    человек (то же правило, что в ``scripts/export_training_sample.py``).
    """
    from sqlalchemy import select

    import database.models  # noqa: F401  — регистрация всех моделей перед запросом
    from database.models_extended import ClassificationCorrection

    rows = (
        await session.execute(
            select(
                ClassificationCorrection.lip,
                ClassificationCorrection.verdict_type,
                ClassificationCorrection.operator_value,
                ClassificationCorrection.created_at,
            ).order_by(ClassificationCorrection.created_at.asc())
        )
    ).all()
    out: Dict[str, Dict[str, str]] = {}
    for lip, verdict_type, operator_value, _created_at in rows:
        value = _as_text(operator_value)
        if not value:
            continue
        out.setdefault(lip, {})[verdict_type] = value
    return out


async def fetch_canonical_themes(session) -> Set[str]:
    """Словарь тем из базы (канонические названия)."""
    from sqlalchemy import select

    import database.models  # noqa: F401  — регистрация всех моделей перед запросом
    from database.models_extended import ClassifierTheme

    rows = (await session.execute(select(ClassifierTheme.name))).all()
    return {name for (name,) in rows if name}


async def fetch_owner_metadata(session) -> Dict[str, List[str]]:
    """Метаданные сообществ для контекста ZernoSP: владелец → [район, категория, имя]."""
    from sqlalchemy import select

    import database.models  # noqa: F401
    from database.models import Community, Region

    rows = (
        await session.execute(
            select(Community.vk_id, Community.category, Community.name, Region.code).join(
                Region, Community.region_id == Region.id, isouter=True
            )
        )
    ).all()
    out: Dict[str, List[str]] = {}
    for vk_id, category, name, code in rows:
        if vk_id is None:
            continue
        out[str(abs(int(vk_id)))] = [code or "", category or "", name or ""]
    return out


async def fetch_region_metadata(session) -> Dict[str, Dict[str, Any]]:
    """Метаданные районов: код → имя, тип и локальные топонимы."""
    from sqlalchemy import select

    import database.models  # noqa: F401
    from database.models import Region
    from database.models_extended import RegionConfig

    out: Dict[str, Dict[str, Any]] = {}
    for code, name, kind in (
        await session.execute(select(Region.code, Region.name, Region.kind))
    ).all():
        out[str(code)] = {"name": name or "", "kind": kind or "", "localities": []}
    for code, localities in (
        await session.execute(select(RegionConfig.region_code, RegionConfig.localities))
    ).all():
        info = out.setdefault(str(code), {"name": "", "kind": "", "localities": []})
        if isinstance(localities, str):
            try:
                localities = json.loads(localities)
            except (TypeError, ValueError):
                localities = []
        info["localities"] = [str(x) for x in (localities or [])]
    # Локалитеты из правил доноров («только свой район»): в region_configs
    # Малмыжского района сейчас три пункта, а правило знает весь район.
    for code, info in out.items():
        extra = extra_localities(code)
        if extra:
            info["localities"] = list(dict.fromkeys([*info["localities"], *extra]))
    return out


async def fetch_labeled(
    session,
    *,
    limit: int = 30000,
    themes: Optional[Iterable[str]] = None,
    operator_only: bool = False,
) -> List[LabeledPost]:
    """Размеченные посты: свежие сверху, с правками оператора поверх вердиктов."""
    from sqlalchemy import select

    import database.models  # noqa: F401  — регистрация всех моделей перед запросом
    from database.models_extended import ContentClassification

    corrections = await fetch_operator_corrections(session)
    stmt = (
        select(
            ContentClassification.lip,
            ContentClassification.post_text,
            ContentClassification.verdict,
            ContentClassification.region_code,
            ContentClassification.created_at,
            ContentClassification.reviewed_at,
        )
        .where(ContentClassification.post_text.is_not(None))
        .order_by(ContentClassification.created_at.desc())
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()

    theme_filter = set(themes) if themes else None
    out: List[LabeledPost] = []
    for lip, post_text, verdict, region_code, created_at, reviewed_at in rows:
        text = (post_text or "").strip()
        if len(text) < MIN_TEXT_CHARS:
            continue
        verdict = verdict or {}
        action = _as_text(verdict.get("action"))
        theme = _as_text(verdict.get("theme"))
        source = "ai"
        override = corrections.get(lip) or {}
        if override.get("action"):
            action = override["action"]
            source = "operator"
        if override.get("theme"):
            theme = override["theme"]
            source = "operator"
        if action not in ACTIONS:
            continue
        if theme_filter is not None and theme and theme not in theme_filter:
            # Тема вне словаря — шум словаря, а не пример для сети.
            theme = ""
        if operator_only and source != "operator":
            continue
        out.append(
            LabeledPost(
                lip=lip,
                text=text,
                action=action,
                theme=theme,
                region_code=region_code or "",
                created_at=created_at,
                source=source,
                reviewed_at=reviewed_at,
            )
        )
    return out


def apply_donor_local_rules(posts: Sequence[LabeledPost]) -> List[LabeledPost]:
    """Привести метки к правилу «донор — только свой район».

    Для доноров из :data:`modules.donor_local_only.OWNER_RULES` пост не про
    свой район — это ``delete``/«мусор», даже если прежняя метка говорила
    ``publish`` (например, областная новость). Так ZernoSP учится на том же
    правиле, которое применяется в бою. Метка оператора (``source=operator``)
    главнее правила: человек уже решил сам.
    """
    out = list(posts)
    for post in out:
        owner = post.lip.split("_")[0] if post.lip else ""
        rule = rule_for_owner(owner)
        if rule is None or post.source == "operator":
            continue
        local, _cues = is_local_post(post.text, owner)
        if local:
            continue
        if post.action != "delete":
            post.action = "delete"
            post.theme = "мусор"
            post.source = "rule"
    return out


def split_by_time(
    posts: Sequence[LabeledPost], *, holdout_days: int = 7
) -> Tuple[List[LabeledPost], List[LabeledPost]]:
    """Разрезать корпус по времени: (обучение, проверка).

    Проверка — последние ``holdout_days`` дней. Если в корпусе меньше одного
    дня, проверка пуста — и это надо сказать вслух, а не молча нарисовать
    «точность 100 %» на обучающих постах.
    """
    if not posts:
        return [], []
    dated = [p for p in posts if p.created_at is not None]
    if not dated:
        return list(posts), []
    newest = max(p.created_at for p in dated)  # type: ignore[type-var]
    cutoff = newest - timedelta(days=holdout_days)
    train = [p for p in dated if p.created_at < cutoff]  # type: ignore[operator]
    holdout = [p for p in dated if p.created_at >= cutoff]  # type: ignore[operator]
    if not train:
        # Корпус у́же окна проверки: отдаём в проверку последнюю треть.
        cut = len(dated) * 2 // 3
        return dated[:cut], dated[cut:]
    return train, holdout


def split_calibration(
    posts: Sequence[LabeledPost], *, fraction: float = 0.2
) -> Tuple[List[LabeledPost], List[LabeledPost]]:
    """Отрезать от обучающей выборки хвост под калибровку порогов.

    **Зачем ещё одно разрезание.** Порог уверенности подбирается по данным, и
    подбирать его на тех же постах, на которых сеть училась, — значит заранее
    знать ответ. Тогда проверка покажет не боевую точность, а ту, что была бы
    при подглядывании. Поэтому: обучение — на старых, калибровка — на
    следующих, проверка — на самых новых.
    """
    dated = [p for p in posts if p.created_at is not None]
    if len(dated) < 50:
        return list(posts), []
    dated.sort(key=lambda p: p.created_at)  # type: ignore[arg-type]
    cut = int(len(dated) * (1 - fraction))
    return dated[:cut], dated[cut:]


def action_head_samples(posts: Iterable[LabeledPost]) -> List[Tuple[str, str]]:
    """Выборка для головы «действие»: (текст, действие)."""
    return [(p.text, p.action) for p in posts if p.action in ACTIONS]


def theme_head_samples(posts: Iterable[LabeledPost]) -> List[Tuple[str, str]]:
    """Выборка для головы «тема»: только публикуемые посты с темой."""
    return [
        (p.text, p.theme) for p in posts if p.action == "publish" and p.theme and p.theme != "мусор"
    ]
