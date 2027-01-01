"""Подсказки рубрики для конвейера по названиям мест и учреждений.

Зачем. У сайта «Культура Малмыжского района» рубрики — это сёла и учреждения
(kalinino, savali, rckd, dshi, kraevedcheskiy-muzej…). LLM выбирал их по
смыслу текста; локальной микросети при 112 принятых постах на 31 рубрику
данных не хватает. Детерминированная подсказка «в тексте есть Калинино →
kalinino» — это признак для сети (и запасной выбор рубрики), а не вторая
правда: список рубрик остаётся в `config/content_conveyor.py`.
"""

from __future__ import annotations

import re
from typing import Dict, List, Tuple

_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+", re.UNICODE)
_STEM_FN = None


def _stem(word: str) -> str:
    global _STEM_FN
    if _STEM_FN is None:
        from modules.filters.morphology import get_word_stem as fn

        _STEM_FN = fn
    return _STEM_FN(word)


#: Рубрика → русские названия/фразы, по которым её узнать в тексте.
#: Слаги — из ``config/content_conveyor.py`` (сайт ``kultura``).
SECTION_HINTS: Dict[str, Dict[str, Tuple[str, ...]]] = {
    "kultura": {
        "kalinino": ("Калинино",),
        "adzhim": ("Аджим",),
        "aryk": ("Арык",),
        "bolshoy-kityak": ("Большой Китяк",),
        "bolshaya-shabanka": ("Большая Шабанка",),
        "bolshoy-satnur": ("Большой Сатнур",),
        "verhnyaya": ("Верхняя",),
        "gonba": ("Гоньба",),
        "kaksinvay": ("Каксинвай",),
        "kiner": ("Кинерь",),
        "konstantinovka": ("Константиновка",),
        "mari-malmyzh": ("Мари-Малмыж",),
        "melet": ("Мелеть",),
        "novaya-smail": ("Новая Смаиль",),
        "novyy-iryuk": ("Новый Ирюк",),
        "plotbishche": ("Плотбище",),
        "por-kityak": ("Поречке Китяк",),
        "porez": ("Порез",),
        "preobrazhenka": ("Преображенка",),
        "pukshiner": ("Пукшинерь",),
        "ralniki": ("Ральники",),
        "rozhki": ("Рожки",),
        "staryy-burtek": ("Старый Буртек",),
        "staryy-iryuk": ("Старый Ирюк",),
        "staraya-tushka": ("Старая Тушка",),
        "tat-verh-gonba": ("Тат-Верх-Гоньба",),
        "malyy-kityak": ("Малый Китяк",),
        "nosly": ("Нослы",),
        "deryushevo": ("Дерюшево",),
        "savali": ("Савали",),
        "rckd": ("РЦКД", "районный центр культуры", "центр культуры и досуга"),
        "dshi": ("ДШИ", "детская школа искусств"),
        "kraevedcheskiy-muzej": ("краеведческий музей",),
    },
}


def _tokens(text: str) -> List[str]:
    return [t.lower().replace("ё", "е") for t in _WORD_RE.findall(text or "")]


def _stem_match(token_stem: str, word_stem: str) -> bool:
    if not token_stem or not word_stem:
        return False
    if token_stem == word_stem:
        return True
    if len(token_stem) >= 4 and len(word_stem) >= 4:
        if token_stem.startswith(word_stem) and len(token_stem) - len(word_stem) <= 3:
            return True
        if word_stem.startswith(token_stem) and len(word_stem) - len(token_stem) <= 2:
            return True
    return False


def section_hints(text: str, site: str) -> List[str]:
    """Подсказки рубрик сайта по тексту (слаги, без повторов)."""
    mapping = SECTION_HINTS.get(str(site or "").strip().lower())
    if not mapping:
        return []
    tokens = _tokens(text)
    if not tokens:
        return []
    stems = [_stem(t) for t in tokens]
    out: List[str] = []
    for slug, phrases in mapping.items():
        for phrase in phrases:
            words = [w for w in re.split(r"[\s-]+", phrase.lower().replace("ё", "е")) if w]
            if words and all(any(_stem_match(st, _stem(w)) for st in stems) for w in words):
                out.append(slug)
                break
    return list(dict.fromkeys(out))


__all__ = ["SECTION_HINTS", "section_hints"]
