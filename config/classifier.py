"""Конфиг HITL-классификатора контента (ADR-0003).

Этап B (решение владельца 2026-07-05): классификацию делает облачная рутина
через HTTP-интерфейс (``/api/classifier``), а не Claude API. Ключ рутины —
``CLASSIFIER_INGEST_KEY`` (X-API-Key на ingest-эндпоинтах, как VK-шлюз).

Env vars:
  CLASSIFIER_INGEST_KEY       # секрет для облачной рутины (X-API-Key)
  CLASSIFIER_DISABLED=0       # аварийный kill-switch (1/true/yes/on → выкл.)
  CLASSIFIER_REGION_CODES     # allowlist кодов регионов для shadow (CSV);
                              # пусто = все регионы. Обкатка — один район.
  CLASSIFIER_PENDING_MAX=40   # потолок постов в одном /pending-батче
  CLASSIFIER_SOURCE_DAYS=3    # окно свежести источника (сутки): /pending видит
                              # только посты, собранные за последние N дней
  CLASSIFIER_PREPUBLISH_ENABLED=0     # классифицировать кандидатов ВНУТРИ волны,
                                      # до первой публикации (см.
                                      # modules/classifier/prepublish.py); дефолт выкл
  CLASSIFIER_SELECTION_ENABLED=0      # отбор В сводку по меткам нейросети
                                      # (звено 5, шаг 2): в волне остаются только
                                      # publish-посты, при молчании фильтра —
                                      # политика деградации владельца (см.
                                      # modules/classifier/selection.py); дефолт выкл
  CLASSIFIER_ADVERTISEMENT_FILTER_ENABLED=1
                                      # редакционная отсечка «advertisement» (шаг 5):
                                      # 1 — режет (дефолт, нынешнее поведение),
                                      # 0 — снята везде (шаг 3 звена 5, P091)
  CLASSIFIER_ADVERTISEMENT_FILTER_EXEMPT_REGIONS
                                      # CSV кодов регионов, где отсечка
                                      # «advertisement» НЕ применяется: проба на
                                      # одном районе (P091, рекомендация). Пусто —
                                      # отсечка работает везде, как сейчас
  CLASSIFIER_DISTILL_ENABLED=0        # автоматическая чеканка правил еженедельным
                                      # beat-слотом classifier-distill-weekly;
                                      # дефолт выкл — правила чеканит ручная
                                      # дистилляция из чата (памятка /distill),
                                      # две ветки по одному сырью плодят дубли
  CLASSIFIER_RULE_STALE_DAYS=90       # aging: approved-правило старше порога без
                                      # подачи в постулаты → подсветка в панели
  CLASSIFIER_RULES_SNAPSHOT_PATH      # файл снапшота выученных правил (beat);
                                      # дефолт logs/classifier_learned_rules_snapshot.md
  METRICS_FETCH_WORKERS=3     # сколько батчей wall.getById тянуть параллельно
                              # (круг обновления метрик, 1..4; 1 = выключить)
  RATING_VIEWS_ALPHA=0.25     # показатель степени при просмотрах в рейтинге
                              # отбора; 0.5 = нынешняя post_popularity, 0 = охват
  ZERNE_RATING_ENABLED=0      # рейтинг ZernoR (zerne-rating/3) вместо post_rating;
                              # дефолт выкл, откат одной переменной
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import List, Set

logger = logging.getLogger(__name__)

# Файл-корректировщик («классификационные постулаты», ADR-0003 §E) — в репо,
# версия = git. Подаётся в промпт классификатора (рутины/API).
POSTULATES_PATH = Path(__file__).resolve().parent / "classification_postulates.md"

# Сжатая версия правилника (ADR-0016): база + выученные правила в одном файле.
# Живёт ОТДЕЛЬНО от боевой базы не по вкусу, а по существу: выученные правила
# здесь заморожены снимком, а в боевом пути они живые (БД, ADR-0005) — новое
# утверждённое правило оператора обязано доехать до промпта без пересборки файла.
# Подменять базу этим файлом нельзя: замёрзший выученный слой тихо перестаёт
# расти, и пропавший пост не выдаёт себя ошибкой.
COMPACT_POSTULATES_PATH = Path(__file__).resolve().parent / "classification_postulates.compact.md"

# Режимы правильника локального контура (env ``LOCAL_ENGINE_RULEBOOK``).
LOCAL_RULEBOOK_EFFECTIVE = "effective"  # база (git) + живые выученные из БД
LOCAL_RULEBOOK_COMPACT = "compact"  # сжатый файл целиком (ADR-0016)


def get_ingest_key() -> str:
    """Секрет облачной рутины (env ``CLASSIFIER_INGEST_KEY``). Пусто = ingest выключен."""
    return (os.getenv("CLASSIFIER_INGEST_KEY") or "").strip()


def classifier_disabled() -> bool:
    """Kill-switch классификатора (env ``CLASSIFIER_DISABLED``). Дефолт — включён."""
    return os.getenv("CLASSIFIER_DISABLED", "0").strip().lower() in ("1", "true", "yes", "on")


def advertisement_filter_exempt_regions() -> Set[str]:
    """Коды регионов, где отсечка ``advertisement`` **не применяется**.

    env ``CLASSIFIER_ADVERTISEMENT_FILTER_EXEMPT_REGIONS`` (CSV кодов регионов).
    Пусто → пустое множество → отсечка работает везде, то есть нынешнее
    поведение.

    **Зачем это отдельный список, а не ещё один флаг.** P091 требует снять
    отсечку **пробой на одном районе** («а не разом на сети»): цена шага мерится
    фактической причиной, и сеть трогать раньше замера нельзя. Глобальный флаг
    для такой пробы не годится — он снимает отсечку сразу везде.
    """
    raw = os.getenv("CLASSIFIER_ADVERTISEMENT_FILTER_EXEMPT_REGIONS", "") or ""
    return {c.strip().lower() for c in raw.replace(";", ",").split(",") if c.strip()}


def advertisement_filter_enabled(region_code: str = "") -> bool:
    """Редакционная отсечка ``advertisement`` (шаг 5) — kill-switch шага 3 звена 5.

    env ``CLASSIFIER_ADVERTISEMENT_FILTER_ENABLED``. **Дефолт — включён** (то есть
    нынешнее поведение); выключение снимает отсечку, и тогда её работу делает
    вердикт движка с рейтингом.

    **Что при этом НЕ трогается.** Бан-защитные шаги 5a (``hard_spam``) и 5c
    (``is_marked_advertisement``) остаются включены всегда: первый ловит скам,
    второй — чужую размеченную рекламу, которую движок структурно не видит (в
    payload классификатора поля ``marked_as_ads`` нет вовсе, см. P091 §2). Флаг
    снимает только СРЕДНЮЮ отсечку — ту самую, которую P091 называл «слепой
    второй редактор»: она резала «Продам помидоры», которые утверждённые правила
    16, 22 и 26 велят публиковать.

    Замер 19.11 (окно 02.11–18.11, аудит сбора + вердикты): отсечка режет
    6 246 постов за 17 суток, из них 4 567 с вердиктом, и **44 % из них движок
    считает публикуемыми** — то есть почти вдвое больше, чем он режет. Это тот
    же класс, что замер 12.08 (43 %): за два месяца расхождение не сошло на
    нет. Подробности — ``docs/pending/P091-*.md``.

    **Региональное исключение.** ``region_code`` — код региона поста (пусто →
    исключений не бывает). Регион из
    ``CLASSIFIER_ADVERTISEMENT_FILTER_EXEMPT_REGIONS`` отсечку **не получает**:
    это режим «проба на одном районе» из P091 (замер фактической цены на
    одном районе вместо разом на сети). Два ключа не исключают друг друга:
    глобальный ``=0`` снимает отсечку везде, исключение — только в
    перечисленных регионах.

    Отключение — решение владельца (шаг 3 звена 5, 20.11); цена шага мерить
    фактической причиной, а не пере-выведенной (P091 §6), поэтому по умолчанию
    флаг остаётся включённым, а переключение — одно env + рестарт.
    """
    raw = os.getenv("CLASSIFIER_ADVERTISEMENT_FILTER_ENABLED", "1").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    code = (region_code or "").strip().lower()
    if code and code in advertisement_filter_exempt_regions():
        return False
    return True


def get_region_allowlist() -> List[str]:
    """Коды регионов для shadow (env ``CLASSIFIER_REGION_CODES``, CSV).

    Пусто → пустой список → «все регионы» (интерпретируется вызывающим кодом
    как отсутствие фильтра). Обкатка — один район (решение владельца).
    """
    raw = os.getenv("CLASSIFIER_REGION_CODES", "") or ""
    return [c.strip() for c in raw.replace(";", ",").split(",") if c.strip()]


def get_pending_max() -> int:
    """Потолок постов в одном ``/pending``-батче (env ``CLASSIFIER_PENDING_MAX``)."""
    try:
        return max(1, min(200, int(os.getenv("CLASSIFIER_PENDING_MAX", "40"))))
    except ValueError:
        return 40


def get_source_days() -> int:
    """Окно свежести источника ``/pending`` в сутках (env ``CLASSIFIER_SOURCE_DAYS``).

    Классификатор видит только посты, собранные за последние N дней — чтобы в
    ленту не попадало старьё, которое в сводку уже не пойдёт. Считается по
    ``collected_at`` аудита сбора (прокси даты публикации: механически-старые
    посты фильтр отсекает ещё при сборе, поэтому собранное — свежее).
    Границы 1..30.

    **Дефолт 1, а не 3 (решение владельца 2026-08-19: «жить только свежим»).**
    Трое суток окна означали, что после любой остановки движка фоновая таска
    неделями доедала посты, которым в сводку уже нельзя по правилу возраста
    (тогда 72 часа, с 2026-09-22 — сутки, что довод только усиливает):
    после аварии 16-18.08 в окне копилось под 7000 постов при пропускной
    способности 1600 в сутки, и backlog на панели переставал что-либо значить.
    Свежее теперь размечается прямо в волне (``prepublish``), так что широкое
    окно кормит уже только мусорную корзину.
    """
    try:
        return max(1, min(30, int(os.getenv("CLASSIFIER_SOURCE_DAYS", "1"))))
    except ValueError:
        return 1


def get_rule_stale_days() -> int:
    """Порог aging выученного правила в сутках (env ``CLASSIFIER_RULE_STALE_DAYS``).

    approved-правило, не подававшееся в эффективные постулаты дольше порога
    (по ``last_effective_at``), подсвечивается в панели как кандидат на вывод
    (retire, ADR-0005 §Aging / pool #033). Границы 7..365, дефолт 90.
    """
    try:
        return max(7, min(365, int(os.getenv("CLASSIFIER_RULE_STALE_DAYS", "90"))))
    except ValueError:
        return 90


def get_distill_window_days() -> int:
    """Окно сырья для дистилляции в сутках (env ``CLASSIFIER_DISTILL_WINDOW_DAYS``).

    Сколько дней правок оператора смотрит дистиллятор. Границы 7..365,
    дефолт **30**.

    ⚠️ Почему окно настраиваемое (замер 08.12.2026): правки оператора идут
    не каждый день, а волнами — в бою они были 30.10 и 06.11, потом поток
    встал. При жёстких 30 сутках на тихом участке дистиллятор видит пустое
    сырьё и честно рапортует ``not-enough-material`` — это правильный исход,
    но кандидатов не появляется неделями, и слой ``proposed`` выглядит сломанным.

    Окно шире сырья НЕ делает правила менее строгими: порог осмысленности
    (``MIN_CORRECTIONS``) и проверка «пересказ поста» остаются теми же, а
    отсечка по дате — единственное, что меняется.
    """
    try:
        return max(7, min(365, int(os.getenv("CLASSIFIER_DISTILL_WINDOW_DAYS", "30"))))
    except ValueError:
        return 30


def get_rules_snapshot_path() -> Path:
    """Путь файла-снапшота выученных правил (env ``CLASSIFIER_RULES_SNAPSHOT_PATH``).

    Пишется beat-джобой ``snapshot_learned_rules`` ежедневно. Путь должен быть
    **untracked** (дефолт под ``logs/``): tracked-файл, перезаписанный на проде,
    сломал бы ``git pull`` грязным деревом (PR-only, ADR-0002). Захват снапшота
    в git-историю — шагом dev-сессии (см. docs/ops/hitl-classifier-routine.md).
    """
    raw = (os.getenv("CLASSIFIER_RULES_SNAPSHOT_PATH") or "").strip()
    return Path(raw) if raw else Path("logs") / "classifier_learned_rules_snapshot.md"


def headless_enabled() -> bool:
    """Включена ли headless-классификация на DeepSeek (env ``CLASSIFIER_HEADLESS_ENABLED``).

    **Выключено по умолчанию, и это не осторожность ради осторожности.** Пока
    работает облачная рутина, оба источника пишут в одну таблицу, а
    ``record_verdicts`` идемпотентен по ``lip`` — кто успел, того и вердикт.
    Включать headless можно только ВМЕСТО рутины, иначе прогоны воруют друг у
    друга посты, счёт идёт за оба, а сверка «кто как решил» становится
    невозможной: на одном посте вердикт ровно один.

    Порядок перехода: сверка на общих постах (``scripts/classifier_headless_compare.py``,
    ничего не пишет) → выключить рутину → поднять этот флаг → через неделю
    удалить рутину.
    """
    return os.getenv("CLASSIFIER_HEADLESS_ENABLED", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def distill_enabled() -> bool:
    """Чеканит ли правила автоматическая ветка (env ``CLASSIFIER_DISTILL_ENABLED``).

    **Выключено по умолчанию: правила чеканит ручная дистилляция из чата**
    (памятка ``/distill``), а еженедельный beat-слот ``classifier-distill-weekly``
    молчит, пока флаг не поднят.

    До 2026-09-04 у слота не было своего флага — он гейтился
    ``CLASSIFIER_HEADLESS_ENABLED``. Тот включает КЛАССИФИКАЦИЮ ПОТОКА и на проде
    стоит в ``1``, поэтому «пока дистилляция делается вручную» из докстринга задачи
    не наступало никогда: обе ветки читали одни и те же правки оператора и писали
    в одну панель. Результат — 8 черновиков от 31.08, каждый пересказывал уже
    утверждённое правило. Дедуп по ``norm_key`` их не ловит и не должен: ключ —
    нормализованный ТЕКСТ правила, то есть защита от дословного повтора; учить
    отсев пересказов смысловому сравнению дороже, чем просто не плодить их
    (решение владельца 2026-09-04 — дедуп остаётся алгоритмическим).

    Разводить ветки флагом, а не «договорённостью», обязательно: обе пишут
    ``proposed`` в ``classification_rules``, и разобраться, чей черновик перед
    тобой, оператор может только по полю ``source``.
    """
    return os.getenv("CLASSIFIER_DISTILL_ENABLED", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def get_headless_chunk_size() -> int:
    """Постов в одном вызове модели (env ``CLASSIFIER_HEADLESS_CHUNK``). Границы 1..40.

    Дефолт 40 с 26.10 (было 20, до того 10). Причина — замер 26.10: квота
    free-тира тратится вызовами, а не волнами, и число вызовов на пачку равно
    ``ceil(кандидатов / chunk)``. На живых данных два широких слота дали
    165 вызовов при 40 против 194 при 20. Потолок 40 — предел ``_MAX_TOKENS``
    ответа: дальше модель начинает экономить на последних постах пачки.
    См. ``headless.DEFAULT_CHUNK_SIZE`` и ``docs/OPTIMIZATION_PLAN_2026-10.md``.
    """
    try:
        return max(1, min(40, int(os.getenv("CLASSIFIER_HEADLESS_CHUNK", "40"))))
    except ValueError:
        return 40


def get_minimax_chunk_size() -> int:
    """Постов в одном вызове **MiniMax** (env ``MINIMAX_CHUNK_SIZE``). Границы 1..40.

    Отдель от ``CLASSIFIER_HEADLESS_CHUNK`` не из упрямства: у Дипсика вызов —
    это HTTP-запрос (дефолт 40 ещё с 26.10, замер: 165 вызовов вместо 194), а у
    MiniMax вызов — это **запуск агента-CLI**: отдельный процесс, который заново
    читает правилник и тратит ~16 000 токенов на вызов.

    На проде чанк был опущен до 5 **общим** параметром — и Дипсик, и MiniMax
    работали по пять постов (замер 16.11: 165 чанков на 609 постов в
    фоновых прогонах). Минимаксу 20 — потому что на 40 постах агент рвёт JSON
    (длинный ответ), а деление пачки пополам — это лишний оплаченный вызов.
    """
    try:
        return max(1, min(40, int(os.getenv("MINIMAX_CHUNK_SIZE", "20"))))
    except ValueError:
        return 20


def get_chunk_size_for_engine() -> int:
    """Размер чанка под текущий движок (``CLASSIFIER_ENGINE``).

    Одна точка решения: две копии разошлись бы молча (как с фолбэком).
    """
    engine = (os.getenv("CLASSIFIER_ENGINE") or "").strip().lower()
    if engine == "minimax":
        return get_minimax_chunk_size()
    return get_headless_chunk_size()


def get_headless_regions_per_chunk() -> int:
    """Сколько регионов в одном вызове модели (env ``CLASSIFIER_HEADLESS_REGIONS_PER_CHUNK``).

    Границы 1..16. Дефолт **8** (замер 10.11, 300 постов золотой выборки):

    | регионов в вызове | вызовов | токенов | action | theme |
    |---|---|---|---|---|
    | 1 (было) | 36 | 389,5K | 84,3 % | 83,3 % |
    | 2 | 22 | 272,4K (−30 %) | 83,3 % | 87,0 % |
    | 4 | 14 | 205,8K (−47 %) | 83,3 % | 85,2 % |
    | **8** | **11** | **180,2K (−54 %)** | **85,4 %** | **85,2 %** |

    Отказов чанков (обрыв ответа) — 0 во всех вариантах. Разброс качества по
    action (±1–2 п.п.) — шум прогона (модель не детерминирована), а theme при
    смешивании стабильно чуть лучше.

    По умолчанию 1 — как было: чанк = один регион, потому что склейка
    (``merge_with``) — суждение «одно и то же событие», а посты разных
    районов склеивать нельзя.

    Больше единицы — в один вызов кладутся несколько регионов. Это **в N раз
    меньше вызовов**, а префикс правил платится за вызов, а не за пост: при
    2–3 постах на регион чанк размера 40 вырождался в «один вызов на регион»
    (замер 10.11: 58 постов → 35 вызовов). Смешанные регионы разделены
    **кодом**: ``parse_chunk_response`` отбрасывает ``merge_with`` за пределы
    региона, даже если модель ошиблась.
    """
    try:
        return max(1, min(16, int(os.getenv("CLASSIFIER_HEADLESS_REGIONS_PER_CHUNK", "8"))))
    except ValueError:
        return 8


def get_prepublish_min_candidates() -> int:
    """Порог, ниже которого prepublish НЕ зовёт модель (env ``..._MIN_CANDIDATES``).

    Замер 25.10: из 1319 вызовов гейта за сутки **946 приходились на один**
    кандидат и 735 на два. Постулаты в промпте одинаковы для любой пачки, то
    есть такой вызов стоит почти столько же, сколько пачка из десяти, — а в
    выпуск всё равно попадает не больше ``MAX_POSTS_PER_BULLETIN`` (3) постов.
    Ниже порога волна идёт по детерминированным фильтрам: это та же политика
    fail-open, что и при отказе движка, только выбранная заранее, а не после
    таймаута. Границы 1..40; ``1`` возвращает прежнее поведение.

    Дефолт 15 с 26.10 (было 3). Матрица «порог × чанк» на живых данных:
    при ``floor=3`` два широких слота давали 165 вызовов, при 15 — 48.
    Цена названа владельцу: волны с 3–14 кандидатами нейро-проверку больше
    не проходят. См. ``docs/OPTIMIZATION_PLAN_2026-10.md``.
    """
    try:
        return max(1, min(40, int(os.getenv("CLASSIFIER_PREPUBLISH_MIN_CANDIDATES", "15"))))
    except ValueError:
        return 15


def get_metrics_fetch_workers() -> int:
    """Сколько батчей ``wall.getById`` тянуть параллельно (env ``METRICS_FETCH_WORKERS``).

    Границы 1..4. Больше и не нужно: частоту для ВК задаёт не наша сеть, а общий
    per-token тормоз (``enforce_token_rate_limit``, 0.4 с на вызов ≈ 2.5 запроса
    в секунду) — он выравнивает поток запросов при любом числе потоков, а потоки
    убирают простой на ожидании ответа. Замер на проде 22.10: круг обновления
    метрик — **151 батч**, в один поток 265 с, в три потока 87 с, разобранных
    метрик столько же (15 003). ``1`` — выключить (поведение до 22.10).
    """
    try:
        return max(1, min(4, int(os.getenv("METRICS_FETCH_WORKERS", "3"))))
    except ValueError:
        return 3


def read_postulates() -> str:
    """Текст файла-корректировщика (для промпта рутины/API). Нет файла → ''."""
    try:
        return POSTULATES_PATH.read_text(encoding="utf-8")
    except OSError:
        return ""


def read_compact_postulates() -> str:
    """Текст сжатого правилника (ADR-0016). Нет файла → ''.

    Отдельная функция, а не флаг у :func:`read_postulates`: файла два, и
    подменить один другим нельзя — у них разный срок жизни (см.
    ``COMPACT_POSTULATES_PATH``).
    """
    try:
        return COMPACT_POSTULATES_PATH.read_text(encoding="utf-8")
    except OSError:
        return ""


def get_local_rulebook_mode() -> str:
    """Какой правилник у локального контура (env ``LOCAL_ENGINE_RULEBOOK``).

    ``effective`` (дефолт) — боевой путь: база из git + живые выученные правила
    из БД. ``compact`` — сжатый файл целиком: нужен локальной модели, у которой
    окно контекста режется, и промпт должен быть коротким (ADR-0016).

    Неизвестное значение читается как ``effective`` и логируется: опечатка в env
    не должна молча переключить контур на другой промпт посреди волны.
    """
    raw = (os.getenv("LOCAL_ENGINE_RULEBOOK") or "").strip().lower()
    if not raw:
        return LOCAL_RULEBOOK_EFFECTIVE
    if raw in (LOCAL_RULEBOOK_EFFECTIVE, LOCAL_RULEBOOK_COMPACT):
        return raw
    logger.warning(
        "classifier: неизвестный LOCAL_ENGINE_RULEBOOK=%s — работаем как %s",
        raw,
        LOCAL_RULEBOOK_EFFECTIVE,
    )
    return LOCAL_RULEBOOK_EFFECTIVE


# Показатель степени при просмотрах в рейтинге отбора (звено 5, шаг 1).
# score = engagement / (views + 1) ** alpha
#   alpha = 0.5 — нынешняя post_popularity (рейтинг вовлечённости: маленькая
#                 группа с высоким откликом обгоняет районный хит)
#   alpha = 0.25 — дефолт: охват весомее, но не решает в одиночку
#   alpha = 0   — чистый абсолютный охват
# Наружу вынесен сознательно: это редакционная настройка, её подбирают на
# данных через витрину /api/classifier-review/rating/top, а не в коде.
RATING_VIEWS_ALPHA_DEFAULT = 0.25


# Границы разумного для показателя степени. 0 — чистый охват, 1 — просмотры в
# знаменателе в полную силу (сильнее нынешней 0.5). Всё, что вне, формулу не
# настраивает, а ломает: alpha < 0 переворачивает смысл (охват начинает
# УМНОЖАТЬСЯ и районный хит забивает всё), alpha > 1 схлопывает верхушку в
# посты с двумя просмотрами.
RATING_VIEWS_ALPHA_MIN = 0.0
RATING_VIEWS_ALPHA_MAX = 1.0


def get_rating_views_alpha() -> float:
    """Показатель степени при просмотрах (env ``RATING_VIEWS_ALPHA``).

    Нечитаемое значение — это дефолт, а не исключение: опечатка в env не
    должна ронять отбор посреди волны публикации.

    Тем же дефолтом читается и значение вне диапазона — включая ``nan`` и
    ``inf``, которые ``float()`` принимает молча. ``nan`` особенно тих: все
    сравнения с ним ложны, сортировка витрины перестала бы упорядочивать
    что-либо, и выглядело бы это как «рейтинг почему-то странный», а не как
    ошибка в env.
    """
    raw = (os.getenv("RATING_VIEWS_ALPHA") or "").strip()
    if not raw:
        return RATING_VIEWS_ALPHA_DEFAULT
    try:
        value = float(raw)
    except ValueError:
        return RATING_VIEWS_ALPHA_DEFAULT
    # not (min <= value <= max) вместо or-цепочки: так же ловится nan, для
    # которого любое сравнение даёт False.
    if not (RATING_VIEWS_ALPHA_MIN <= value <= RATING_VIEWS_ALPHA_MAX):
        logger.warning(
            "RATING_VIEWS_ALPHA=%r вне диапазона %s..%s — берём дефолт %s",
            raw,
            RATING_VIEWS_ALPHA_MIN,
            RATING_VIEWS_ALPHA_MAX,
            RATING_VIEWS_ALPHA_DEFAULT,
        )
        return RATING_VIEWS_ALPHA_DEFAULT
    return value


# ─────────────────────────── Квоты тем (заказ владельца 2026-08-30) ───────────


def theme_quota_enabled() -> bool:
    """Применять ли потолки долей тем (env ``CLASSIFIER_THEME_QUOTA_ENABLED``).

    Дефолт — выкл: журнал публикаций должен сутки поработать вхолостую, иначе
    первая же волна посчитает доли по пустому знаменателю. Запрет темы
    (``share_percent = 0``) от этого гейта НЕ зависит — он работает всегда, иначе
    выключение квот молча вернуло бы в ленту то, что владелец запретил.
    """
    return os.getenv("CLASSIFIER_THEME_QUOTA_ENABLED", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def get_theme_quota_window_hours() -> int:
    """Окно, за которое считаются доли (env ``CLASSIFIER_THEME_QUOTA_WINDOW_HOURS``).

    Дефолт 24 — решение владельца: форма ленты держится каждый день. Окно
    **скользящее**, а не календарные сутки: календарный день даёт обрыв в
    полночь, и утренняя волна стартовала бы с пустым счётчиком, не ограниченная
    ничем, а вечерние душились бы. Границы 1..720 (месяц).
    """
    try:
        return max(1, min(720, int(os.getenv("CLASSIFIER_THEME_QUOTA_WINDOW_HOURS", "24"))))
    except ValueError:
        return 24


def get_theme_quota_min_posts() -> int:
    """Сколько постов вернуть, если квота вычистила волну целиком.

    Env ``CLASSIFIER_THEME_QUOTA_MIN_POSTS``, дефолт 1: молчащая районная лента
    хуже небольшого перебора по доле. Ноль отключает правило. Границы 0..5.
    """
    try:
        return max(0, min(5, int(os.getenv("CLASSIFIER_THEME_QUOTA_MIN_POSTS", "1"))))
    except ValueError:
        return 1
