"""Headless-классификация постов на DeepSeek — замена облачной рутине (D-024).

**Зачем.** Вердикты HITL-классификатора до сих пор производит облачная
рутина-агент: она ходит в ``/api/classifier/pending``, читает постулаты, выносит
суждения и POST'ит их обратно. Мандат brain 2026-08-10 (решение владельца D-024)
требует перевести рутинные нейро-вызовы на прямой DeepSeek API — тем же
паттерном, что контент-конвейер: ключ из комнаты КАРМАНа, вызов из Celery по
cron'у, без облака и без включённого компьютера владельца.

**Что здесь на кону — не «накопление Корпуса».** На проде
``CLASSIFIER_ENFORCE_ENABLED=1``, и ``enforce.fetch_blocked_lips`` читает эти
вердикты напрямую: посты с действием ``delete``/``hold`` не попадают в сводку.
За трое суток (окно enforce) это ~2000 постов из ~4200. То есть модуль стоит на
пути публикации, а не сбоку от неё, и его отказ обязан быть тихим и fail-open —
нет вердикта, пост публикуется по обычным фильтрам.

**Постулаты идут системным сообщением, посты — пользовательским.** Постулаты
одинаковы для всех чанков прогона (``render_effective_postulates`` отдаёт базу
байт-в-байт, когда выученных правил нет — там это сделано ровно ради
prompt-cache). Стабильный префикс кэшируется у провайдера; переносить его в
пользовательскую часть значит платить за него на каждом чанке заново.

**Чанки режутся по регионам, но регионов в вызове может быть несколько.**
Батч ``fetch_pending`` собран round-robin'ом по регионам (чтобы никто не
голодал), но склейка (``merge_with``) — суждение о том, что два поста об одном
событии; посты соседних районов склеивать нельзя, а посты одного района нужно
видеть вместе. Поэтому батч перегруппировывается по региону, и каждый регион
идёт блоком. Сколько регионов в одном вызове — ``regions_per_chunk``
(по умолчанию 8): префикс правил платится за **вызов**, а не за пост, а при
2–3 постах на регион чанк размера 40 вырождался в «один вызов на регион»
(замер 10.11: 58 постов → 35 вызовов; при 8 регионах в вызове — 11 вызовов и
−54 % токенов). Склейка между регионами отсекается **кодом**
(``parse_chunk_response``), а не только промптом.

**Посты без текста пропускаются.** Их ~5% потока. Облачная рутина скачивала
вложения и смотрела на них; текстовая модель этого не может, а выдумывать по
одному заголовку — значит писать вердикт, который затем ЗАБЛОКИРУЕТ пост в
публикации. Пропуск оставляет пост без вердикта, то есть публикующимся по
обычным фильтрам — прежнее поведение, а не новое. Фоновая таска отсекает их
ещё в ``fetch_pending(text_only=True)``, до лимита батча: пост без вердикта
остаётся «свежим» всё окно и иначе занимал бы место на каждом прогоне.
Фильтр здесь остаётся для волнового пути (``prepublish``).
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from config.opencode import engine_enabled, paid_fallback_enabled
from modules import neural_usage
from modules.classifier.schema import ClassifierVerdict, parse_verdict_loose
from modules.deepseek_client import chat as _deepseek_chat

logger = logging.getLogger(__name__)


def chat(*, engine: Optional[str] = None, **kwargs: Any) -> Dict[str, Any]:
    """Вызов модели: **MiniMax — основной, платный Дипсик — страховка**.

    **Решение владельца 17.11: подстраховка возвращена.** «Дипсик вернуть на
    подстраховку, если Минимакс проморгал или не смог — то отдавать пропущенное
    Дипсику». То есть **любой** отказ MiniMax (не только ``pool_dead``) закрывает
    чанк платным Дипсиком: контент не должен теряться из-за того, что у
    бесплатного движка кончились очки или Карман не ответил.

    ⚠️ **Чем это платим.** Замер 16.11 показал ровно этот сценарий: автоматический
    фолбэк на любой отказ стоил **372 вызова Дипсика против ~414 успешных
    вызовов MiniMax — ровно 47 % трафика на платном движке**. Причина была не в
    «сбоях», а в паузе на полчаса после трёх подряд пустых аккаунтов: движок
    молчал час, а волны уходили в платный Дипсик.

    С тех пор пауза сокращена до 10 с, мёртвые аккаунты уходят в ``exclude=``,
    а пул помечается мёртвым после десяти пустых подряд (ADR-0017). То есть
    сегодня «проморгал» — это единичные отказы, а не половина суток. Но если
    MiniMax ляжет целиком, **весь трафик уйдёт в платный Дипсик** — поэтому
    рядом есть потолок ``CLASSIFIER_PAID_DAILY_CALLS`` (по умолчанию **выключен**:
    решать включение — владельцу) и весь расход виден в панели «Движок
    классификации» по журналу вызовов.

    ``engine`` — явный переключатель для путей, у которых свой движок
    (переписывание постов: ``REWRITE_ENGINE``). По умолчанию — общий
    ``CLASSIFIER_ENGINE``.
    """
    from modules import engine_guard

    name = (engine or os.getenv("CLASSIFIER_ENGINE") or "").strip().lower() or "deepseek"

    # Сколько постов в вызове — нужно журналу расхода: у Дипсика и Опенкода
    # такой сигнатуры нет, поэтому он забирается здесь, а в тело запроса не
    # идёт. В журнал ``neural_usage`` он попадает как объём потока.
    posts = int(kwargs.pop("posts", 0) or 0)
    # Задание агенту MiniMax: по потоку (классификация / переписывание / конвейер).
    # Классификатору своё задание не нужно — там дефолтное, по классификации.
    # Из kwargs убираем: платный Дипсик такого аргумента не знает, а задание
    # для него — лишнее.
    task = str(kwargs.pop("task", "") or "")

    # Управление платной страховкой **на уровне вызова**.
    #
    # ``paid_fallback`` — None (глобальная ручка ``CLASSIFIER_PAID_FALLBACK``),
    # True (платим всегда) или False (не платим никогда).
    # ``skip_paid_reasons`` — причины отказа, на которые платить не надо.
    #
    # Зачем второй список: переписывание — **косметика**, и платить за отказ
    # «бокс не дал место» бессмысленно (решение владельца 25.11: «когда слота
    # не хватает, первым должен уступать переписывание, а не классификация»).
    # Тот же отказ у классификации остаётся платным — там вердикт решает, что
    # вообще попадёт в ленту.
    paid_fallback = kwargs.pop("paid_fallback", None)
    skip_paid_reasons = kwargs.pop("skip_paid_reasons", None)

    # MiniMax Code — второй контур (ADR-0017). Пул аккаунтов с ежедневными
    # очками чекина; когда очки кончились у всех — это НЕ поломка движка,
    # поэтому причина тут «accounts_exhausted», а не «quota_exhausted»:
    # иначе общий предохранитель закрыл бы контур на полчаса из-за одного
    # аккаунта, тогда как пул разберётся сам.
    if name == "minimax":
        from modules.minimax_engine import NETWORK_REASONS, SELF_HEALED_REASONS
        from modules.minimax_engine import chat as _minimax_chat

        result = _minimax_chat(posts=posts, task=task, **kwargs)
        if result.get("ok"):
            engine_guard.note_result(True)
            return result
        reason = str(result.get("reason") or "engine_failed")
        detail = str(result.get("detail") or "")[:160]
        # Отказ, который движок **чинит сам**: повтор со сбросом состояния CLI
        # уже отработал внутри движка («диалог не сохранился», P280). Платить
        # за него не надо — решение владельца 02.12: «не платить, лечить
        # повтором». Чанк без вердикта дождётся следующего среза.
        if reason in SELF_HEALED_REASONS:
            logger.warning(
                "headless: MiniMax не ответил (%s%s) — отказ движок чинит сам "
                "(повтор со сбросом состояния), платная страховка пропущена, "
                "чанк без вердикта",
                reason,
                (", %s" % detail) if detail else "",
            )
            return result
        # **Сетевой отказ** (таймаут, обрыв, вендорский код 50113) — это не
        # «движок не ответил», это «канал не работает». Платная страховка тут
        # бесполезна: другой движок идёт по тому же каналу и тоже не ответит,
        # а деньги уже потрачены. Заказ владельца 14.12.2026: сетевую ошибку
        # **фиксируем как сетевую и повторяем позже**, а не оплачиваем другой
        # вызов. Чанк уходит без вердикта и дождётся следующего среза.
        if reason in NETWORK_REASONS:
            logger.warning(
                "headless: MiniMax не ответил (%s%s) — сетевая ошибка: платную "
                "страховку НЕ включаем (тот же канал не пройдёт), повторим позже, "
                "чанк без вердикта",
                reason,
                (", %s" % detail) if detail else "",
            )
            return result
        # ⚠️ ``engine_guard`` — предохранитель **free-тира** (каталог моделей
        # Опенкода), у него своя область отказа. Отказ MiniMax сюда не сдаём:
        # ``quota_exhausted`` открыл бы тот предохранитель на полчаса ради
        # чужого контура. У MiniMax свой предохранитель — общая пауза и счётчик
        # мёртвых аккаунтов внутри ``modules.minimax_engine``.
        if not paid_fallback_enabled():
            logger.warning(
                "headless: MiniMax не ответил (%s%s) — платная страховка выключена, "
                "чанк без вердикта",
                reason,
                (", %s" % detail) if detail else "",
            )
            return result
        if paid_fallback is False:
            logger.warning(
                "headless: MiniMax не ответил (%s%s) — этот поток не платит, " "чанк без вердикта",
                reason,
                (", %s" % detail) if detail else "",
            )
            return result
        if skip_paid_reasons and reason in set(skip_paid_reasons):
            logger.warning(
                "headless: MiniMax не ответил (%s%s) — отказ по ёмкости бокса, "
                "платная страховка пропущена, чанк без вердикта",
                reason,
                (", %s" % detail) if detail else "",
            )
            return result
        allowed, limit, spent = _paid_budget()
        if not allowed:
            logger.warning(
                "headless: дневной потолок платных вызовов исчерпан (%d из %d) — "
                "чанк без вердикта",
                spent,
                limit,
            )
            return result
        logger.warning(
            "headless: MiniMax не ответил (%s%s) — закрываем чанк платным Дипсиком",
            reason,
            (", %s" % detail) if detail else "",
        )
        return _deepseek_chat(posts=posts, **kwargs)

    if not engine_enabled():
        result = _deepseek_chat(posts=posts, **kwargs)
        engine_guard.note_result(bool(result.get("ok")), _guard_reason(result))
        return result

    # Опенкод (free-тир) — основной движок.
    if engine_guard.allow():
        from modules.opencode_engine import chat as _opencode_chat

        result = _opencode_chat(**kwargs)
        if result.get("ok"):
            engine_guard.note_result(True)
            return result
        reason = _guard_reason(result)
        engine_guard.note_result(False, reason)
        logger.warning(
            "headless: free-тир не ответил (%s) — закрываем чанк платным Дипсиком",
            reason,
        )
        if not paid_fallback_enabled():
            return result
    else:
        if not paid_fallback_enabled():
            return {"ok": False, "reason": "breaker_open"}
        logger.info("headless: предохранитель free-тира открыт — закрываем платным Дипсиком")

    # Страховка. Предохранитель free-тира здесь НЕ трогаем: его успех не
    # должен закрывать его собственный отказ.
    return _deepseek_chat(posts=posts, **kwargs)


#: Потолок платных вызовов на московские сутки (env ``CLASSIFIER_PAID_DAILY_CALLS``).
#: 0 — потолка нет (дефолт): решение владельца 17.11 — пропущенное MiniMax уходит
#: платному Дипсику без ограничения. Ненулевое значение — осознанный ручник:
#: тогда при лежащем MiniMax платный движок закрывает не больше N вызовов в
#: сутки, а дальше чанки идут без вердикта (fail-open), и деньги не текут
#: молча.
ENV_PAID_DAILY_CALLS = "CLASSIFIER_PAID_DAILY_CALLS"
DEFAULT_PAID_DAILY_CALLS = 0

#: Потоки, расход которых входит в потолок (заказ владельца 14.12.2026).
#:
#: Раньше потолок считал **только** классификацию (``label=headless``), а
#: платные вызовы переписывания постов (``post_rewrite``) и судьи объявлений
#: (``ad_judge``) в него не попадали: деньги тратились, а потолок этого не
#: видел — и «потолок не задан» читался как «денег не потрачено». Теперь в
#: счёт входят все потоки платного движка.
#:
#: ⚠️ Список живёт в ``modules.neural_usage`` — там же, где журнал: иначе гейт
#: и панель считали бы разные числа об одном потолке («одна память»).
PAID_FALLBACK_LABELS = neural_usage.PAID_LABELS


def _paid_budget() -> Tuple[bool, int, int]:
    """Хватает ли дневного потолка платных вызовов.

    Возвращает ``(можно, потолок, израсходовано)``. Потолок 0 — «без
    ограничений», тогда можно всегда.

    Считаем **по журналу вызовов**, а не по своему счётчику: так человек в
    панели и предохранитель видят одну и ту же величину (принцип «одна
    память»: две копии одного числа разъезжаются молча).

    Израсходовано — по **всем** платным потокам (``PAID_FALLBACK_LABELS``):
    потолок ограничивает расход денег, а не один из потоков.
    """
    try:
        limit = max(0, int(os.getenv(ENV_PAID_DAILY_CALLS, "") or DEFAULT_PAID_DAILY_CALLS))
    except ValueError:
        limit = DEFAULT_PAID_DAILY_CALLS
    if limit <= 0:
        return True, 0, 0
    try:
        from modules import neural_usage

        spent = _paid_calls_spent(neural_usage)
    except Exception:  # pragma: no cover — журнал недоступен ⇒ не блокируем движок
        logger.warning("headless: не удалось посчитать платные вызовы — прополок не делаем")
        return True, limit, 0
    return spent < limit, limit, spent


def _paid_calls_spent(neural_usage_module: Any) -> int:
    """Сколько платных вызовов ушло за сутки по потокам потолка.

    Считаем по списку потоков (``PAID_FALLBACK_LABELS``), а не по всем подряд:
    в журнале есть и служебные потоки, а потолок держит **пользовательский**
    расход (классификация, переписывание, судья объявлений).
    """
    try:
        return int(neural_usage_module.count_paid_calls(labels=PAID_FALLBACK_LABELS))
    except TypeError:
        # Старая сигнатура (только ``label``) — считаем по меткам по очереди.
        return sum(
            int(neural_usage_module.count_paid_calls(label=name)) for name in PAID_FALLBACK_LABELS
        )


def _guard_reason(result: Dict[str, Any]) -> str:
    """Причина отказа так, как её понимает предохранитель.

    ``engine_all_failed`` — общий контракт «движок не ответил», но у него
    разные причины с разной реакцией. Исчерпанная квота аккаунта приходит
    флагом ``quota`` и превращается в свой класс: у него отдельный, длинный
    предохранитель, потому что повтор через пять минут её не снимает.
    """
    if result.get("quota"):
        return "quota_exhausted"
    return str(result.get("reason") or "")


# Сколько постов уходит в один вызов. Больше — дешевле (постулаты не
# переплачиваются), но длиннее ответ и выше риск, что модель начнёт экономить на
# последних постах чанка.
#
# 40 с 26.10 (было 20, до того 10). Причина — замер 26.10: фоновая классификация
# делает 8 прогонов по 200 постов в сутки, а ``chunk_posts`` режет пачку **внутри
# региона** (склеивать районы нельзя: модель решает ``merge_with`` и сослалась бы
# на пост, которого не видела). Число вызовов на пачку равно ``ceil(n / chunk)``,
# поэтому размер чанка — прямой множитель расхода: на двух широких слотах
# 20 давало 194 вызова, 40 — 165. Потолок 40 держится на ``_MAX_TOKENS`` ответа:
# длиннее пачка — модель начинает экономить на последних постах.
# Цена: ответ на 40 вердиктов длиннее, поэтому обрыв JSON стал реальнее — его
# ловит ``_SPLIT_RETRY_REASONS`` в ``classify_posts`` (делим пачку пополам).
DEFAULT_CHUNK_SIZE = 40
# Потолок ответа. На один вердикт уходит ~120 токенов (тема, действие, короткое
# обоснование), 10 вердиктов ≈ 1200; берём с запасом на длинные reasoning.
# 240 вместо 220 с 2026-09-22: вердикт подрос на два поля (``urgent``,
# ``importance``). Потолок урезает ОТВЕТ, и упереться в него значит получить
# обрыв JSON на середине пачки — то есть потерять вердикты по уже оплаченным
# постам, а не сэкономить.
_MAX_TOKENS_PER_POST = 240
# Текст поста в промпте. Длиннее — деньги без пользы: тема и действие видны по
# первым абзацам, а хвост длинных постов это обычно контакты и хэштеги.
_POST_TEXT_CAP = 2000

# Отказы, которые лечатся меньшей пачкой: модель не отдала JSON целиком
# (обрезанный ответ, сломанный разбор). Сеть, квота и «пустой ответ» в этот
# набор не входят — деление пачки их не исправит, только сожжёт вызовы.
_SPLIT_RETRY_REASONS = ("truncated", "llm_unparseable")

TASK_PROMPT = """Ты — редактор районной новостной ленты ВКонтакте. Тебе дают пачку
собранных постов. По КАЖДОМУ вынеси вердикт по правилам ниже.

По каждому посту реши пять вещей:
1. **theme** — тема СТРОГО из канонического словаря тем в правилах ниже.
2. **action** — `publish` (годится в сводку), `delete` (мусор, не наше, реклама,
   перепечатка), `hold` (не уверен / нужен человек).
3. **merge_with** — если пост об ОДНОМ И ТОМ ЖЕ событии, что другой пост этой же
   пачки, перечисли его lip. Нет такого — пустой список.
4. **urgent** — `true` ТОЛЬКО для практической срочной информации жителям,
   которую поздно читать завтра: отключения электричества, воды, тепла, газа;
   перекрытия дорог и остановка транспорта; аварии и ремонт коммуникаций;
   официальные предупреждения об опасном явлении (МЧС, штормовое, паводок);
   срочный розыск пропавшего человека. Во ВСЕХ остальных случаях `false`.
   Криминальная хроника, ДТП, суды, военные сводки, смерти и соболезнования
   срочными НЕ считаются — даже когда выглядят громко.
5. **importance** — 0..100, насколько новость важна жителям района. Просмотры и
   лайки в карточке поста — подсказка, а не приговор: свежий пост их набрать
   ещё не успел, а перепечатка старой сенсации могла набрать много.

ЖЁСТКИЕ ПРАВИЛА:
- Не выдумывай фактов и не достраивай смысл: решай по тому, что написано.
- Не уверен между publish и delete — ставь `hold`. Ошибочный `delete` молча
  убирает новость из ленты района, и никто этого не заметит.
- `confidence` — честная оценка 0..100, а не вежливые 90 везде.
- `reasoning` — одна короткая фраза, до 200 символов.
- `urgent: true` двигает пост в ленте вперёд всех остальных, поэтому ставится
  редко. Сомневаешься — `false`.

Ответ — СТРОГО JSON, без markdown-обёртки:
{"verdicts": [{"lip": "...", "theme": "...", "action": "publish|delete|hold",
"merge_with": [], "split": false, "confidence": 0-100, "urgent": false,
"importance": 0-100, "reasoning": "..."}]}

Ровно один вердикт на каждый поданный пост, lip копируй дословно.

=== ПРАВИЛА КЛАССИФИКАЦИИ (постулаты) ===
"""


def has_text(post: Dict[str, Any]) -> bool:
    """Есть ли у поста текст, по которому вообще можно судить."""
    return bool(str(post.get("text") or post.get("post_text") or "").strip())


def _post_text(post: Dict[str, Any]) -> str:
    return str(post.get("text") or post.get("post_text") or "").strip()


def build_system_prompt(postulates: str) -> str:
    """Задача + эффективные постулаты. Одинаков для всех чанков прогона."""
    return TASK_PROMPT + (postulates or "").strip()


def _metrics_line(post: Dict[str, Any]) -> str:
    """Счётчики поста строкой. «—» там, где ВК ничего не прислал.

    Прочерк вместо нуля намеренно: «не измерено» и «ноль просмотров» — разные
    сведения, и подсовывать модели ноль вместо неизвестности значит врать ей
    про популярность свежего поста.
    """
    from utils.post_utils import post_counts

    c = post_counts(post)

    def _v(key: str) -> str:
        return "—" if c[key] is None else str(c[key])

    return (
        f"метрики: просмотры {_v('views')}, лайки {_v('likes')}, "
        f"репосты {_v('reposts')}, комментарии {_v('comments')}"
    )


def _age_line(post: Dict[str, Any]) -> str:
    """Возраст поста в часах на момент разбора. «—», если даты нет."""
    raw = post.get("date")
    if raw is None:
        published = post.get("published_at")
        if isinstance(published, datetime):
            hours = (datetime.utcnow() - published).total_seconds() / 3600.0
            return f"возраст: {max(0.0, hours):.1f} ч"
        return "возраст: —"
    try:
        hours = (time.time() - float(raw)) / 3600.0
    except (TypeError, ValueError):
        return "возраст: —"
    return f"возраст: {max(0.0, hours):.1f} ч"


def build_user_prompt(posts: Sequence[Dict[str, Any]]) -> str:
    """Пачка постов одного региона. lip — ключ, по которому вернётся вердикт.

    Метрики и возраст поехали в промпт 2026-09-22 (решение владельца): раньше
    модель судила только по тексту, а рейтинг считался после неё и отдельно,
    так что два сигнала о посте нигде не встречались. Цена — около двадцати
    токенов на пост.
    """
    parts: List[str] = []
    for i, p in enumerate(posts, 1):
        media = p.get("media") or []
        kinds = sorted({str(m.get("type")) for m in media if isinstance(m, dict) and m.get("type")})
        parts.append(
            "\n".join(
                [
                    f"### Пост {i}",
                    f"lip: {p.get('lip')}",
                    f"регион: {p.get('region_code') or '—'}",
                    f"тема сводки (подсказка сбора): {p.get('theme') or '—'}",
                    f"вложения: {', '.join(kinds) or 'нет'}",
                    _metrics_line(p),
                    _age_line(p),
                    f"текст: {_post_text(p)[:_POST_TEXT_CAP]}",
                ]
            )
        )
    return "\n\n".join(parts)


def group_by_region(posts: Sequence[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """Перегруппировать батч по регионам, сохраняя порядок внутри региона."""
    out: Dict[str, List[Dict[str, Any]]] = {}
    for p in posts:
        out.setdefault(str(p.get("region_code") or ""), []).append(p)
    return out


def chunk_posts(
    posts: Sequence[Dict[str, Any]],
    size: int = DEFAULT_CHUNK_SIZE,
    *,
    regions_per_chunk: int = 1,
) -> List[List[Dict[str, Any]]]:
    """Нарезать батч на чанки.

    ``regions_per_chunk=1`` (по умолчанию) — **чанк = один регион**: склейка
    (``merge_with``) — суждение «это одно событие», посты соседних районов
    склеивать нельзя, а посты одного района нужно видеть вместе.

    ``regions_per_chunk=N`` — в один вызов кладутся до N регионов (посты
    каждого региона подряд, блоками). Это **в N раз меньше вызовов**: префикс
    правил платится за вызов, а не за пост, а при 2–3 постах на регион чанк
    размера 40 всё равно вырождался в «один вызов на регион» (замер 10.11:
    58 постов → 35 вызовов).

    Склейка при смешанных регионах закрыта **кодом**, а не только промптом:
    ``parse_chunk_response`` отбрасывает ``merge_with`` за пределы региона.
    """
    size = max(1, int(size))
    n_regions = max(1, int(regions_per_chunk))
    groups = group_by_region(posts)

    if n_regions == 1:
        chunks: List[List[Dict[str, Any]]] = []
        for _region, group in sorted(groups.items()):
            for i in range(0, len(group), size):
                chunks.append(group[i : i + size])
        return chunks

    # Смешанный режим: до N регионов на вызов, каждый регион — блоком.
    chunks = []
    current: List[Dict[str, Any]] = []
    current_regions = 0
    for _region, group in sorted(groups.items()):
        for i in range(0, len(group), size):
            part = group[i : i + size]
            if current and (current_regions >= n_regions or len(current) + len(part) > size):
                chunks.append(current)
                current = []
                current_regions = 0
            current.extend(part)
            current_regions += 1
    if current:
        chunks.append(current)
    return chunks


def _extract_json(content: str) -> Optional[Dict[str, Any]]:
    """Достать JSON, даже если модель обернула его в ```json (частая привычка)."""
    raw = (content or "").strip()
    if raw.startswith("```"):
        raw = raw.split("```", 2)[1] if raw.count("```") >= 2 else raw.strip("`")
        if raw.lstrip().lower().startswith("json"):
            raw = raw.lstrip()[4:]
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        parsed = json.loads(raw[start : end + 1])
    except (json.JSONDecodeError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def parse_chunk_response(
    payload: Dict[str, Any], posts: Sequence[Dict[str, Any]]
) -> Tuple[List[ClassifierVerdict], List[str]]:
    """Разобрать ответ модели в вердикты. Возвращает ``(вердикты, причины отказов)``.

    Снапшот (text/url/region_code) подставляем СВОИ, а не эхо модели: он у нас
    уже есть, и просить модель переписывать текст поста — это платить за него
    второй раз и получать шанс на искажение.

    Вердикт с незнакомым ``lip`` отбрасывается: модель либо перепутала ключ,
    либо сочинила пост. Записать такой вердикт значит заблокировать чужую
    публикацию по чужому решению.
    """
    by_lip = {str(p.get("lip")): p for p in posts}
    verdicts: List[ClassifierVerdict] = []
    problems: List[str] = []
    seen: set = set()

    raw_list = payload.get("verdicts")
    if not isinstance(raw_list, list):
        return [], ["ответ без списка verdicts"]

    for raw in raw_list:
        v = parse_verdict_loose(raw)
        if v is None:
            problems.append("нечинимый вердикт (нет lip или theme)")
            continue
        post = by_lip.get(v.lip)
        if post is None:
            problems.append(f"незнакомый lip {v.lip!r}")
            continue
        if v.lip in seen:
            problems.append(f"дубль вердикта на {v.lip!r}")
            continue
        seen.add(v.lip)
        # Действие в поле темы тема обнуляет молча (schema.normalized_theme).
        # В сводке прогона это должно быть видно: молчание тут читалось бы как
        # «модель тематизировала пачку», хотя тематизации не случилось.
        if not v.normalized_theme():
            problems.append(f"действие в поле темы у {v.lip!r} — тема обнулена")
        # Склейка допустима только внутри поданной пачки — иначе модель
        # ссылается на пост, которого не видела.
        v.merge_with = [m for m in v.merge_with if m in by_lip and m != v.lip]
        # ...и только внутри СВОЕГО региона: склейка — суждение «одно и то же
        # событие», а посты разных районов склеивать нельзя. Когда чанк
        # смешивает регионы (режим regions_per_chunk>1), это правило держит
        # КОД, а не только промпт: модель может ошибиться, а цена ошибки —
        # чужой пост, объявленный дублем.
        own_region = str(post.get("region_code") or "")
        v.merge_with = [
            m for m in v.merge_with if str(by_lip[m].get("region_code") or "") == own_region
        ]
        v.text = _post_text(post)[:10000]
        v.url = str(post.get("url") or post.get("post_url") or "")[:300]
        v.region_code = str(post.get("region_code") or "")[:50]
        verdicts.append(v)

    missing = [lip for lip in by_lip if lip not in seen]
    if missing:
        problems.append(f"без вердикта осталось {len(missing)} пост(ов)")
    return verdicts, problems


def classify_chunk(
    posts: Sequence[Dict[str, Any]],
    *,
    postulates: str,
    model: Optional[str] = None,
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Один вызов модели на чанк. Никогда не бросает."""
    if not posts:
        return {"ok": True, "verdicts": [], "problems": [], "usage": None}

    result = chat(
        system=build_system_prompt(postulates),
        user=build_user_prompt(posts),
        temperature=0.2,
        max_tokens=_MAX_TOKENS_PER_POST * len(posts),
        json_object=True,
        model=model,
        timeout=timeout,
        label="headless",
        # Сколько постов было в чанке — в журнал расхода: без этого не видно,
        # сколько вызовов стоила порция (замер 16.11: 5 постов на вызов при
        # 16 000 токенов на вызов — вот откуда и съеденный аккаунт).
        posts=len(posts),
    )
    if not result.get("ok"):
        return {
            "ok": False,
            "reason": result.get("reason"),
            "detail": result.get("detail"),
            "verdicts": [],
            "problems": [],
            # Обрезанный по max_tokens вызов оплачен — его расход в учёт.
            "usage": result.get("usage"),
        }

    payload = _extract_json(str(result.get("content") or ""))
    if payload is None:
        return {
            "ok": False,
            "reason": "llm_unparseable",
            "verdicts": [],
            "problems": [],
            "usage": result.get("usage"),
        }

    verdicts, problems = parse_chunk_response(payload, posts)
    for v in verdicts:
        v.model = str(result.get("model") or "")[:100] or None
    return {
        "ok": True,
        "verdicts": verdicts,
        "problems": problems,
        "usage": result.get("usage"),
        "model": result.get("model"),
    }


def classify_posts(
    posts: Sequence[Dict[str, Any]],
    *,
    postulates: str,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    regions_per_chunk: int = 1,
    model: Optional[str] = None,
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Классифицировать батч. Возвращает вердикты + счётчики прогона.

    Отказ одного чанка не отменяет остальные: посты независимы, а прогон стоит
    денег. Причины отказов копятся в ``failures`` и уходят в лог целиком.

    ``regions_per_chunk`` — сколько регионов в одном вызове (1 = как было:
    чанк = один регион). Больше — вызовов меньше, а префикс правил платится за
    вызов, а не за пост.

    ``timeout`` — потолок одного чанка. Путь публикации передаёт короткий
    (``config.opencode.get_publish_timeout_for_engine``): волна не должна стоять в слоте
    воркера, пока free-тир думает. ``None`` — общий потолок движка.
    """
    with_text = [p for p in posts if has_text(p)]
    skipped_no_text = len(posts) - len(with_text)

    all_verdicts: List[ClassifierVerdict] = []
    problems: List[str] = []
    failures: List[str] = []
    tokens = 0
    chunks = chunk_posts(with_text, chunk_size, regions_per_chunk=regions_per_chunk)

    def _run(chunk: List[Dict[str, Any]], depth: int = 0) -> None:
        nonlocal tokens
        res = classify_chunk(chunk, postulates=postulates, model=model, timeout=timeout)
        usage = res.get("usage") or {}
        tokens += int(usage.get("total_tokens") or 0)
        if res.get("ok"):
            all_verdicts.extend(res["verdicts"])
            problems.extend(res["problems"])
            return
        reason = str(res.get("reason"))
        # Пачка больше — ответ длиннее, и обрыв на середине JSON теряет вердикты
        # по ВСЕМ её постам, хотя вызов уже оплачен. Поэтому пачку, которую
        # модель не отдала целиком, делим пополам и повторяем ровно один раз:
        # в редком отказе это два вызова вместо одного, зато оплаченные посты
        # не пропадают. Отказ сети и квоты делением не лечится — его не трогаем.
        if depth == 0 and len(chunk) > 1 and reason in _SPLIT_RETRY_REASONS:
            middle = len(chunk) // 2
            _run(chunk[:middle], depth + 1)
            _run(chunk[middle:], depth + 1)
            return
        failures.append(reason)

    def _drain() -> None:
        for chunk in chunks:
            _run(chunk)

    if engine_enabled():
        # Serve живёт ровно на батч (oneshot): воркер/таска его не носит
        # постоянно — боксу 1.5 ГБ (аудит 14.10). Порт уже занят живым
        # serve — переиспользуем; свободен — ребёнок, гасится в finally.
        from modules.opencode_engine import harness_server

        with harness_server():
            _drain()
    else:
        _drain()

    return {
        "verdicts": all_verdicts,
        "chunks": len(chunks),
        "posts_in": len(posts),
        "skipped_no_text": skipped_no_text,
        "failures": failures,
        "problems": problems,
        "tokens": tokens,
    }


def summarize(run: Dict[str, Any]) -> str:
    """Однострочная сводка прогона для лога."""
    return "posts=%s chunks=%s verdicts=%s skipped_no_text=%s failures=%s tokens=%s" % (
        run.get("posts_in"),
        run.get("chunks"),
        len(run.get("verdicts") or []),
        run.get("skipped_no_text"),
        len(run.get("failures") or []),
        run.get("tokens"),
    )


def actions_histogram(verdicts: Iterable[ClassifierVerdict]) -> Dict[str, int]:
    """Распределение действий — то, чем headless сверяется с рутиной."""
    out: Dict[str, int] = {}
    for v in verdicts:
        out[v.normalized_action()] = out.get(v.normalized_action(), 0) + 1
    return out
