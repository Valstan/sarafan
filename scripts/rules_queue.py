"""Очередь кандидатов (правил) — одно место, где оператор видит оба слоя.

**Зачем этот инструмент (замер 08.12.2026).** Кандидаты («proposed») разъехались
по двум панелям: правила сайтового конвейера живут в таблице ``classification_rules``
и в панели ``/classifier``, правила разбора рекламной сети — в таблице
``ad_network_rules`` и на вкладке «Правила сети». Обе панели есть, но общей
картины нет: чтобы понять «сколько кандидатов ждёт решения и где», нужно
открыть две страницы. Плюс веб-панель требует браузера и живой сессии — из
консоли прод-сервера (а это единственное место, где порой и работают) принять
решение было нечем.

Инструмент даёт ровно это: очередь кандидатов обоих слоёв в терминале и
решение по каждому — тем же кодом, что и кнопки в панелях
(``decide_rule``), без обхода ADR-0005.

**Что НЕ делает (ADR-0005 — машина предлагает, человек решает).** Инструмент
не применяет выученное правило сам: ``approve`` ставит статус, который
человек выбрал, и правило начинает действовать в промпте. Никакого «принять
все кандидаты разом» здесь нет намеренно — массовое одобрение машинных
предложений и есть тот самый автоприменение, который запрещён.

**Гейт записи.** По умолчанию инструмент **read-only**: показывает очередь и
ничего не меняет. Запись — только с ``--apply``. Это тот же гейт, что у
``scripts/distill_apply_rules.py`` (инструмент пишет в боевую БД).

Примеры::

    # что ждёт решения (оба слоя)
    python scripts/rules_queue.py list

    # только кандидаты сайтового конвейера
    python scripts/rules_queue.py list --layer classifier

    # принять кандидата №12 (пишет в БД и в файл правил)
    python scripts/rules_queue.py approve --layer classifier --id 12 --apply

    # отклонить кандидата рекламной сети
    python scripts/rules_queue.py reject --layer ad-network --id 3 --apply

    # правило руками оператора (сразу действует)
    python scripts/rules_queue.py add --layer ad-network --text "Текст правила" --apply
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any, Dict, List

# Корень репозитория в sys.path: скрипт запускают как
# ``python scripts/rules_queue.py``, и без этого ``database`` и ``modules``
# не нашлись бы (та же поправка, что в scripts/apply_suggested_categories.py).
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Env-файл боевой машины (``config\local-stand.env``): без него
# ``DATABASE_URL`` не задан и инструмент не видит прод-БД. На боевом VPS
# переменной ``SETKA_ENV_FILES`` нет — загрузка там no-op, секреты приходят
# из окружения (как в scripts/activate_regions.py).
#
# На локальной боевой машине переменную никто не задаёт (её задают юниты в
# ``infra\windows\common.ps1``), поэтому для запуска из консоли подставляем
# дефолт: файл стенда, если он есть. Нет файла — подстановки не будет, и
# скрипт честно скажет, что нужен ``DATABASE_URL``.
import os  # noqa: E402

if not (os.environ.get("SETKA_ENV_FILES") or "").strip():
    _stand_env = Path(__file__).resolve().parents[1] / "config" / "local-stand.env"
    if _stand_env.exists():
        os.environ["SETKA_ENV_FILES"] = str(_stand_env)

from infra.windows.local_env import load_local_env  # noqa: E402

load_local_env()  # noqa: E402

# Регистрация мапперов: без неё SQLAlchemy не находит ``Region`` в
# relationships (та же причина, что в scripts/distill_apply_rules.py).
import database.models  # noqa: E402,F401

LAYER_CLASSIFIER = "classifier"
LAYER_AD = "ad-network"
LAYERS = (LAYER_CLASSIFIER, LAYER_AD)


def _load_layer_module(layer: str):
    """Модуль правил слоя. Импорт ленивый: у слоёв разные зависимости."""
    if layer == LAYER_CLASSIFIER:
        from modules.classifier import rules

        return rules
    if layer == LAYER_AD:
        from modules.ad_network import distill as ad_distill

        return ad_distill
    raise SystemExit(f"неизвестный слой: {layer} (доступно: {', '.join(LAYERS)})")


async def collect_queue(layer: str, *, limit: int = 50) -> List[Dict[str, Any]]:
    """Кандидаты слоя: ``proposed`` — ждут решения, ``approved`` — действуют."""
    from database.connection import AsyncSessionLocal

    if layer == LAYER_CLASSIFIER:
        from modules.classifier import rules

        async with AsyncSessionLocal() as session:
            rows = await rules.list_rules(session, limit=limit)
        return [
            {
                "id": int(r.get("id") or 0),
                "status": str(r.get("status") or ""),
                "text": str(r.get("rule_text") or ""),
                "source": str(r.get("source") or ""),
                "created_at": r.get("created_at"),
                "region_code": r.get("region_code"),
                "stale": bool(r.get("stale")),
            }
            for r in rows
        ]

    from modules.ad_network import distill as ad_distill

    async with AsyncSessionLocal() as session:
        rows = await ad_distill.list_rules(session, limit=limit)
    return [
        {
            "id": int(r.get("id") or 0),
            "status": str(r.get("status") or ""),
            "text": str(r.get("rule_text") or ""),
            "source": str(r.get("source") or ""),
            "created_at": r.get("created_at"),
            "region_code": None,
            "stale": False,
        }
        for r in rows
    ]


async def decide(layer: str, rule_id: int, status: str, *, apply: bool, text: str = "") -> int:
    """Решение по кандидату. Без ``apply`` — только показ, что будет записано."""
    from database.connection import AsyncSessionLocal

    if layer == LAYER_CLASSIFIER:
        from modules.classifier import rules

        async with AsyncSessionLocal() as session:
            if not apply:
                rule = await session.get(rules.ClassificationRule, rule_id)
                if rule is None:
                    print(f"[{layer}] правило {rule_id} не найдено")
                    return 1
                print(f"[{layer}] было: status={rule.status} :: {rule.rule_text}")
                print(f"[{layer}] станет: status={status} :: {rule.rule_text}")
                return 0
            result = await rules.decide_rule(
                session, rule_id, status=status, edited_text=text or None
            )
    else:
        from modules.ad_network import distill as ad_distill

        async with AsyncSessionLocal() as session:
            if not apply:
                rule = await session.get(ad_distill.AdNetworkRule, rule_id)
                if rule is None:
                    print(f"[{layer}] правило {rule_id} не найдено")
                    return 1
                print(f"[{layer}] было: status={rule.status} :: {rule.rule_text}")
                print(f"[{layer}] станет: status={status} :: {rule.rule_text}")
                return 0
            result = await ad_distill.decide_rule(
                session, rule_id, status=status, edited_text=text or None
            )

    if not result.get("ok"):
        print(f"[{layer}] отказ: {result}")
        return 1
    print(f"[{layer}] принято решение: id={result.get('id')} status={result.get('status')}")
    if result.get("file_updated") is not None:
        print(f"[{layer}] файл правил обновлён: {result.get('file_updated')}")
    return 0


async def add_operator_rule(layer: str, text: str, *, apply: bool) -> int:
    """Правило руками оператора — сразу действует (минует очередь)."""
    if not text.strip():
        print("пустой текст правила")
        return 2
    if not apply:
        print("[dry-run] будет добавлено правило:")
        print("  " + text.strip())
        print("[dry-run] повторите с --apply, чтобы записать")
        return 0

    from database.connection import AsyncSessionLocal

    if layer == LAYER_CLASSIFIER:
        from modules.classifier import rules

        async with AsyncSessionLocal() as session:
            result = await rules.add_operator_rule(session, text)
    else:
        from modules.ad_network import distill as ad_distill

        async with AsyncSessionLocal() as session:
            result = await ad_distill.add_operator_rule(session, text)

    if not result.get("ok"):
        print(f"[{layer}] отказ: {result}")
        return 1
    print(f"[{layer}] правило добавлено: id={result.get('id')} status={result.get('status')}")
    return 0


def print_queue(layer: str, rows: List[Dict[str, Any]]) -> None:
    proposed = [r for r in rows if r["status"] == "proposed"]
    approved = [r for r in rows if r["status"] == "approved"]
    others = [r for r in rows if r["status"] not in ("proposed", "approved")]

    print(
        f"=== слой {layer}: ждут решения {len(proposed)}, "
        f"действуют {len(approved)}, прочее {len(others)}"
    )
    for r in proposed:
        print(f"  [кандидат #{r['id']}] ({r['source'] or '?'}) {r['text'][:160]}")
    for r in approved:
        mark = " (устарело — кандидат на retire)" if r["stale"] else ""
        print(f"  [действует  #{r['id']}] {r['text'][:120]}{mark}")
    for r in others:
        print(f"  [{r['status']:<8} #{r['id']}] {r['text'][:120]}")


async def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Очередь кандидатов-правил SARAFAN: список и решения оператора"
    )
    parser.add_argument("action", choices=("list", "approve", "reject", "retire", "add"))
    parser.add_argument(
        "--layer",
        default=LAYER_CLASSIFIER,
        choices=LAYERS,
        help="слой правил (по умолчанию classifier)",
    )
    parser.add_argument("--id", type=int, default=0, help="id правила (для approve/reject/retire)")
    parser.add_argument(
        "--text", default="", help="текст правила (для add) или правка (для approve)"
    )
    parser.add_argument("--limit", type=int, default=50, help="сколько правил показывать")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="записать решение в БД (без флага — только показать, что изменится)",
    )
    args = parser.parse_args(argv)

    if args.action == "list":
        rows = await collect_queue(args.layer, limit=args.limit)
        print_queue(args.layer, rows)
        return 0

    if args.action == "add":
        return await add_operator_rule(args.layer, args.text, apply=args.apply)

    if not args.id:
        print("нужен --id правила")
        return 2

    status = {"approve": "approved", "reject": "rejected", "retire": "retired"}[args.action]
    return await decide(args.layer, args.id, status, apply=args.apply, text=args.text)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
