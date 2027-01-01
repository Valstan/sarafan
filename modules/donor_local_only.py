"""Правило «донор — только свой район» (решение владельца 01.01.2027).

Владелец: из сообщества-донора «Первый Малмыжский» (VK -86517261, район
``mi``) брать **только новости о Малмыжском районе** — местные районные дела,
Малмыж, Калинино, Савали и другие сёла/деревни района, учреждения в Малмыже и
Малмыжском районе. Всё остальное отсеивать; по возможности обучить этой
фильтрации ZernoSP.

**Что делает модуль.**

* хранит правило в одном месте (``OWNER_RULES``): владелец VK → район, список
  населённых пунктов, маркеры местных учреждений;
* :func:`is_local_post` — локальный ли пост: слово «Малмыж…», название
  села/деревни района (по стему, без подстроки внутри чужих слов), местное
  учреждение;
* :func:`filter_posts_by_donor_rule` — жёсткий фильтр волны: посты донора не
  про район не доходят до публикации даже при отказе/выключении классификатора;
* :func:`extra_localities` — полный список локалитетов района для признаков
  ZernoSP (в ``region_configs.localities`` для ``mi`` сейчас только три пункта).

**Почему список в коде, а не только в БД.** В ``region_configs.localities`` для
``mi`` всего три пункта (Калинино, Малмыж, Савали), а в районе 104 населённых
пункта (VK ``database.getCities``, ``area = «Малмыжский район»``, 01.01.2027).
Дописывать БД без отдельного решения владельца (#025) не стали: список — часть
правила и едет вместе с кодом.

**Границы.**

* пустой текст не судим (fail-open) — как и ZernoSP: без текста нельзя понять,
  о чём пост, а медиа-пост может быть местным;
* «Малмыж» в названии трассы («Киров — Малмыж — Вятские Поляны») считается
  локальным признаком: дорога проходит через район;
* короткие/неоднозначные названия (Гари, Тан, Сива, Хода, Марс, Южный,
  Верхняя, Никольское, Дубровка, Преображенка, Дмитриевка, Константиновка)
  не матчим: стем < 4 букв или слово совпадает с обычным русским словом.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

_STEM_FN = None


def get_word_stem(word: str) -> str:
    """Ленивая обёртка над морфологией: импорт пакета фильтров тянет БД.

    ``modules.filters.__init__`` импортирует модели БД и требует ``DATABASE_URL``
    уже на импорте; правило донора должно работать и до загрузки env (скрипты,
    тесты), поэтому модуль морфологии берётся при первом вызове.
    """
    global _STEM_FN
    if _STEM_FN is None:
        from modules.filters.morphology import get_word_stem as fn

        _STEM_FN = fn
    return _STEM_FN(word)


#: Полный список населённых пунктов Малмыжского района (VK database.getCities).
_MALMYZH_LOCALITIES: Tuple[str, ...] = (
    "Аг-Юл",
    "Агельдино",
    "Аджим",
    "Азбаев Ключ",
    "Азелино",
    "Акбатырево",
    "Актюба",
    "Алдарово",
    "Аргыж",
    "Арпорек",
    "Арык",
    "Ахпай",
    "Большая Шабанка",
    "Большой Китяк",
    "Большой Сатнур",
    "Верх-Гоньба",
    "Верхняя",
    "Веселая Горка",
    "Гари",
    "Гоньба",
    "Дерюшево",
    "Дмитриевка",
    "Дубровка",
    "Захватаево",
    "Илемас",
    "Исаево",
    "Исаково",
    "Каксинвай",
    "Каксинша",
    "Калинино",
    "Каменный Ключ",
    "Канамаш",
    "Кинерь",
    "Кондаки",
    "Константиновка",
    "Кошай",
    "Куженерка",
    "Кулапинский",
    "Курлово",
    "Кучерга",
    "Малая Кучка",
    "Малая Шабанка",
    "Малмыж",
    "Малый Китяк",
    "Малый Сатнур",
    "Мари-Малмыж",
    "Марс",
    "Марьял",
    "Мелетские Горки",
    "Мелеть",
    "Нижний Шугурак",
    "Никольское",
    "Новая Коса",
    "Новая Смаиль",
    "Новая Тушка",
    "Новое Кошкино",
    "Новый Буртек",
    "Новый Ирюк",
    "Новый Кокуй",
    "Новый Малмыж",
    "Нослы",
    "Носок",
    "Носокский Лесоучасток",
    "Пахотная",
    "Перескоки",
    "Пивоварово",
    "Пижинерь",
    "Платынерь",
    "Плотбище",
    "Подосиново",
    "Порез",
    "Поречке Китяк",
    "Постниково",
    "Преображенка",
    "Пукшинерь",
    "Ральники",
    "Рожки",
    "Савали",
    "Салкын-Чишма",
    "Сива",
    "Средний Ноныгерь",
    "Старая Коса",
    "Старая Тушка",
    "Старые Бакуры",
    "Старый Бурец",
    "Старый Буртек",
    "Старый Ирюк",
    "Старый Кокуй",
    "Старый Ноныгерь",
    "Сунцово",
    "Тан",
    "Тат-Верх-Гоньба",
    "Троедворка",
    "Троицкий",
    "Тукай",
    "Удмурт Китяк",
    "Урнек",
    "Хода",
    "Шагабань",
    "Шишинерь",
    "Шурги",
    "Южный",
    "Янгулово",
)

#: Названия, которые нельзя матчить по одному слову: короткий стем (< 4 букв)
#: или обычное русское слово/имя планеты («Гари», «Тан», «Сива», «Хода»,
#: «Марс», «Южный», «Верхняя», «Никольское», «Дубровка», «Преображенка»,
#: «Дмитриевка», «Константиновка»).
_AMBIGUOUS_LOCALITIES: Set[str] = {
    "Верхняя",
    "Гари",
    "Дмитриевка",
    "Дубровка",
    "Константиновка",
    "Марс",
    "Никольское",
    "Преображенка",
    "Сива",
    "Тан",
    "Хода",
    "Южный",
}

#: Правила по владельцу (VK id без знака, как в lip). Новый донор — новая строка.
OWNER_RULES: Dict[str, Dict[str, Any]] = {
    "86517261": {
        "title": "Первый Малмыжский",
        "region": "mi",
        "district": "Малмыжский район",
        "localities": _MALMYZH_LOCALITIES,
        "ambiguous": _AMBIGUOUS_LOCALITIES,
        # Местные учреждения: школы района, центральная/детская библиотека,
        # районный центр культуры, краеведческий музей, дом-интернат,
        # политехникум; отдельные имена (Старотушкинский клуб, школа им. Асапова,
        # РЦКД). Фразы матчатся по стемам всех слов, порядок не важен.
        "institution_phrases": (
            "мкоу сош",
            "мкоу оош",
            "мбоу сош",
            "центральная библиотека",
            "детская библиотека",
            "районный центр культуры",
            "краеведческий музей",
            "дом интернат",
            "политехникум",
        ),
        "institution_tokens": ("старотушкин", "асапова", "рцкд"),
    },
}

_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+", re.UNICODE)


def _owner_key(owner: Any) -> str:
    """VK id владельца без знака: -86517261 и «86517261» — один ключ."""
    if owner is None:
        return ""
    text = str(owner).strip()
    if text.startswith(("-", "+")):
        text = text[1:]
    return text if text.isdigit() else ""


def _split_words(name: str) -> List[str]:
    """Слова названия: без пояснений в скобках, нижний регистр, ё → е."""
    base = name.split("(")[0].strip().lower().replace("ё", "е")
    return [w for w in re.split(r"[\s-]+", base) if w]


def _stem_match(token_stem: str, word_stem: str) -> bool:
    """Совпал ли стем токена со стемом слова места (с учётом словоформы)."""
    if not token_stem or not word_stem:
        return False
    if token_stem == word_stem:
        return True
    # «Савали» → «савал», «Савальский» → «саваль»: разница в 1–2 буквы.
    if len(token_stem) >= 4 and len(word_stem) >= 4:
        if token_stem.startswith(word_stem) and len(token_stem) - len(word_stem) <= 2:
            return True
        if word_stem.startswith(token_stem) and len(word_stem) - len(token_stem) <= 2:
            return True
    return False


def _stem_match_lenient(token_stem: str, word_stem: str) -> bool:
    """Мягкое совпадение для многословных названий и фраз учреждений.

    «дом»/«дома», «новая»/«нового», «большая»/«большой» — это одна основа;
    для одиночных топонимов мягкое сравнение опасно («Калинин» и
    «Калининград» имеют общее начало), поэтому там оно не применяется.
    """
    if _stem_match(token_stem, word_stem):
        return True
    # Мягкое сравнение — только для коротких слов («дом»/«дома», «нова»/«новы»):
    # для длинных общее начало в 3–4 буквы ловило «политехникум» и «политика».
    if min(len(token_stem), len(word_stem)) > 4:
        return False
    if token_stem.startswith(word_stem) or word_stem.startswith(token_stem):
        return abs(len(token_stem) - len(word_stem)) <= 2
    if len(token_stem) != len(word_stem):
        return False
    common = 0
    for left, right in zip(token_stem, word_stem):
        if left != right:
            break
        common += 1
    return common >= 3


def _prepare_rule(rule: Dict[str, Any]) -> Dict[str, Any]:
    """Дособрать производные поля правила (стемы мест и учреждений)."""
    if rule.get("_prepared"):
        return rule
    single: Dict[str, str] = {}
    multi: List[Tuple[str, Tuple[str, ...]]] = []
    ambiguous = set(rule.get("ambiguous") or ())
    for name in rule.get("localities") or ():
        if name in ambiguous:
            continue
        words = _split_words(name)
        if not words:
            continue
        if len(words) == 1:
            if "малмыж" in words[0]:
                continue  # покрыто проверкой «малмыж…» в начале is_local_post
            stem = get_word_stem(words[0])
            if len(stem) >= 4:
                single.setdefault(stem, name)
        else:
            # Названия с «Малмыж» (Мари-Малмыж, Новый Малмыж) уже покрыты словом
            # «Малмыж» — второй раз их требовать не надо.
            if any("малмыж" in w for w in words):
                continue
            stems = tuple(get_word_stem(w) for w in words)
            if all(len(s) >= 3 for s in stems):
                multi.append((name, stems))
    phrases: List[Tuple[str, Tuple[str, ...]]] = []
    for phrase in rule.get("institution_phrases") or ():
        stems = tuple(get_word_stem(w) for w in _split_words(phrase))
        if stems:
            phrases.append((phrase, stems))
    tokens = tuple((token, get_word_stem(token)) for token in rule.get("institution_tokens") or ())
    rule["_prepared"] = True
    rule["_single"] = single
    rule["_multi"] = tuple(multi)
    rule["_phrases"] = tuple(phrases)
    rule["_tokens"] = tokens
    return rule


def _all_rules() -> Iterable[Dict[str, Any]]:
    for rule in OWNER_RULES.values():
        yield _prepare_rule(rule)


def rule_for_owner(owner: Any) -> Optional[Dict[str, Any]]:
    """Правило донора по VK id владельца; ``None`` — обычный донор."""
    rule = OWNER_RULES.get(_owner_key(owner))
    return _prepare_rule(rule) if rule is not None else None


def local_only_owners() -> Set[str]:
    """VK id доноров, для которых включено правило «только свой район»."""
    return set(OWNER_RULES)


def _tokens_and_stems(text: str) -> Tuple[List[str], List[str]]:
    tokens = _WORD_RE.findall((text or "").lower().replace("ё", "е"))
    return tokens, [get_word_stem(t) for t in tokens]


def is_local_post(text: str, owner: Any) -> Tuple[bool, List[str]]:
    """Пост донора — про свой район? Вернуть (да/нет, совпавшие признаки).

    Для владельца без правила и для пустого текста — ``(True, [])``: правило
    не применяется (fail-open). Совпавшие признаки полезны в логе и в
    объяснении вердикта.
    """
    rule = rule_for_owner(owner)
    if rule is None:
        return True, []
    if not (text or "").strip():
        return True, []
    tokens, stems = _tokens_and_stems(text)
    if not tokens:
        return True, []
    cues: List[str] = []

    # 1. «Малмыж» и производные: Малмыж, Малмыжский, Малмыжане, Малмыжская ЦБС.
    if any(tok.startswith("малмыж") for tok in tokens):
        cues.append("малмыж")

    # 2. Населённые пункты района (стем слова, не подстрока чужого слова).
    for loc_stem, name in rule["_single"].items():
        if any(_stem_match(st, loc_stem) for st in stems):
            cues.append(name)
    for name, loc_stems in rule["_multi"]:
        if all(any(_stem_match_lenient(st, loc_stem) for st in stems) for loc_stem in loc_stems):
            cues.append(name)

    # 3. Местные учреждения: фразы по стемам и отдельные имена.
    for phrase, phrase_stems in rule["_phrases"]:
        if all(any(_stem_match_lenient(st, ps) for st in stems) for ps in phrase_stems):
            cues.append("учреждение:" + phrase)
    for token, token_stem in rule["_tokens"]:
        if any(st.startswith(token_stem) for st in stems):
            cues.append("учреждение:" + token)

    unique = list(dict.fromkeys(cues))
    return bool(unique), unique


def extra_localities(region_code: str) -> List[str]:
    """Локалитеты района из правил (для признаков ZernoSP, без БД)."""
    out: List[str] = []
    for rule in _all_rules():
        if rule.get("region") != region_code:
            continue
        ambiguous = set(rule.get("ambiguous") or ())
        for name in rule.get("localities") or ():
            if name not in ambiguous:
                out.append(name)
    return list(dict.fromkeys(out))


def _post_owner(post: Dict[str, Any]) -> Any:
    owner = post.get("owner_id")
    if owner is None:
        owner = post.get("from_id")
    if owner is None:
        lip = str(post.get("lip") or "")
        owner = lip.split("_")[0] if lip else ""
    return owner


def _post_lip(post: Dict[str, Any]) -> str:
    try:
        from utils.post_utils import post_lip

        return post_lip(post)
    except Exception:  # noqa: BLE001 — битый пост не должен ронять фильтр
        return str(post.get("lip") or "")


def filter_posts_by_donor_rule(
    posts: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Оставить посты, вернуть (оставшиеся, lip'ы отсеянных).

    Правило действует только на доноров из :data:`OWNER_RULES`; посты без
    текста не трогаем (fail-open). Никогда не бросает: сбой правила — это
    «оставить как было», а не потеря волны.
    """
    kept: List[Dict[str, Any]] = []
    dropped: List[str] = []
    for post in posts:
        owner = _post_owner(post)
        rule = rule_for_owner(owner)
        if rule is None:
            kept.append(post)
            continue
        text = str(post.get("text") or "")
        local, _cues = is_local_post(text, owner)
        if local:
            kept.append(post)
        else:
            dropped.append(_post_lip(post))
    return kept, dropped


__all__ = [
    "OWNER_RULES",
    "extra_localities",
    "filter_posts_by_donor_rule",
    "is_local_post",
    "local_only_owners",
    "rule_for_owner",
]
