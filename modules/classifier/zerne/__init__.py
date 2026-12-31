"""ЗЕРНО — микросеть сортировки постов Сарафана.

**Что это.** Своя технология построения маленьких сетей под одну задачу:
разложить пост на гранулы (куски текста по символам) и решить по ним ровно два
вопроса — **публиковать или нет** и **в какую тему**.

**Состав.**

* ``grains`` — признаки: символьные n-граммы трёх слоёв (буквы, форма, слова).
* ``net`` — сама сеть: створки, целые счётчики, нормированный подъём,
  протокол «перевес», затухание, ростки (предложения новых тем).
* ``linear`` — линейная ЗЕРНО (перцептрон по хешированным корзинам).
* ``sortpost`` — ЗЕРНО-СортПост (ZernoSP): логистика над словами и контекстом
  (OvR по умолчанию), переучиваемая голова темы (семейство ЗЕРНО, префикс SP).
* ``store`` — хранение: один файл, атомарная запись.
* ``corpus`` — размеченные посты из боевой базы и разделение по времени.
* ``rating`` — ЗЕРНО-Рейтинг (ZernoR): вторая, ультракомпактная сеть.
* ``discovery`` — ЗЕРНО-ДисКатегория (ZernoDC): категория сообщества-донора
  по названию и последним постам (softmax над хешированными признаками).
* ``hook`` — самообучение на правках оператора и вердиктах большой модели.

**Границы.** Сеть видит только текст. Правила, зависящие от района донора,
источника и медиа, остаются в детерминированном конвейере. Сеть не публикует
ничего сама — она либо предлагает сортировку, либо говорит «не знаю».
"""

from modules.classifier.zerne.discovery import ZernoDC
from modules.classifier.zerne.linear import LinearZerne
from modules.classifier.zerne.net import (
    HEAD_ACTION,
    HEAD_THEME,
    UNKNOWN,
    Decision,
    Head,
    Sprout,
    Zerne,
)
from modules.classifier.zerne.rating import ZernoR
from modules.classifier.zerne.sortpost import ZernoSP
from modules.classifier.zerne.store import (
    ZerneStoreError,
    default_path,
    load_net,
    load_net_safe,
    save_net,
)

#: Гранулы лежат в подмодуле ``modules.classifier.zerne.grains`` и намеренно не
#: переэкспортируются: имя ``grains`` на уровне пакета перекрыло бы подмодуль,
#: и ``import modules.classifier.zerne.grains as grains_mod`` отдавал бы
#: функцию вместо модуля. Импортировать: ``from modules.classifier.zerne.grains
#: import grains``.

__all__ = [
    "HEAD_ACTION",
    "HEAD_THEME",
    "UNKNOWN",
    "Decision",
    "Head",
    "LinearZerne",
    "Sprout",
    "Zerne",
    "ZernoDC",
    "ZernoR",
    "ZernoSP",
    "ZerneStoreError",
    "default_path",
    "load_net",
    "load_net_safe",
    "save_net",
]
