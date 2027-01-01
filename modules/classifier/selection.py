"""Отбор в сводку ПО МЕТКАМ нейросети + политика деградации (звено 5, D-024).

**Смена смысла вердикта.** До сих пор вердикт работал вычитанием:
``enforce.fetch_blocked_lips`` убирал ``delete``/``hold`` из кандидатов, а сам
отбор вели алгоритмические фильтры. Метка ``publish`` не значила «взять» — она
значила «не мешать». Здесь наоборот: в сводку идут посты с ``publish``, а
редакционные фильтры отключаются как второй, слепой редактор.

**П.3 разбора 21.08 — решение владельца 2026-11-02: «нет вердикта» НЕ значит
«не публиковать».** Гейт стал вычитающим по-настоящему: он блокирует ровно то,
что ОСУДИЛ (``delete``/``hold``), а посты без вердикта идут по обычным фильтрам.
Раньше отбор брал ТОЛЬКО ``publish``, и «нет вердикта» молча означало «не
публиковать» — это и было то самое п.3, которое «так никто и не решал».

Сколько стоило это молчание: 269 постов на 72 района (3.7/сутки) — лента голодала
не потому, что движок отказывал, а потому, что его не спросили (P210).

Три разных «нет вердикта», и разница между ними обязана остаться разной:

- **движок молчит на весь регион** — политика деградации ниже (пропуск волны,
  затем алгоритмы);
- **вердикты прочитать не удалось** — это чтение, а не отказ движка: права на
  fail-open у него нет, отбор остаётся прежним (публикуем только явные
  ``publish``);
- **движок судил, но конкретный пост не судил** (пост без текста, чанк не
  дошёл) — публикуется по обычным фильтрам.

Аварийный тормоз: ``CLASSIFIER_SELECTION_FAIL_OPEN=0`` возвращает прежнее
поведение без выката кода.

**Зачем меняем.** Измерено 2026-08-12: из 2313 постов, отброшенных алгоритмами,
ИИ-фильтр считает публикуемыми 995 (43%) — фильтр ``advertisement`` резал
«Продам помидоры» и «Продаю свежий мёд», ровно то, что утверждённые правила 16,
22 и 26 велят публиковать. Два редактора с противоположными инструкциями, и
слепой побеждал, потому что стоял первым. Обратная сторона важнее: алгоритмы
пропускают спам, за который блокируют аккаунт владельца (бан до 18.08.2026).

**Политика деградации — решение владельца, а не общий приём.** Если вердиктов
по кандидатам волны нет (DeepSeek лёг, ключ кончился, сайт провайдера упал):

1. **Первая волна — пропускается.** Ничего не публикуем и ждём.
2. **Вторая волна подряд — публикуем алгоритмами**, но ТОЛЬКО её саму.
   Пропущенная волна не досылается: два поста подряд в ленту — хуже, чем один
   пропуск. Догонять упущенное нельзя.
3. Первая же успешная волна сбрасывает счётчик.

**Молчание нейросети — событие, о котором сообщают.** Не «тихо переживём»:
владелец должен узнать, что фильтр встал, и разобраться (кончились токены, лёг
провайдер, отозван ключ). Поэтому пропуск волны шлёт Telegram-алёрт с cooldown.

Состояние волн живёт в Redis по ключу ``(регион, тема)``: волны идут по
расписанию тем, и «вторая волна подряд» считается внутри своей темы — у
``novost`` и ``afisha`` разные календари, смешивать их счётчики значит
пропускать публикации там, где всё в порядке.

**Граница триггера — кандидаты волны, а не регион (27.10).** Пока движок
отвечает, разница не видна: свежие посты судит ``prepublish`` той же волны, и
``publish`` у них уже есть. Но когда квота мертва, в окне остаются только
вчерашние вердикты: регион «размечен», а кандидаты — нет, и отбор молча
выкидывал всё, не доходя до политики деградации. Замер 27.10: 8818 кандидатов
→ 98 постов, 85 % волн с ``отобрано=0``; ``skip-wave`` — 2 раза, ``fallback`` —
0 из 609. Поэтому ``apply_wave_selection`` спрашивает
:func:`fetch_wave_judged_lips` про конкретных кандидатов, и только пустой ответ
считает «движок не смотрел».
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional, Set, Tuple

logger = logging.getLogger(__name__)

KEY_PREFIX = "setka:classifier_selection"
# Сколько живёт отметка «волна пропущена». Больше суток держать бессмысленно:
# если фильтр молчал сутки, это уже не «пропустим волну», а инцидент.
_SKIP_TTL_SECONDS = 26 * 3600
# Напоминание об простое — общесистемное, раз в час (заказ владельца 2026-09-28:
# десятки регионов слали каждый своё, телефон пищал непрерывно). Первый
# заметивший регион шлёт, остальные час молчат. Детали по волнам — в логе
# (`classifier selection: фильтр молчит`), а не в телефоне.
ALERT_COOLDOWN_SECONDS = 3600

MODE_VERDICTS = "verdicts"  # отбор по меткам — норма
MODE_SKIP_WAVE = "skip-wave"  # вердиктов нет, первая волна — молчим
MODE_FALLBACK = "algorithmic-fallback"  # вердиктов нет вторую волну — алгоритмы
MODE_NO_VERDICT = "no-verdict"  # движка НЕ звали — вердиктов нет, но это не его молчание


async def fetch_publish_map(session, region_code: str) -> Dict[str, Optional[str]]:
    """lip → канон-тема для постов, которые нейро-вердикт РАЗРЕШАЕТ в сводку.

    Зеркало ``enforce.fetch_blocked_lips`` с той же семантикой правки оператора
    (``verdict_type='action'``, ``outcome='correct'``) — правка человека главнее
    решения ИИ в обе стороны. Окно свежести то же, что у источника
    классификатора: посты старше него в сводку и так не идут.

    Fail-closed НЕ делаем: ошибка чтения → пустой набор, а вызывающий по пустому
    набору уйдёт в политику деградации (пропуск волны + алёрт). Тихо
    опубликовать всё подряд при сломанной БД — ровно тот сценарий, из-за
    которого аккаунт улетает в бан.
    """
    from datetime import datetime, timedelta

    from sqlalchemy import select

    try:
        from config.classifier import get_source_days
        from database.models_extended import ClassificationCorrection, ContentClassification
        from modules.classifier.service import _theme_canon_map, canonicalize_theme

        cutoff = datetime.utcnow() - timedelta(days=get_source_days())
        rows = (
            await session.execute(
                select(
                    ContentClassification.id,
                    ContentClassification.lip,
                    ContentClassification.verdict,
                ).where(
                    ContentClassification.created_at >= cutoff,
                    ContentClassification.region_code == region_code,
                )
            )
        ).all()
        if not rows:
            # Тип возврата — Dict[str, Optional[str]]; пустой set здесь ронял
            # квоту тем в _apply_quota (`publish_map.get` → AttributeError) и
            # оставлял её fail-open. 26.12–27.12 в логе 150 таких падений.
            return {}

        corr_rows = (
            await session.execute(
                select(
                    ClassificationCorrection.classification_id,
                    ClassificationCorrection.verdict_type,
                    ClassificationCorrection.operator_value,
                ).where(
                    ClassificationCorrection.classification_id.in_([r[0] for r in rows]),
                    ClassificationCorrection.verdict_type.in_(("action", "theme")),
                    ClassificationCorrection.outcome == "correct",
                )
            )
        ).all()
        operator_action = {cid: val for cid, vtype, val in corr_rows if vtype == "action"}
        operator_theme = {cid: val for cid, vtype, val in corr_rows if vtype == "theme"}

        canon = await _theme_canon_map(session)
        allowed: Dict[str, Optional[str]] = {}
        for cid, lip, verdict in rows:
            action = operator_action.get(cid)
            if action is None:
                action = ((verdict or {}).get("action") or "").strip().lower()
            else:
                action = str(action or "").strip().lower()
            if action != "publish":
                continue
            # Тема — тем же правилом, что и действие: правка человека главнее
            # решения ИИ. Раньше здесь читалось только `action`, поэтому тема
            # вердикта на отбор не влияла вовсе — и запрещённая рубрика ехала в
            # ленту, если у поста стоял publish.
            raw_theme = operator_theme.get(cid)
            if raw_theme is None:
                raw_theme = (verdict or {}).get("theme")
            allowed[lip] = canonicalize_theme(raw_theme, canon)
        return allowed
    except Exception as e:  # noqa: BLE001 — наблюдаемость не роняет публикацию
        logger.warning("classifier selection: чтение вердиктов не удалось: %s", e)
        return {}


async def fetch_urgent_lips(session, region_code: str) -> Set[str]:
    """lip'ы, помеченные вердиктом как практически срочные для жителей.

    Отключения света и воды, перекрытия, аварии на сетях, официальные
    предупреждения. Решение владельца 2026-09-22: такой пост идёт в ленту
    вперёд рейтинга, потому что свежему сообщению об аварии просто неоткуда
    взять просмотры, а нужно оно людям именно сейчас.

    Окно то же, что у ``fetch_publish_map`` — окно свежести классификатора.
    Правки оператора здесь НЕ читаются: тип коррекции для срочности ещё не
    заведён (``verdict_type`` знает только action/theme/merge), и молча
    подставлять вместо него чужое поле значило бы врать о происхождении
    решения. Хвост записан в PENDING.

    Fail-open: любая ошибка → пустое множество, то есть порядок публикации
    прежний, чисто по рейтингу. Срочность — ускоритель, и ломаться она обязана
    в сторону обычного поведения, а не пропуска волны.
    """
    from datetime import datetime, timedelta

    from sqlalchemy import select

    try:
        from config.classifier import get_source_days
        from database.models_extended import ContentClassification

        cutoff = datetime.utcnow() - timedelta(days=get_source_days())
        rows = (
            await session.execute(
                select(ContentClassification.lip, ContentClassification.verdict).where(
                    ContentClassification.created_at >= cutoff,
                    ContentClassification.region_code == region_code,
                )
            )
        ).all()
        return {lip for lip, verdict in rows if bool((verdict or {}).get("urgent"))}
    except Exception as e:  # noqa: BLE001 — срочность не имеет права ронять волну
        logger.warning("classifier selection: чтение срочности не удалось: %s", e)
        return set()


async def fetch_publish_lips(session, region_code: str) -> Set[str]:
    """Только lip'ы, разрешённые вердиктом. Тонкая обёртка над ``fetch_publish_map``.

    Осталась отдельной функцией, потому что у неё есть свой потребитель
    (``modules.classifier.rating.top_by_rating``), которому тема не нужна, и
    десяток тестов, подменяющих её монкейпатчем.
    """
    return set(await fetch_publish_map(session, region_code))


async def fetch_wave_judged_lips(session, lips: Set[str], region_code: str) -> Optional[Set[str]]:
    """Какие из этих lip'ов движок РАССМАТРИВАЛ (любой вердикт, не только publish).

    Нужно, чтобы различить два разных ``отобрано=0``: «движок посмотрел и запретил»
    и «движок не смотрел вовсе». Второе — состояние деградации: 27.10 квота
    free-тира стояла, вердиктов на свежие посты не было, и волна молча
    публиковала ноль при 20–30 кандидатах (замер: 8818 кандидатов → 98 постов,
    85 % волн пустые). Политика деградации владельца при этом не срабатывала:
    её триггер смотрел на вердикты региона целиком, а не на кандидатов волны.

    Возвращает ``None``, если проверить не удалось. Вызывающий обязан прочитать
    это как «судил» и не переключаться на алгоритмы: публиковать непроверенное
    из-за сбоя БД — ровно тот риск, ради которого отбор по меткам и заведён.
    """
    if not lips:
        return set()
    if session is None:
        return None

    from datetime import datetime, timedelta

    from sqlalchemy import select

    try:
        from config.classifier import get_source_days
        from database.models_extended import ContentClassification

        cutoff = datetime.utcnow() - timedelta(days=get_source_days())
        rows = (
            await session.execute(
                select(ContentClassification.lip).where(
                    ContentClassification.lip.in_(list(lips)),
                    ContentClassification.region_code == region_code,
                    ContentClassification.created_at >= cutoff,
                )
            )
        ).all()
        return {str(lip) for (lip,) in rows}
    except Exception as e:  # noqa: BLE001 — усилитель, не точка отказа
        logger.warning("classifier selection: проверка вердиктов волны не удалась: %s", e)
        return None


async def fetch_wave_actions(session, lips: Set[str], region_code: str) -> Optional[Dict[str, str]]:
    """lip → эффективное действие вердикта по кандидатам ВОЛНЫ.

    Решение владельца 2026-11-02 (п.3 разбора 21.08): пост без вердикта
    публикуется по обычным фильтрам, поэтому гейт становится вычитающим — он
    блокирует ровно то, что ОСУДИЛ, и не больше. Для этого отбору нужно знать
    действия движка по конкретным кандидатам волны, а не по всему региону:
    волна — десятки постов, регион — тысячи вердиктов.

    Правка оператора главнее решения ИИ — та же семантика, что у карты publish
    (``fetch_publish_map``): «action» из ``ClassificationCorrection``.

    None — прочитать не удалось. Разница решает судьбу ленты: пустое множество
    означало бы «движок никого не осудил» (тогда посты без вердикта идут), а
    неизвестность — «не знаю, кого осудил» (тогда непроверенное не выпускаем,
    это чтение, а не отказ движка).
    """
    if not lips:
        return {}
    if session is None:
        return None

    from datetime import datetime, timedelta

    from sqlalchemy import select

    try:
        from config.classifier import get_source_days
        from database.models_extended import ClassificationCorrection, ContentClassification

        cutoff = datetime.utcnow() - timedelta(days=get_source_days())
        rows = (
            await session.execute(
                select(
                    ContentClassification.id,
                    ContentClassification.lip,
                    ContentClassification.verdict,
                ).where(
                    ContentClassification.lip.in_(list(lips)),
                    ContentClassification.region_code == region_code,
                    ContentClassification.created_at >= cutoff,
                )
            )
        ).all()
        if not rows:
            return {}

        corr_rows = (
            await session.execute(
                select(
                    ClassificationCorrection.classification_id,
                    ClassificationCorrection.verdict_type,
                    ClassificationCorrection.operator_value,
                ).where(
                    ClassificationCorrection.classification_id.in_([r[0] for r in rows]),
                    ClassificationCorrection.verdict_type == "action",
                    ClassificationCorrection.outcome == "correct",
                )
            )
        ).all()
        operator_action = {cid: val for cid, vtype, val in corr_rows if vtype == "action"}

        actions: Dict[str, str] = {}
        for cid, lip, verdict in rows:
            action = operator_action.get(cid)
            if action is None:
                action = ((verdict or {}).get("action") or "").strip().lower()
            else:
                action = str(action or "").strip().lower()
            actions[str(lip)] = action
        return actions
    except Exception as e:  # noqa: BLE001 — усилитель, не точка отказа
        logger.warning("classifier selection: действия вердиктов волны не удалось: %s", e)
        return None


def _skip_key(region_code: str, theme: str) -> str:
    return f"{KEY_PREFIX}:skipped:{region_code}:{theme}"


def _alert_key() -> str:
    # Ключ общесистемный, без региона: фильтр встаёт сразу для всей сети, и
    # отдельное письмо от каждого региона — гарантированный способ научить
    # владельца не читать эти алёрты (потоп 22–28.09 при простое DeepSeek).
    return f"{KEY_PREFIX}:alert_cooldown"


def _redis_client_or_none() -> Any:
    """Sync-клиент Redis для политики деградации (или ``None``).

    Отдельная **синхронная** функция: её зовут из потока. Клиент создаётся
    и используется вне петли — из корутины connect с ретраями заблокировал бы
    поток петли воркера (P253).
    """
    try:
        from modules.notifications.storage import NotificationsStorage

        return NotificationsStorage().redis_client
    except Exception:  # noqa: BLE001 — без Redis политика деградирует сама
        logger.debug("classifier selection: redis unavailable", exc_info=True)
        return None


def decide_mode(
    *,
    publish_lips: Set[str],
    region_code: str,
    theme: str,
    redis_client: Any = None,
) -> Tuple[str, bool]:
    """Выбрать режим волны. Возвращает ``(режим, слать_ли_алёрт)``.

    Вердикты есть → ``verdicts`` и сброс отметки пропуска.
    Вердиктов нет, отметки нет → ``skip-wave``, ставим отметку, алёрт.
    Вердиктов нет, отметка есть → ``algorithmic-fallback``, отметку снимаем
    (следующий отказ снова начнёт с пропуска волны — политика повторяется, а не
    залипает в режиме алгоритмов навсегда).

    Без Redis отметку хранить негде: тогда единственное безопасное поведение —
    пропустить волну и сообщить. Молча уйти в алгоритмы значит выпустить в ленту
    то, за что банят аккаунт.
    """
    if publish_lips:
        if redis_client is not None:
            try:
                redis_client.delete(_skip_key(region_code, theme))
            except Exception:  # noqa: BLE001
                pass
        return MODE_VERDICTS, False

    if redis_client is None:
        logger.warning(
            "classifier selection: вердиктов нет и Redis недоступен (%s/%s) — пропускаем волну",
            region_code,
            theme,
        )
        return MODE_SKIP_WAVE, True

    try:
        already_skipped = bool(redis_client.get(_skip_key(region_code, theme)))
    except Exception:  # noqa: BLE001
        already_skipped = False

    if already_skipped:
        try:
            redis_client.delete(_skip_key(region_code, theme))
        except Exception:  # noqa: BLE001
            pass
        logger.warning(
            "classifier selection: вердиктов нет вторую волну (%s/%s) — публикуем алгоритмами, "
            "пропущенную волну НЕ досылаем",
            region_code,
            theme,
        )
        return MODE_FALLBACK, True

    try:
        redis_client.setex(_skip_key(region_code, theme), _SKIP_TTL_SECONDS, 1)
    except Exception:  # noqa: BLE001
        pass
    return MODE_SKIP_WAVE, True


def format_alert(*, mode: str, region_code: str, theme: str) -> str:
    """Текст Telegram-алёрта о молчании ИИ-фильтра.

    Текст общесистемный: фильтр встаёт сразу для всей сети, поэтому называть
    регион и тему как суть проблемы — врать (проблема не в этом регионе).
    Регион-триггер остаётся в сигнатуре и в логе вызывающего, в телефон едет
    только состояние контура.
    """
    if mode == MODE_SKIP_WAVE:
        head = "⚠️ <b>ИИ-фильтр молчит — волны пропускаются</b>"
        tail = (
            "Волны <b>не публикуются</b>. Если на следующих волнах вердиктов снова не "
            "будет, сводки выйдут на алгоритмических фильтрах — а они пропускают спам."
        )
    else:
        head = "🚨 <b>ИИ-фильтр молчит — публикуем алгоритмами</b>"
        tail = (
            "Сводки выходят на алгоритмических фильтрах. Пропущенные волны НЕ "
            "досылаются. Алгоритмы пропускают спам — разберись с фильтром."
        )
    return "\n".join(
        [
            head,
            "",
            "Что проверить: кончились ли токены DeepSeek, жив ли их API, "
            "не отозван ли ключ в комнате КАРМАНа.",
            "",
            "Детали по волнам — в логе: "
            "<code>grep 'classifier selection: фильтр молчит'</code>.",
            "",
            tail,
        ]
    )


def maybe_alert(
    *,
    mode: str,
    region_code: str,
    theme: str,
    telegram_token: Optional[str],
    chat_id: Optional[str],
    redis_client: Any = None,
) -> str:
    """Послать алёрт о молчании фильтра (общесистемный cooldown).

    Cooldown ОДИН на всю сеть, а не по региону и не по паре регион+тема: если
    фильтр встал, он встал для всех тем и регионов сразу, и отдельное письмо от
    каждого — гарантированный способ научить владельца не читать эти алёрты
    (заказ 2026-09-28: напоминание раз в час, детали — в логе).
    """
    if not telegram_token or not chat_id:
        return "skipped:no-telegram-config"
    if redis_client is not None:
        try:
            if redis_client.get(_alert_key()):
                return "skipped:cooldown"
        except Exception:  # noqa: BLE001
            pass
    try:
        from modules import telegram_http as tg_http

        resp = tg_http.post(
            f"https://api.telegram.org/bot{telegram_token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": format_alert(mode=mode, region_code=region_code, theme=theme),
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
        )
        if resp.status_code != 200:
            return f"error:http-{resp.status_code}"
    except Exception as e:  # noqa: BLE001
        return f"error:{type(e).__name__}"

    if redis_client is not None:
        try:
            redis_client.setex(_alert_key(), ALERT_COOLDOWN_SECONDS, 1)
        except Exception:  # noqa: BLE001
            pass
    return "alert-sent"


MODE_DISABLED = "disabled"  # гейт выключен — волна идёт как раньше


def selection_enabled() -> bool:
    """Отбирать ли в сводку по меткам (env, дефолт — выкл; зеркало prepublish)."""
    import os

    return os.getenv("CLASSIFIER_SELECTION_ENABLED", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def selection_fail_open() -> bool:
    """Публиковать ли посты, по которым движок не вынес вердикта.

    Решение владельца 2026-11-02 (п.3 разбора 21.08): «нет вердикта» НЕ значит
    «не публиковать» — такой пост идёт по обычным фильтрам, а гейт блокирует
    только осуждённое.

    Дефолт — включено: это утверждённая политика, а не эксперимент. Флаг
    оставлен аварийным тормозом: снять эффект можно переменной на боксе, без
    выката кода — лента 72 районов не должна ждать релиз, чтобы её починить.
    """
    import os

    return os.getenv("CLASSIFIER_SELECTION_FAIL_OPEN", "1").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


async def _fetch_theme_shares(session) -> Dict[str, Optional[float]]:
    """Доли тем из словаря: ``{тема: процент}``. Служебные темы пропускаем.

    «Мусор» не публикуется вовсе, «соседи» идут отдельным каналом со своим
    расписанием — потолок для них был бы ручкой, ни к чему не подключённой.
    """
    from sqlalchemy import select

    from database.models_extended import ClassifierTheme

    rows = (
        await session.execute(
            select(
                ClassifierTheme.name,
                ClassifierTheme.share_percent,
                ClassifierTheme.is_service,
            )
        )
    ).all()
    return {
        str(name): (None if share is None else float(share))
        for name, share, is_service in rows
        if not is_service
    }


# Состояние квоты для поля «квота=» строки отбора. До 2026-09-11 там печаталось
# «не применялась» в трёх разных случаях: гейт выключен; квота отработала и
# ничего не срезала; квота срезала пост, а правило непустой волны его вернуло
# (Малмыж, 11.09 12:21). По такой строке нельзя было отличить выключенную квоту
# от работающей — ровно то, от чего эта строка должна была защищать.
QUOTA_EMPTY = "empty"  # резать нечего: волна пуста ещё до квоты
QUOTA_NO_SESSION = "no_session"  # без сессии БД (юнит-тесты политики деградации)
QUOTA_OFF = "off"  # гейт выключен, и запретов (доля 0) нет
QUOTA_NO_SHARES = "no_shares"  # гейт включён, но ни одной доли не задано
QUOTA_BANS_ONLY = "bans_only"  # гейт выключен, действуют только запреты
QUOTA_APPLIED = "applied"  # потолки отработали — срезали или нет
QUOTA_RESCUED = "rescued"  # квота вычистила волну, правило непустой волны вернуло лучшее
QUOTA_ERROR = "error"  # отказ, fail-open

_QUOTA_LABELS = {
    QUOTA_EMPTY: "резать нечего",
    QUOTA_NO_SESSION: "без сессии БД",
    QUOTA_OFF: "выключена",
    QUOTA_NO_SHARES: "долей не задано",
    QUOTA_ERROR: "сбой, fail-open",
}


def quota_log_label(state: str, dropped: Dict[str, int], rescued: int = 0) -> str:
    """Текст поля «квота=» — по состоянию квоты, а не по пустоте словаря убранного.

    Словарь убранного считается ПОСЛЕ правила непустой волны (он обязан сходиться
    со сводкой), поэтому сам по себе не говорит, работала ли квота: волна из одного
    срезанного и возвращённого поста даёт пустой словарь.
    """
    if state == QUOTA_RESCUED:
        tail = f", убрано {dropped}" if dropped else ""
        return f"волна опустела, возвращено {rescued}{tail}"
    if state in (QUOTA_APPLIED, QUOTA_BANS_ONLY):
        prefix = "только запреты: " if state == QUOTA_BANS_ONLY else ""
        return prefix + (str(dropped) if dropped else "ничего не срезала")
    return _QUOTA_LABELS.get(state, state)


async def _apply_quota(
    session,
    selected,
    *,
    region_code: str,
    theme_of,
) -> Tuple[list, Dict[str, int], str, int]:
    """Применить потолки долей тем. Fail-open: любой отказ → вход без изменений.

    Возвращает ``(оставленные, убрано_по_темам, состояние, возвращено_спасением)``,
    где состояние — одна из констант ``QUOTA_*`` выше; нужно для строки лога.

    Запрет темы (доля 0) работает ВСЕГДА, а потолки — только под гейтом
    ``CLASSIFIER_THEME_QUOTA_ENABLED``. Разделение нарочное: гейт нужен, чтобы
    журнал публикаций сутки поработал вхолостую и знаменатель перестал быть
    пустым, но запрет владельца ждать сутки не должен.
    """
    if not selected:
        return selected, {}, QUOTA_EMPTY, 0
    # Без сессии читать нечего: так зовут отбор юнит-тесты политики деградации,
    # и ERROR-лог в этом случае был бы ложной тревогой ровно того класса, который
    # приучает не читать логи.
    if session is None:
        return selected, {}, QUOTA_NO_SESSION, 0
    try:
        from config.classifier import (
            get_theme_quota_min_posts,
            get_theme_quota_window_hours,
            theme_quota_enabled,
        )
        from modules.classifier.quota import HEADLINER_SLOTS, apply_theme_quota
        from modules.publication_journal import fetch_published_counts

        gate = theme_quota_enabled()
        shares = await _fetch_theme_shares(session)
        if not gate:
            shares = {t: v for t, v in shares.items() if v is not None and float(v) <= 0}
        shares = {t: v for t, v in shares.items() if v is not None}
        if not shares:
            return selected, {}, (QUOTA_NO_SHARES if gate else QUOTA_OFF), 0

        published: Dict[str, int] = {}
        slots = HEADLINER_SLOTS
        if gate:
            published = await fetch_published_counts(
                session, region_code, window_hours=get_theme_quota_window_hours()
            )
            # Мест в ленте, которые добавляет эта волна: сводка плюс хедлайнер.
            # Берём сетевой дефолт, а не эффективное значение региона: конфиг
            # региона сюда не приезжает, а расхождение стоит долей процента в
            # знаменателе — меньше, чем цена лишнего параметра в сигнатуре,
            # которую пришлось бы протащить через обе точки вызова.
            from modules.bulletin_pipeline_settings import DEFAULT_PIPELINE

            slots = int(DEFAULT_PIPELINE.get("max_posts_per_bulletin", 3)) + HEADLINER_SLOTS

        from config.classifier import get_rating_views_alpha
        from utils.post_utils import post_rating_of

        alpha = get_rating_views_alpha()
        rescued: list = []

        def rating_of(post):
            # ZernoR кладёт балл в пост один раз (rating_runtime); ключ есть у
            # всех оценённых постов, даже если балл None (просмотры не измерены).
            if isinstance(post, dict) and "_zerno_rating" in post:
                return post.get("_zerno_rating")
            return post_rating_of(post, alpha=alpha)

        kept, dropped = apply_theme_quota(
            selected,
            theme_of=theme_of,
            rating_of=rating_of,
            shares=shares,
            published=published,
            slots=slots,
            min_posts=get_theme_quota_min_posts(),
            on_rescue=rescued.append,
        )
        if rescued:
            return kept, dropped, QUOTA_RESCUED, rescued[0]
        return kept, dropped, (QUOTA_APPLIED if gate else QUOTA_BANS_ONLY), 0
    except Exception as e:  # noqa: BLE001 — квота не важнее волны
        logger.error("theme quota failed — fail-open: %s", e, exc_info=True)
        return selected, {}, QUOTA_ERROR, 0


async def apply_wave_selection(
    session,
    posts,
    *,
    region_code: str,
    theme: str,
    engine_state: Optional[str] = None,
) -> Tuple[list, str, int]:
    """Единственная точка входа отбора для волны публикации (звено 5, шаг 2).

    Возвращает ``(посты, режим, сколько_убрано)``. Порядок в волне жёсткий:
    вызывается ПОСЛЕ prepublish — тот доклассифицирует свежесобранное и
    записывает вердикты, которые здесь читает ``fetch_publish_lips``. Обратный
    порядок оставил бы свежие посты без вердиктов, и отбор «только publish»
    выбрасывал бы их все.

    ``engine_state`` — состояние движка из ``prepublish`` (``ENGINE_*``).
    **Без него отбор путал «движок молчит» с «движка не звали».** Замер
    21.11: 90 волн прошли мимо модели сознательно («меньше порога — не зовём»),
    и ещё 52 увидели «ни одного вердикта» → политика деградации объявила
    движок молчащим → 31 волна пропущена целиком, публикаций ноль, а движок
    тем временем отдавал вердикты в фоновом классификаторе без единой ошибки.
    Теперь молчанием считается только «звали, а не ответил» (``ENGINE_FAILED``).

    Redis и Telegram-конфиг добываются здесь, а не пробрасываются через волну:
    отказ любого из них деградирует политику (см. ``decide_mode``/``maybe_alert``),
    но не меняет сигнатуру вызова. Любой НЕполитический отказ — fail-open с
    ERROR: усилитель, не точка отказа (тот же контракт, что у prepublish).
    """
    if not selection_enabled() or not posts:
        return list(posts), MODE_DISABLED, 0

    try:
        from modules.classifier.prepublish import (
            ENGINE_NOT_CONSULTED_FLOOR,
            ENGINE_NOT_CONSULTED_GATE,
            post_lip,
        )

        publish_map = await fetch_publish_map(session, region_code)
        publish_lips = set(publish_map)

        # Клиент и вся работа с ним — вне петли (P253): и создание, и команды.
        redis_client = await asyncio.to_thread(_redis_client_or_none)

        # Триггер деградации считается ПО КАНДИДАТАМ ВОЛНЫ, а не по региону.
        # Пока движок жив, свежие посты судит `prepublish` этой же волны, и они
        # попадают в `publish_lips`. Когда он мёртв по квоте, в окне остаются
        # только вчерашние вердикты: регион «размечен», кандидаты — нет, и отбор
        # молча выкидывал всё (замер 27.10: 8818 кандидатов → 98 постов, 85 %
        # волн с `отобрано=0`). Политика владельца (первая волна — пропуск,
        # вторая — алгоритмы) не срабатывала ни разу: смотреть надо было на
        # волну. `None` = проверить не удалось → ведём себя как раньше.
        #
        # Спрашиваем только про посты С ТЕКСТОМ: headless такие пропускает
        # намеренно (`has_text`), вердикта у них не будет никогда, и без этого
        # фильтра волна из одних безтекстовых считалась бы «движок молчит».
        from modules.classifier.headless import has_text

        wave_lips = {post_lip(p) for p in posts if has_text(p)}
        judged = (
            await fetch_wave_judged_lips(session, wave_lips, region_code) if wave_lips else None
        )
        wave_unjudged = judged is not None and not judged

        # Движка НЕ звали — порог по числу кандидатов, выключенный гейт или сбой
        # ДО вызова. Молчания тут нет: вердиктов не будет и на следующей волне
        # тоже, а политика деградации вычла бы волну целиком — и ноль
        # публикаций. Значит это НЕ молчание движка: волна идёт по обычным
        # фильтрам, гейт блокирует только осуждённое ранее.
        engine_not_consulted = engine_state in (
            ENGINE_NOT_CONSULTED_FLOOR,
            ENGINE_NOT_CONSULTED_GATE,
        )

        if wave_unjudged and engine_not_consulted:
            mode, need_alert = MODE_NO_VERDICT, False
            # Серия пропущенных волн прерывается: эта волна не пропущена.
            if redis_client is not None:
                try:
                    await asyncio.to_thread(redis_client.delete, _skip_key(region_code, theme))
                except Exception:  # noqa: BLE001
                    pass
        else:
            # ``decide_mode`` ходит в Redis синхронным клиентом — из корутины
            # он заблокировал бы поток петли (P253). В поток.
            mode, need_alert = await asyncio.to_thread(
                decide_mode,
                publish_lips=set() if wave_unjudged else publish_lips,
                region_code=region_code,
                theme=theme,
                redis_client=redis_client,
            )

        # Префикс нарочно НЕ «classifier selection:»: этой строкой пользуются
        # grep'ы и тесты, ищущие итоговую строку волны; вторая строка с тем же
        # префиксом сбивала бы и их, и чтение лога глазами.
        if wave_unjudged and engine_not_consulted:
            logger.info(
                "classifier: движка не звали (%s/%s, кандидатов=%d) — вердиктов нет,"
                " но это не молчание: волна идёт по обычным фильтрам",
                region_code,
                theme,
                len(posts),
            )
        elif wave_unjudged:
            logger.info(
                "classifier: политика деградации — у кандидатов волны нет ни одного"
                " вердикта (%s/%s, кандидатов=%d), режим=%s",
                region_code,
                theme,
                len(posts),
                mode,
            )

        if need_alert:
            try:
                from config.runtime import TELEGRAM_ALERT_CHAT_ID, TELEGRAM_TOKENS

                # Та же эвристика, что _pick_telegram_bot_token в celery_app;
                # импортировать её оттуда нельзя — модуль не должен тянуть
                # celery-приложение с его import-side-effects.
                tokens = dict(TELEGRAM_TOKENS)
                bot_token = next(
                    (tokens[k] for k in ("VALSTANBOT", "ALERT", "AFONYA") if tokens.get(k)),
                    next(iter(tokens.values()), None),
                )
                status = maybe_alert(
                    mode=mode,
                    region_code=region_code,
                    theme=theme,
                    telegram_token=bot_token,
                    chat_id=TELEGRAM_ALERT_CHAT_ID,
                    redis_client=redis_client,
                )
                logger.warning(
                    "classifier selection: фильтр молчит (%s/%s), режим=%s, алёрт=%s",
                    region_code,
                    theme,
                    mode,
                    status,
                )
            except Exception:  # noqa: BLE001 — алёрт не важнее волны
                logger.error("classifier selection: алёрт не отправлен", exc_info=True)

        if mode == MODE_SKIP_WAVE:
            return [], mode, len(posts)
        if mode == MODE_FALLBACK:
            return list(posts), mode, 0

        # Решение владельца 2026-11-02 (п.3 разбора 21.08): «нет вердикта» НЕ
        # значит «не публиковать». Гейт вычитающий: он блокирует ровно то, что
        # ОСУДИЛ, а посты без вердикта идут по обычным фильтрам. Раньше отбор
        # брал ТОЛЬКО publish, и «нет вердикта» молча значило «не публиковать» —
        # лента голодала там, где движок просто не успел (269 постов на 72
        # района, P210).
        wave_actions = None
        if selection_fail_open():
            wave_actions = await fetch_wave_actions(
                session, {post_lip(p) for p in posts}, region_code
            )

        if wave_actions is None:
            # Не знаем, кого осудил движок: непроверенное не выпускаем. Это
            # чтение, а не отказ движка, и права на fail-open у него нет.
            selected = [p for p in posts if post_lip(p) in publish_lips]
        else:
            blocked_lips = {
                lip for lip, action in wave_actions.items() if action in ("delete", "hold")
            }
            selected = [p for p in posts if post_lip(p) not in blocked_lips]
        removed = len(posts) - len(selected)

        # ZernoR: один общий балл до квоты тем и сборщика сводки. Гейт
        # ZERNE_RATING_ENABLED; при отказе остаётся прежняя формула.
        try:
            from modules.classifier.zerne.rating_runtime import attach_rating_scores

            await attach_rating_scores(session, selected, region_code=region_code)
        except Exception as exc:  # noqa: BLE001 — рейтинг не точка отказа
            logger.warning("ZernoR rating failed — остаёмся на формуле: %s", exc)

        # Счётчики причин отсева — по отбору по вердиктам, до квоты.
        # ``безвердикта``: сколько убранных постов движок не судил вовсе. При
        # живом чтении вердиктов таких нет — гейт убирает только осуждённое.
        # Ненулевое число означает, что вердикты прочитать не удалось и волна
        # урезана по прежнему правилу. ``безтекста``: сколько убранных постов
        # движок судить не мог — текста нет (`has_text`).
        removed_lips = {post_lip(p) for p in posts} - {post_lip(p) for p in selected}
        judged_lips = set(publish_lips) | set(wave_actions or {})
        no_verdict = sum(
            1 for p in posts if post_lip(p) in removed_lips and post_lip(p) not in judged_lips
        )
        no_text = sum(1 for p in posts if post_lip(p) in removed_lips and not has_text(p))

        # Квота тем (заказ владельца 2026-08-30). Врезана здесь, а не выше или
        # ниже по волне, по трём причинам: сигнатура apply_wave_selection не
        # меняется, поэтому обе точки вызова — районная волна и каскад — получают
        # квоту без правок; только здесь на руках одновременно посты и их темы
        # (ниже, в BulletinBuilder, темы уже нет и сессии БД тоже); и это уже
        # слой редакционных решений, а не алгоритмических фильтров.
        selected, quota_dropped, quota_state, quota_rescued = await _apply_quota(
            session,
            selected,
            region_code=region_code,
            theme_of=lambda p: publish_map.get(post_lip(p)),
        )
        removed += sum(quota_dropped.values())
        logger.info(
            "classifier selection: регион=%s тема=%s кандидатов=%d отобрано=%d"
            " убрано=%d безтекста=%d безвердикта=%d квота=%s",
            region_code,
            theme,
            len(posts),
            len(selected),
            removed,
            no_text,
            no_verdict,
            # Пишем в ту же строку, что и режим отбора, и именно СОСТОЯНИЕ квоты:
            # по одному словарю убранного не отличить «выключена» от «ничего не
            # срезала» и от «срезала, но правило непустой волны вернуло пост».
            quota_log_label(quota_state, quota_dropped, quota_rescued),
        )
        return selected, mode, removed
    except Exception as e:  # noqa: BLE001 — усилитель, не точка отказа
        logger.error("classifier selection failed — fail-open: %s", e, exc_info=True)
        return list(posts), "error", 0
