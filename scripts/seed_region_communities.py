#!/usr/bin/env python3
"""Idempotent seed/upsert of communities into a region pool from a JSON file.

Часть discovery-скила: после ручной нейро-классификации (discover_scan.py +
анализ постов оператором) утверждённые сообщества записываются в пул региона.

JSON-формат (список):
    [{"vk_id": 60609780, "category": "novost",
      "name": "...", "screen_name": "zlo43"}, ...]

``vk_id`` подаётся ПОЛОЖИТЕЛЬНЫМ (как из groups.search) — в БД пишется со
знаком минус (owner_id-форма, как уже хранятся communities). Дедуп по
(region_id, abs(vk_id), category): повторный запуск ничего не дублирует.

Запуск на проде (с окружением, секреты не печатаются)::

    sudo bash -c 'set -a; . /etc/setka/setka.env; set +a; \
      cd /home/valstan/SETKA && \
      ./venv/bin/python /tmp/seed_region_communities.py \
        --region-code kirov_obl --file /tmp/_seed.json'

Сначала прогнать с ``--dry-run``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

#: Корень репозитория — без него скрипт из ``scripts/`` не видит проектные
#: модули (``database``, ``config``): при запуске ``python scripts/…`` в
#: ``sys.path`` попадает только каталог ``scripts``.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from infra.windows.local_env import load_local_env  # noqa: E402

#: Env-файл боевой машины (``config\local-stand.env``). На боевом VPS и в CI
#: переменной ``SETKA_ENV_FILES`` нет — загрузка там no-op, секреты приходят
#: из окружения. Без этой строки скрипт падает с «DATABASE_URL is not set».
load_local_env()  # noqa: E402


def _probe_vk_token(token: str) -> Tuple[bool, str]:
    """Жив ли токен — по ответу VK, а не по «ответ пришёл».

    Возвращает (жив, причина). Различать «токен отозван» и «сеть отвалилась»
    обязательно: в первом случае токен надо заменить, во втором — повторить
    позже, и молчать оба раза нельзя.
    """
    import urllib.parse
    import urllib.request

    url = "https://api.vk.com/method/users.get?access_token=%s&v=5.199" % urllib.parse.quote(token)
    try:
        with urllib.request.urlopen(url, timeout=25) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - сеть/SSL: токен тут ни при чём
        return False, "сеть: %s: %s" % (type(exc).__name__, exc)
    error = payload.get("error") if isinstance(payload, dict) else None
    if error:
        return False, "VK error %s: %s" % (error.get("error_code"), error.get("error_msg"))
    return True, "жив"


def _working_vk_token() -> Tuple[Optional[str], str]:
    """Первый VK-токен, который VK принимает, и отчёт по остальным.

    **Почему не «первый непустой».** На боевой машине ``VK_TOKEN_VALSTAN``
    отозван (VK error 5), а ``VKClient`` глотает ошибку и возвращает пустой
    список. Отозванный токен в итоге выглядит как «ни одной группы не
    подтверждено» — и пул молча уходил в «не сообщества» **целиком**: dry-run
    показывал «skipped (не сообщество): 45», будто кандидаты мертвы. На самом
    деле токен был мёртв, а группы — живые.

    Проверка идёт явным запросом к VK: отозванный токен отбрасывается, рабочий
    используется. Если рабочих нет — сидер **останавливается** (см. `_run`),
    а не сеет непроверенный пул.
    """
    try:
        from config.runtime import VK_TOKENS
    except Exception:  # noqa: BLE001 - нет конфигурации VK
        return None, "VK_TOKENS недоступен"
    tried = []
    for name, token in (VK_TOKENS or {}).items():
        if not token:
            continue
        alive, reason = _probe_vk_token(token)
        if alive:
            return token, "токен %s жив" % name
        tried.append("%s (%s)" % (name, reason))
    return None, ("рабочий токен не найден: " + "; ".join(tried)) if tried else "токенов нет"


def _confirmed_community_ids(vk_abs_ids: List[int], token: str) -> Optional[set]:
    """Через ``groups.getById`` вернуть подмножество id, подтверждённых VK как
    СООБЩЕСТВА.

    Личные профили пользователей и удалённые/забаненные id VK в ответе
    ``groups.getById`` не возвращает — этим и отличаем сообщество от профиля.
    Закрывает seed-ветку протечки личных профилей в community-пул (brain
    2026-06-30, парный к фиксу ``_harvest_repost_owner_ids`` в discovery).

    Токен передаётся снаружи и должен быть **проверен** (см.
    ``_working_vk_token``): отозванный токен выглядит как «подтверждено
    пустое» и выбивает весь пул.

    Возвращает ``None``, если вызов упал — тогда валидация пропускается, и сидер
    работает как раньше (важно для окружений без VK: тесты).
    """
    ids = sorted({int(v) for v in vk_abs_ids if v})
    if not ids:
        return set()
    try:
        from modules.vk_monitor.vk_client import VKClient
    except Exception:  # noqa: BLE001 - нет клиента VK → валидация недоступна
        return None
    try:
        client = VKClient(token=token)
        confirmed = {int(g.get("id") or 0) for g in (client.get_groups_by_ids(ids) or [])}
    except Exception as e:  # noqa: BLE001 - VK-ошибка не должна ронять сидер
        print(f"  ! VK-валидация не удалась ({e}); продолжаю без неё", file=sys.stderr)
        return None
    confirmed.discard(0)
    return confirmed


def _split_by_community_confirmation(
    parsed: List[Dict[str, Any]], confirmed: Optional[set]
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Разделить распарсенные items на (годные, не-сообщества). Чистая функция.

    ``confirmed`` — множество подтверждённых VK id сообществ, либо ``None`` если
    валидация недоступна (нет токена / VK-ошибка). ``None`` → никого не
    отсеиваем (обратная совместимость). ``set`` → оставляем только items, чей
    ``vk_abs`` подтверждён VK; остальные (личные профили / удалённые) идут во
    вторую группу.
    """
    if confirmed is None:
        return list(parsed), []
    keep: List[Dict[str, Any]] = []
    dropped: List[Dict[str, Any]] = []
    for p in parsed:
        (keep if p["vk_abs"] in confirmed else dropped).append(p)
    return keep, dropped


def partition_by_locality(
    parsed: List[Dict[str, Any]],
    verdicts: Dict[int, Any],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Разделить кандидатов на (заводимые, чужие, не-знаем) по вердиктам разбора.

    Чистая функция — её и проверяют тесты. «Чужие» (вердикт «не его») в пул
    района не попадают: правило «свой район или не его» (P229). «Не знаю»
    (город сообщества неизвестен) — **не** чужие: такие кандидаты заводятся, но
    попадают в отчёт на разбор глазами. Поэтому «заводимые» = свои + не-знаем.
    """
    keep: List[Dict[str, Any]] = []
    foreign: List[Dict[str, Any]] = []
    unknown: List[Dict[str, Any]] = []
    for item in parsed:
        verdict = verdicts.get(int(item.get("vk_abs") or 0))
        if verdict is None:
            keep.append(item)
        elif getattr(verdict, "is_foreign", False):
            foreign.append(item)
        elif getattr(verdict, "is_unknown", False):
            unknown.append(item)
            keep.append(item)
        else:
            keep.append(item)
    return keep, foreign, unknown


async def _classify_candidates(
    session: Any,
    region_code: str,
    parsed: List[Dict[str, Any]],
) -> Dict[int, Any]:
    """Вердикт «свой район / не его / не знаю» по кандидатам засева.

    Обёртка над ``modules.region_locality.classify_candidates``: там — правило,
    здесь — только VK-клиент и token. Без токена вердиктов нет: тогда засев
    работает как раньше (без гейта), а в отчёт попадает строка о том, что
    проверка не выполнена.
    """
    from modules.region_locality import classify_candidates

    try:
        from modules.vk_monitor.vk_client import VKClient
        from modules.vk_token_router import pick_healthy_read_token

        candidate = await pick_healthy_read_token(session)
    except Exception as exc:  # noqa: BLE001 — без VK гейт не выполняем
        print(
            "  ! гейт «свой район или не его» пропущен (нет VK-токена): %s" % exc,
            file=sys.stderr,
        )
        return {}
    if not candidate:
        print(
            "  ! гейт «свой район или не его» пропущен (нет VK-токена)",
            file=sys.stderr,
        )
        return {}

    return await classify_candidates(
        session,
        VKClient(token=candidate.token).api_call,
        region_code,
        [{"vk_id": p["vk_abs"], "name": p["name"]} for p in parsed],
    )


async def _run(
    region_code: str,
    path: str,
    dry_run: bool,
    validate: bool = True,
    allow_foreign: bool = False,
) -> int:
    from sqlalchemy import select

    from database.connection import AsyncSessionLocal
    from database.models import Community, Region

    with open(path, encoding="utf-8") as f:
        items = json.load(f)

    # 1. Parse + normalize (битые записи пропускаем с предупреждением).
    parsed: List[Dict[str, Any]] = []
    for it in items:
        try:
            vk_abs = abs(int(it["vk_id"]))
            category = str(it["category"]).strip()
            name = str(it["name"]).strip()
        except (KeyError, TypeError, ValueError):
            print(f"  ! bad item, skipped: {it}", file=sys.stderr)
            continue
        parsed.append(
            {
                "vk_abs": vk_abs,
                "category": category,
                "name": name,
                "screen_name": it.get("screen_name") or None,
            }
        )

    # 2. Best-effort VK-валидация: отсеять id, которые VK НЕ подтверждает как
    #    сообщество (личные профили / удалённые). Без токена — пропускаем.
    #
    #    Токен сначала проверяется: отозванный выглядит как «подтверждено
    #    пустое» и выбивает весь пул в «не сообщества». Рабочих токенов нет —
    #    останавливаемся, а не сеем непроверенное (--no-validate — явный
    #    выход из этого правила).
    confirmed: Optional[set] = None
    if validate:
        token, token_report = _working_vk_token()
        print("  · VK-токен: %s" % token_report, file=sys.stderr)
        if token is None:
            print(
                "  ! пул НЕ засеян: проверить его нечем. Выдайте рабочий VK-токен "
                "(на боевой машине рабочий — VITA, VALSTAN отозван) или запустите "
                "с --no-validate, если пул проверен вручную.",
                file=sys.stderr,
            )
            return 2
        confirmed = _confirmed_community_ids([p["vk_abs"] for p in parsed], token=token)
    parsed, not_community = _split_by_community_confirmation(parsed, confirmed)
    if validate and confirmed is None:
        print(
            "  ! VK-валидация пропущена (нет токена) — не проверено, что все "
            "vk_id принадлежат сообществам, а не пользователям",
            file=sys.stderr,
        )
    for p in not_community:
        print(
            f"  ! пропущен не-сообщество (личный профиль / удалён?): "
            f"vk_id={p['vk_abs']} {p['name']!r}",
            file=sys.stderr,
        )

    async with AsyncSessionLocal() as session:
        res = await session.execute(select(Region).where(Region.code == region_code))
        region = res.scalars().first()
        if not region:
            print(f"FATAL: region {region_code!r} not found", file=sys.stderr)
            return 2
        rid = region.id

        # 3. Гейт «свой район или не его» (P229). Кандидат из чужого района в
        #    пул района молча не попадает: город сообщества сверяется с районом
        #    региона. «Не знаю» (город неизвестен) — не «чужая»: такой кандидат
        #    заводится, но попадает в отчёт на разбор глазами.
        verdicts: Dict[int, Any] = {}
        if not allow_foreign:
            verdicts = await _classify_candidates(session, region_code, parsed)
            keep, foreign, unknown = partition_by_locality(parsed, verdicts)
            for p in foreign:
                verdict = verdicts[p["vk_abs"]]
                print(
                    "  ! ПРОПУЩЕН — группа не из нашего района: %s (vk_id=%d, город %s)"
                    % (verdict.district or "?", p["vk_abs"], verdict.place.title or "?"),
                    file=sys.stderr,
                )
            for p in unknown:
                print(
                    "  ~ требует разбора глазами (город группы неизвестен): vk_id=%d %r"
                    % (p["vk_abs"], p["name"]),
                    file=sys.stderr,
                )
            parsed = keep

        existing = await session.execute(
            select(Community.vk_id, Community.category).where(Community.region_id == rid)
        )
        seen = {(abs(int(vid)), cat) for vid, cat in existing.all()}

        inserted = Counter()
        skipped = 0
        for p in parsed:
            vk_abs, category = p["vk_abs"], p["category"]
            if (vk_abs, category) in seen:
                skipped += 1
                continue
            seen.add((vk_abs, category))
            inserted[category] += 1
            if not dry_run:
                session.add(
                    Community(
                        region_id=rid,
                        vk_id=-vk_abs,
                        name=p["name"],
                        screen_name=p["screen_name"],
                        category=category,
                        is_active=True,
                    )
                )

        if not dry_run:
            await session.commit()

        total = sum(inserted.values())
        mode = "DRY-RUN (nothing written)" if dry_run else "WRITTEN"
        print(f"[{mode}] region={region_code} (id={rid})")
        for cat, n in sorted(inserted.items()):
            print(f"  +{n:2d}  {cat}")
        print(
            f"  total inserted: {total}; skipped (already present): {skipped}; "
            f"skipped (не сообщество): {len(not_community)}"
        )
        return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Seed communities into a region pool")
    ap.add_argument("--region-code", required=True)
    ap.add_argument("--file", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--no-validate",
        action="store_true",
        help="не проверять через VK, что каждый vk_id — сообщество (а не личный "
        "профиль). По умолчанию валидация включена (best-effort, нужен VK-токен).",
    )
    ap.add_argument(
        "--allow-foreign",
        action="store_true",
        help="завести даже группы из чужого района (гейт «свой район или не его» "
        "выключен). По умолчанию такие кандидаты в пул не попадают.",
    )
    args = ap.parse_args()
    return asyncio.run(
        _run(
            args.region_code,
            args.file,
            args.dry_run,
            validate=not args.no_validate,
            allow_foreign=args.allow_foreign,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
