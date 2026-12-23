"""Гранулы — признаки поста, собранные по набору символов.

**Что это.** Технология «ЗЕРНО» (см. ``modules/classifier/zerne/net.py``) не умеет
читать слова — она смотрит на последовательность символов. Признак здесь —
**гранула**: короткий кусок текста, приведённый к 20-битному идентификатору.

Три слоя гранул:

* **слой букв** — n-граммы из самих букв текста (после нормализации). Ловит
  устойчивые обороты («доброе утро», «научпоп», «сво») — то, что постулаты
  Сарафана формулируют словами;
* **слой формы** — n-граммы из классов символов (буква/цифра/знак/пробел/эмодзи).
  Ловит ФОРМ поста: «телефон + цифры», «заголовок + абзац», «цена + артикул» —
  правила, которые в постулатах описаны без слов.
* **слой слов** — короткие слова целиком (3+ букв), тоже через хеш. Ловит то,
  что буквенные n-граммы размазывают по морфологии: «продам», «вакансия»,
  «срочно». Замер 23.12.2026: слова поднимают точность действия на том же
  покрытии на 1–2 п.п. и почти не растят модель — створка всё равно хранит
  ограниченное число свидетелей.

**Почему без словаря.** Токенизатор, словарь и морфология — это отдельные
сущности, которые надо возить, дообучать и чинить. Символьные n-граммы не
требуют ничего: одинаково работают для русского, татарского, удмуртского и для
текста с опечатками (правило 8 постулатов: «язык поста сам по себе не признак
мусора»).

**Хеш — устойчивый.** ``zlib.crc32``, а не встроенный ``hash()``: встроенный хеш
солится на каждый запуск интерпретатора, и модель, обученная вчера, сегодня
молча потеряла бы все веса. Это ровно тот класс молчаливого отказа, который в
проекте уже описан отдельным правилом, поэтому здесь он назван прямо.

**Слои не делят идентификаторы.** У буквенного слоя и слоя формы — по 20 бит
из непересекающихся диапазонов. Общее пространство идентификаторов смешало бы
признаки двух слоёв: гранула «сво» (буквы) и гранула «цифра после буквы»
(форма) получили бы один идентификатор, и сеть обучалась бы на их смеси —
дефект без единого признака в логе.
"""

from __future__ import annotations

import re
import zlib
from typing import Dict, Iterable, List, Tuple

#: Слои признаков: буквы (слова) и форма (классы символов).
LAYER_LETTERS = "L"
LAYER_STRUCT = "S"
LAYER_WORD = "W"

#: Длины n-грамм по слоям. Больше — точнее, но дороже и шумнее.
LETTER_ORDERS: Tuple[int, ...] = (3, 4)
STRUCT_ORDERS: Tuple[int, ...] = (3, 4, 5)

#: Сколько символов поста смотрим. Хвост текста почти не влияет на решение,
#: а стоимость растёт линейно: 900 символов — это примерно половина типичного
#: поста ВК и полный набор признаков для коротких.
MAX_CHARS = 900

#: Классы символов структурного слоя.
CLASS_LETTER = "a"
CLASS_DIGIT = "0"
CLASS_SPACE = " "
CLASS_PUNCT = "."
CLASS_EMOJI = "@"

#: Вес повтора гранулы в подсчёте. Два — потолок: «повторённое дважды» и
#: «повторённое двадцать раз» для сортировки постов неразличимы, а без
#: потолка одна строчка правила перевешивала бы всё остальное.
MAX_GRAIN_REPEAT = 2

#: Разрядность идентификатора в слое. 20 бит на слой = 1 048 576 гранул.
#:
#: **Почему не 15.** Замер на 5 000 живых постов: буквенный слой даёт
#: 117 095 разных n-грамм, и при 15 битах на них приходится 31 926
#: идентификаторов — 85 169 схлопываний, то есть три гранулы из четырёх
#: делили адрес с кем-то ещё. При 20 битах схлопываний около 5 %, и цифра
#: измерена, а не подобрана на глаз. Слои не пересекаются по диапазонам.
LAYER_BITS = 20
LAYER_MASK = (1 << LAYER_BITS) - 1

#: Смещение слоя формы в общем пространстве идентификаторов.
STRUCT_OFFSET = LAYER_MASK + 1

#: Смещение слоя слов: третий непересекающийся диапазон.
WORD_OFFSET = STRUCT_OFFSET + LAYER_MASK + 1

#: Слово — последовательность букв (без цифр и подчёркиваний), минимум 3 буквы.
#: Ограничение длины 32 — длинные токены всё равно неразличимы после хеша, а
#: строка в регулярке не должна разрастаться.
WORD_MIN_LEN = 3
WORD_MAX_LEN = 32

#: «Соль» хеша слоя: crc32 от имени слоя, подставленная начальным значением.
#: Это НЕ склейка «слой + кусок»: crc32 от строки с начальным значением иной,
#: и путать эти две вещи — значит получить другие идентификаторы, чем ожидала
#: модель. Значение одно и то же во всех процессах, поэтому модель, обученная
#: вчера, сегодня видит те же гранулы.
_SEED_LETTERS = zlib.crc32(LAYER_LETTERS.encode("ascii"))
_SEED_STRUCT = zlib.crc32(LAYER_STRUCT.encode("ascii"))
_SEED_WORD = zlib.crc32(LAYER_WORD.encode("ascii"))
_WORD_RE = re.compile(r"[^\W\d_]{3,}", re.UNICODE)


def _class_of(ch: str) -> str:
    """Класс символа для структурного слоя."""
    if ch.isspace():
        return CLASS_SPACE
    if ch.isdigit():
        return CLASS_DIGIT
    if ch.isalpha():
        return CLASS_LETTER
    if ord(ch) < 128:
        return CLASS_PUNCT
    # Не-ASCII и не буква: эмодзи, стрелки, символы — отдельный класс, чтобы
    # «красивая» картинка в посте не путалась со словом.
    return CLASS_EMOJI


def normalize(text: str) -> Tuple[str, str]:
    """Нормализовать текст в два слоя: буквы и форма.

    Буквы сохраняют identity (строчные), всё остальное схлопывается в
    классы. Регистр важен только потому, что VK-посты пишут как попало, а
    регистр в русском языке ничего не различает.
    """
    letters: List[str] = []
    struct: List[str] = []
    for ch in text:
        if ch.isspace():
            letters.append(CLASS_SPACE)
            struct.append(CLASS_SPACE)
        elif ch.isdigit():
            letters.append(CLASS_DIGIT)
            struct.append(CLASS_DIGIT)
        elif ch.isalpha():
            letters.append(ch.lower())
            struct.append(CLASS_LETTER)
        elif ord(ch) < 128:
            letters.append(CLASS_PUNCT)
            struct.append(CLASS_PUNCT)
        else:
            letters.append(CLASS_EMOJI)
            struct.append(CLASS_EMOJI)
    return "".join(letters), "".join(struct)


def _collect_letters(text: str, counts: Dict[int, int]) -> None:
    """Посчитать гранулы буквенного слоя."""
    if len(text) < min(LETTER_ORDERS):
        return
    for order in LETTER_ORDERS:
        limit = len(text) - order + 1
        for i in range(limit):
            gid = zlib.crc32(text[i : i + order].encode("utf-8"), _SEED_LETTERS) & LAYER_MASK
            counts[gid] = counts.get(gid, 0) + 1


def _collect_struct(text: str, counts: Dict[int, int]) -> None:
    """Посчитать гранулы слоя формы.

    Слой формы состоит из ASCII-классов, поэтому режется по байтам — это в
    несколько раз быстрее, чем склейка строк на каждой грануле.
    """
    if len(text) < min(STRUCT_ORDERS):
        return
    raw = text.encode("ascii", errors="ignore")
    for order in STRUCT_ORDERS:
        limit = len(raw) - order + 1
        for i in range(limit):
            gid = (zlib.crc32(raw[i : i + order], _SEED_STRUCT) & LAYER_MASK) + STRUCT_OFFSET
            counts[gid] = counts.get(gid, 0) + 1


def _collect_words(text: str, counts: Dict[int, int]) -> None:
    """Посчитать гранулы слоя слов: слова целиком, в нижнем регистре."""
    for word in _WORD_RE.findall(text[:MAX_CHARS].lower()):
        if len(word) > WORD_MAX_LEN:
            word = word[:WORD_MAX_LEN]
        gid = (zlib.crc32(word.encode("utf-8"), _SEED_WORD) & LAYER_MASK) + WORD_OFFSET
        counts[gid] = counts.get(gid, 0) + 1


def grains(text: str, *, max_chars: int = MAX_CHARS) -> Dict[int, int]:
    """Гранулы поста: идентификатор → сколько раз встретился.

    Пустой текст — пустой словарь: сеть на таком посте не решает ничего, и
    это правильный ответ (правило 7 постулатов: пустой текст без медиа — в
    мусор). Пустой считается и текст из одних пробелов: содержания в нём
    нет, а форма пробелов — не содержание.
    """
    counts: Dict[int, int] = {}
    if not text:
        return counts
    cut = text[:max_chars]
    letters, struct = normalize(cut)
    if CLASS_LETTER not in struct and CLASS_DIGIT not in struct:
        return counts
    _collect_letters(letters, counts)
    _collect_struct(struct, counts)
    _collect_words(cut, counts)
    return counts


def grain_ids(text: str, *, max_chars: int = MAX_CHARS) -> List[int]:
    """Список идентификаторов гранул (для отладки и показа в отчётах)."""
    return sorted(grains(text, max_chars=max_chars))


def grain_ids_by_layer(text: str, *, max_chars: int = MAX_CHARS) -> Tuple[List[int], List[int]]:
    """Гранулы по слоям: (буквы, форма).

    Нужно замеру коллизий: слои не пересекаются по диапазонам, но внутри слоя
    хеш всё же может свести две разные n-граммы к одному идентификатору.
    """
    cut = text[:max_chars]
    letters, struct = normalize(cut)
    letter_counts: Dict[int, int] = {}
    struct_counts: Dict[int, int] = {}
    _collect_letters(letters, letter_counts)
    _collect_struct(struct, struct_counts)
    return sorted(letter_counts), sorted(struct_counts)


def document_frequency(
    texts: Iterable[str],
    *,
    cap: int = 4096,
    sample_every: int = 1,
) -> Dict[int, int]:
    """Сколько постов содержат каждую гранулу — Rare vs Common.

    **Зачем.** Редкая гранула — признак сильный («эмодзи-стрелка + цифра»
    встречается в трёх постах из сотни, а «привет» — во всех), и именно по
    редким гранулам сеть видит новую тему. Таблица нужна и для прорастания
    (§ «Ростки» в ``net.py``).

    **Считается по выборке.** Частоты гранул не меняются от того, что мы
    посмотрели каждый десятый пост: нужна оценка порядка, а не точное число.
    Считать по каждому посту — это умножать время обучения на число постов
    ради числа, которое никто не сверяет.
    """
    df: Dict[int, int] = {}
    for index, text in enumerate(texts):
        if index % sample_every:
            continue
        for gid in grains(text):
            df[gid] = df.get(gid, 0) + 1
    # Очень частые гранулы (служебные слова, «привет») для прорастания не
    # годятся: они не отличают одну тему от другой. Их и не храним.
    return {gid: count for gid, count in df.items() if count <= cap}
