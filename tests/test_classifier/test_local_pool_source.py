"""Источник аккаунтов — локальный пул (решение владельца от 14.12.2026).

**Что здесь стережётся.** Раньше источником был Карман (аренда) либо свои
профили CLI. Теперь источник один — **локальный пул** на этой машине
(``pool.json`` + карточки ``*.json``), и стеречь надо ровно то, что ломается
тихо:

* аккаунт берётся из пула, помечается **занятым** и **использованным сегодня**;
* отказ вендора («аккаунт пустой») ⇒ карточка освобождается, аккаунт отмечается
  использованным сегодня, берётся **следующий** — задача не теряется;
* сетевой отказ ⇒ **ротации нет** и **платной страховки нет**: следующий
  аккаунт упрётся в ту же сеть, а деньги за чужой канал платить незачем;
* недоступность Кармана — это **внешний недоступ** (``karman_unavailable`` в
  журнале и в файле статуса), а не наша авария: работа продолжается на пуле;
* потолок платных вызовов считает **все** платные потоки, включая
  ``post_rewrite`` и ``ad_judge``.

Сеть и файлы пула в тестах не трогаются: готовый модуль пула подменяется
подставой, вызовы движка — тоже.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from modules import minimax_engine as mx
from modules.classifier import headless


class FakePool:
    """Подмена готового модуля пула (файлы пула и сеть не трогаем)."""

    #: Кто занимает аккаунт в карточке — у нас (как в боевом адаптере).
    BUSY_BY = "sarafan"

    def __init__(self, ids=("acc-1", "acc-2")):
        self.cards = [
            {
                "path": Path("%s.json" % ident),
                "data": {
                    "account_id": ident,
                    "email": "%s@id45d.myjino.ru" % ident,
                    "access_token": "tok-" + ident,
                    "refresh_token": "ref-" + ident,
                    "status": "active",
                    "credits_remaining": "0,0",
                },
            }
            for ident in ids
        ]
        self.busy = set()
        self.busy_by = {}
        self.used = []
        self.released = []
        self.reauthed = []
        self.is_available = True
        #: Жив ли токен карточек (проба credit/details).
        self.token_is_alive = True

    # --- модуль пула ---
    def available(self):
        return self.is_available

    def last_error(self):
        return "" if self.is_available else "каталога пула нет"

    def pool_dir(self):
        return Path("pool")

    def read_cards(self):
        return list(self.cards)

    def read_card(self, file_name):
        for card in self.cards:
            if Path(str(card.get("path") or "")).name == str(file_name or ""):
                return card
        return None

    def read_index(self):
        return {}

    def card_id(self, card):
        return str((card.get("data") or {}).get("account_id"))

    def pick(self, skip_ids=None):
        skip = {str(s) for s in (skip_ids or set())}
        for card in self.cards:
            ident = self.card_id(card)
            if ident in skip or ident in self.busy:
                continue
            return card, "локальный пул: %s" % ident
        return None, "локальный пул исчерпан"

    def mark_busy(self, card, minutes=60):
        ident = self.card_id(card)
        self.busy.add(ident)
        self.busy_by[ident] = "sarafan"
        (card.get("data") or {})["busy"] = True
        (card.get("data") or {})["busy_by"] = "sarafan"
        return True

    def release_busy(self, card, reason="", remaining=None, status=""):
        ident = self.card_id(card)
        self.busy.discard(ident)
        self.busy_by.pop(ident, None)
        (card.get("data") or {})["busy"] = False
        (card.get("data") or {})["busy_by"] = ""
        self.released.append((ident, reason))
        return True

    def mark_used(self, card, reason=""):
        self.used.append((self.card_id(card), reason))
        (card.get("data") or {})["used_on"] = ["2026-12-14"]
        return True

    def used_today(self, card):
        """Использован ли аккаунт сегодня (как в готовом модуле)."""
        ident = self.card_id(card)
        return ident in {i for i, _ in self.used}

    def used_count_today(self):
        return len(self.used)

    def token_alive(self, access):
        if self.token_is_alive:
            return True, "credit/details: 200"
        return False, "credit/details: HTTP 401 invalid access token"

    def reauth(self, card):
        self.reauthed.append(self.card_id(card))
        return True, "переавторизация: ok"

    def summary_text(self):
        return "всего %d, живых %d, пригодных к выдаче %d, занято %d" % (
            len(self.cards),
            len(self.cards),
            len(self.cards) - len(self.busy),
            len(self.busy),
        )


@pytest.fixture
def pool(monkeypatch, tmp_path):
    """Подставной пул + окружение стенда (файлы в tmp, сети нет)."""
    fake = FakePool()
    monkeypatch.setattr(mx, "minimax_local_pool", fake)
    monkeypatch.setenv("MINIMAX_ACCOUNTS_DIR", str(tmp_path / "accounts"))
    # Пул включается **явно** переменной окружения (см. `_pool_enabled`).
    monkeypatch.setenv("MINIMAX_LOCAL_POOL", str(tmp_path / "pool"))
    monkeypatch.setenv("MINIMAX_WORK_AREA", "work")
    monkeypatch.setenv("MINIMAX_SOURCE_STATUS_LOG", str(tmp_path / "status.json"))
    monkeypatch.setattr(mx, "write_access_token", lambda *args, **kwargs: True)
    # Проверка аккаунта — без сети: аккаунт годен (потребительская проверка по
    # панельному остатку вместо забора суточной клетки).
    monkeypatch.setattr(
        mx,
        "_ensure_points",
        lambda account: {"state": "ready", "why": "очки есть", "remaining": 100.0},
    )
    # Проба внешнего источника — без сети: по умолчанию считаем, что Карман
    # недоступен (живой факт 14.12: VPS не отвечает).
    monkeypatch.setattr(
        mx,
        "_karman_probe",
        lambda: {"state": "karman_unavailable", "detail": "TimeoutError: timed out"},
    )
    return fake


def _script(monkeypatch, results):
    """Подменить вызов движка: ``results`` — список ответов по порядку."""
    calls = []

    def _run(account, **kwargs):
        calls.append(account)
        if len(calls) > len(results):
            return True, "{}", {"usage": {}}
        item = results[len(calls) - 1]
        if isinstance(item, tuple):
            ok, reason, detail = item
            return False, "", {"reason": reason, "detail": detail, "usage": {}}
        return True, "{}", {"usage": {}, "model": "minimax/MiniMax-M3.1-Flash"}

    monkeypatch.setattr(mx, "run_classification", _run)
    monkeypatch.setattr(mx, "record_usage", lambda *args, **kwargs: None)
    return calls


# ── источник ─────────────────────────────────────────────────────────────────


def test_pool_is_the_source_when_available(pool, monkeypatch):
    """Пул есть — аккаунт берём из пула, а не из Кармана."""
    _script(monkeypatch, [True])

    result = mx.chat(system="S", user="U")

    assert result["ok"] is True
    assert result["source"] == "local_pool"
    assert result["pool_account"] == "acc-1"


def test_account_is_marked_busy_and_used_today(pool, monkeypatch):
    """Выданный аккаунт занят и отмечен использованным сегодня."""
    _script(monkeypatch, [True])

    mx.chat(system="S", user="U")

    assert "acc-1" in pool.busy
    assert ("acc-1", "выдан Сарафаном") in pool.used


def test_credits_zero_does_not_block_the_account(pool, monkeypatch):
    """Очки не считаем: нулевой остаток в карточке — не отказ.

    Правило владельца 14.12: счётчик может показывать ноль у рабочего
    аккаунта, пригодность определяется фактом работы.
    """
    assert pool.cards[0]["data"]["credits_remaining"] == "0,0"
    _script(monkeypatch, [True])

    result = mx.chat(system="S", user="U")

    assert result["ok"] is True


def test_pool_absent_falls_back_to_karman_or_profiles(pool, monkeypatch):
    """Пула нет — движок не притворяется, что аккаунты есть."""
    pool.is_available = False
    monkeypatch.setattr(mx, "discover_accounts", lambda *a, **k: [])
    monkeypatch.setattr(mx.karman_minimax, "enabled", lambda: False)

    result = mx.chat(system="S", user="U")

    assert result["ok"] is False
    assert result["reason"] == "no_accounts"


def test_pool_path_reports_its_own_unavailability(pool, monkeypatch):
    """Сам путь пула говорит, что пул недоступен (а не «нет аккаунтов»)."""
    pool.is_available = False

    result = mx._chat_local_pool([], system="S", user="U")

    assert result["ok"] is False
    assert result["reason"] == mx.REASON_LOCAL_POOL_UNAVAILABLE
    assert result["source"] == "local_pool"


# ── ротация ──────────────────────────────────────────────────────────────────


def test_quota_refusal_releases_card_and_takes_next(pool, monkeypatch):
    """«Аккаунт пустой» ⇒ освободили карточку, отметили использованной, взяли следующий."""
    _script(monkeypatch, [(False, "quota_exhausted", "insufficient balance (1008)"), True])

    result = mx.chat(system="S", user="U")

    assert result["ok"] is True
    assert result["pool_account"] == "acc-2"
    assert ("acc-1", "quota_exhausted") in pool.released
    assert ("acc-1", "quota_exhausted") in pool.used
    assert "acc-1" not in pool.busy


def test_used_account_is_not_taken_again_today(pool, monkeypatch):
    """Сегодняшний аккаунт повторно сегодня не берём."""
    _script(monkeypatch, [(False, "quota_exhausted", "insufficient balance (1008)"), True])

    mx.chat(system="S", user="U")
    second = mx.chat(system="S", user="U")

    # Второй вызов берёт следующий по порядку, а не тот, что уже отмечен.
    assert second["ok"] is True
    assert second["pool_account"] != "acc-1"


@pytest.mark.parametrize(
    "reason",
    [
        "cli_slot_busy",
        "insufficient_memory",
        "conversation_history",
        "exec_failed",
        "engine_failed",
    ],
)
def test_failure_not_about_the_account_never_burns_it(pool, monkeypatch, reason):
    """Отказ не про аккаунт ⇒ карточка **не** жжётся (находка ревью 14.12).

    Перечень «про аккаунт» — белый список (``quota_exhausted``,
    ``auth_expired``); любая другая причина (слоты, память, CLI, пустой ответ)
    означает наш сбой: следующий аккаунт дал бы тот же отказ.
    """
    _script(monkeypatch, [(False, reason, "что-то пошло не так")])

    result = mx.chat(system="S", user="U")

    assert result["ok"] is False
    assert result["reason"] == reason
    assert pool.released == []
    # Отметка «использован сегодня» есть только от факта выдачи.
    assert pool.used == [("acc-1", "выдан Сарафаном")]


def test_pool_is_not_the_source_without_explicit_env(monkeypatch, tmp_path):
    """Пул включается **явно** — иначе прогон тестов жёг бы боевой пул.

    Находка ревью 14.12: каталог пула на машине есть всегда, и код брал из
    него настоящие карточки во время прогона pytest — 127 аккаунтов пула было
    помечено «использовано сегодня» без единого реального вызова.
    """
    fake = FakePool()
    monkeypatch.setattr(mx, "minimax_local_pool", fake)
    monkeypatch.setenv("MINIMAX_ACCOUNTS_DIR", str(tmp_path / "accounts"))
    monkeypatch.delenv("MINIMAX_LOCAL_POOL", raising=False)
    monkeypatch.setattr(mx, "discover_accounts", lambda *a, **k: [])
    monkeypatch.setattr(mx.karman_minimax, "enabled", lambda: False)
    _script(monkeypatch, [True])

    result = mx.chat(system="S", user="U")

    assert result["ok"] is False
    assert result["reason"] == "no_accounts"
    assert fake.used == []
    assert fake.busy == set()


def test_auth_expired_triggers_reauth(pool, monkeypatch):
    """Пара токенов мертва ⇒ переавторизация по паролю, а не смена аккаунта."""
    pool.token_is_alive = False
    _script(monkeypatch, [(False, "auth_expired", "invalid_grant"), True])

    result = mx.chat(system="S", user="U")

    assert result["ok"] is True
    assert pool.reauthed == ["acc-1"]


def test_live_token_with_broken_session_is_self_healed(pool, monkeypatch):
    """Токен жив, а CLI его отверг ⇒ чиним сбросом состояния, вход не перевыпускаем.

    Панель вендора сейчас отдаёт HTTP 500 всем, поэтому «панель не отвечает» ≠
    «токен мёртв»: честный признак живости — ``credit/details``.
    """
    _script(monkeypatch, [(False, "auth_expired", "Sign in to MiniMax"), True])
    resets = []
    monkeypatch.setattr(mx, "_reset_cli_state", lambda data_dir: resets.append(data_dir))

    result = mx.chat(system="S", user="U")

    assert result["ok"] is True
    assert len(resets) == 1
    assert pool.reauthed == []


def test_network_error_does_not_rotate(pool, monkeypatch):
    """Сетевой отказ: аккаунт не трогаем, следующего не берём.

    С 15.12.2026 сетевой отказ ещё и **повторяется на том же аккаунте**
    (2-3 попытки, пауза 3-5 с, свежий резолв edge между попытками): отказ
    лечится повтором, а не ротацией. Ротации как не было, так и нет.
    """
    attempts = mx._network_retry_attempts()
    calls = _script(monkeypatch, [(False, "network_error", "Connection error.")] * attempts)
    monkeypatch.setattr(mx, "_vendor_channel_alive", lambda: (False, "канал недоступен"))
    monkeypatch.setattr(mx.time, "sleep", lambda seconds: None)

    result = mx.chat(system="S", user="U")

    assert result["ok"] is False
    assert result["reason"] == "network_error"
    assert pool.released == []
    assert len(result["tried_accounts"]) == 1
    # Повтор сделан — и на том же аккаунте.
    assert len(calls) == attempts
    assert len({account.name for account in calls}) == 1


def test_account_taken_by_desktop_is_not_used(pool, monkeypatch, tmp_path):
    """Пул общий: если аккаунт взял десктоп — работаем на другом.

    Метка ``busy_by`` в карточке говорит, кто держит аккаунт: ``sarafan`` — мы,
    ``minigen-lite`` — десктоп. На чужом аккаунте не работаем.
    """
    # Карточка, установленная в рабочей области, и есть первый аккаунт пула.
    work = tmp_path / "accounts" / "work"
    work.mkdir(parents=True)
    (work / "profile.json").write_text(
        json.dumps(
            {
                "account_source": "local_pool",
                "pool_account_id": "acc-1",
                "email": "acc-1@id45d.myjino.ru",
            }
        ),
        encoding="utf-8",
    )
    # Десктоп занял тот же аккаунт (метка не наша).
    pool.cards[0]["data"]["busy"] = True
    pool.cards[0]["data"]["busy_by"] = "minigen-lite"
    pool.busy.add("acc-1")
    pool.busy_by["acc-1"] = "minigen-lite"
    _script(monkeypatch, [True])

    result = mx.chat(system="S", user="U")

    assert result["ok"] is True
    assert result["pool_account"] == "acc-2"


@pytest.mark.parametrize("reason", ["runtime", "cli_missing", "oom_killed"])
def test_failure_not_about_the_account_does_not_burn_it(pool, monkeypatch, reason):
    """Наш сбой или бокс: ротация не поможет — аккаунт не сгорает зря."""
    _script(monkeypatch, [(False, reason, "ENOSPC")])

    result = mx.chat(system="S", user="U")

    assert result["ok"] is False
    assert result["reason"] == reason
    # Карточка не освобождена и не помечена «использован из-за отказа»:
    # единственная отметка — факт выдачи.
    assert pool.released == []
    assert pool.used == [("acc-1", "выдан Сарафаном")]


# ── внешний недоступ ─────────────────────────────────────────────────────────


def test_karman_unavailable_is_recorded_and_work_continues(pool, monkeypatch, tmp_path):
    """Карман лежит — это внешний недоступ: пишем его и работаем на пуле."""
    _script(monkeypatch, [True])

    result = mx.chat(system="S", user="U")

    assert result["ok"] is True
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status["karman"]["state"] == "karman_unavailable"
    # Источник в статусе — **по конфигурации**: Карман с резервом. Что Карман
    # сейчас недоступен — видно отдельной строкой ``karman``; работа при этом
    # продолжилась на резервном локальном пуле.
    assert status["source"] == "karman_then_local"


def test_karman_status_is_cached(pool, monkeypatch):
    """Проба внешнего источника — раз в TTL, а не на каждый вызов."""
    probes = []

    def _probe():
        probes.append(1)
        return {"state": "karman_unavailable", "detail": "таймаут"}

    monkeypatch.setattr(mx, "_karman_probe", _probe)
    _script(monkeypatch, [True, True])

    mx.chat(system="S", user="U")
    mx.chat(system="S", user="U")

    assert len(probes) == 1


# ── платная страховка ────────────────────────────────────────────────────────


def test_network_error_does_not_pay_for_deepseek(monkeypatch):
    """Сетевая ошибка: платный Дипсик **не** зовём (тот же канал не пройдёт)."""
    monkeypatch.setenv("CLASSIFIER_ENGINE", "minimax")
    monkeypatch.setenv("CLASSIFIER_PAID_FALLBACK", "1")
    calls = []

    import modules.minimax_engine as engine

    monkeypatch.setattr(
        engine,
        "chat",
        lambda **kwargs: {"ok": False, "reason": "network_error", "detail": "Connection error."},
    )
    monkeypatch.setattr(
        headless,
        "_deepseek_chat",
        lambda **kwargs: calls.append(kwargs) or {"ok": True, "content": "{}"},
    )

    result = headless.chat(system="S", user="U")

    assert result["ok"] is False
    assert result["reason"] == "network_error"
    assert calls == []


def test_timeout_is_treated_as_network_error(monkeypatch):
    """Таймаут — тоже сеть: повторим позже, а не оплачиваем другой вызов."""
    monkeypatch.setenv("CLASSIFIER_ENGINE", "minimax")
    monkeypatch.setenv("CLASSIFIER_PAID_FALLBACK", "1")
    calls = []

    import modules.minimax_engine as engine

    monkeypatch.setattr(
        engine,
        "chat",
        lambda **kwargs: {"ok": False, "reason": "timeout", "detail": "240s"},
    )
    monkeypatch.setattr(
        headless,
        "_deepseek_chat",
        lambda **kwargs: calls.append(kwargs) or {"ok": True, "content": "{}"},
    )

    result = headless.chat(system="S", user="U")

    assert result["ok"] is False
    assert calls == []


def test_paid_budget_counts_rewrite_and_ad_judge(monkeypatch):
    """Потолок платных вызовов считает и переписывание, и судью объявлений."""
    from modules import neural_usage

    monkeypatch.setenv("CLASSIFIER_PAID_DAILY_CALLS", "10")
    seen = {}

    def _count(**kwargs):
        seen.update(kwargs)
        return 4

    monkeypatch.setattr(neural_usage, "count_paid_calls", _count)

    allowed, limit, spent = headless._paid_budget()

    assert limit == 10
    assert spent == 4
    assert allowed is True
    assert set(seen.get("labels") or ()) == {"headless", "post_rewrite", "ad_judge"}


# ── P308? Регресс 23.12.2026: профиль рабочей области под конкурентной записью ──


def test_consecutive_successes_reuse_the_same_pool_account(pool, monkeypatch):
    """Успешный вызов не должен сам по себе сменять текущий аккаунт пула."""
    _script(monkeypatch, [True, True])

    first = mx.chat(system="S", user="U")
    second = mx.chat(system="S", user="U")

    assert first["ok"] is True and second["ok"] is True
    assert first["pool_account"] == "acc-1"
    assert second["pool_account"] == "acc-1", (
        "после успешного вызова движок потерял текущий аккаунт и взял следующий — "
        "это сжигает аккаунты с оставшимися очками"
    )
    assert [item[0] for item in pool.used] == ["acc-1"]


def test_shared_meta_write_keeps_pool_binding_after_partial_read(tmp_path, monkeypatch):
    """Короткий частичный JSON не должен стирать привязку к аккаунту."""
    monkeypatch.setenv("MINIMAX_ACCOUNTS_DIR", str(tmp_path / "accounts"))
    monkeypatch.setenv("MINIMAX_WORK_AREA", "work")
    work = tmp_path / "accounts" / "work"
    work.mkdir(parents=True)
    profile = work / "profile.json"
    profile.write_text(
        json.dumps(
            {
                "account_source": "local_pool",
                "pool_account_id": "acc-1",
                "pool_file": "acc-1.json",
            }
        ),
        encoding="utf-8",
    )
    real_read = Path.read_text
    state = {"partial": True}

    def flaky_read(self, *args, **kwargs):
        if self == profile and state["partial"]:
            state["partial"] = False
            return "{"
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky_read)

    mx._write_shared_meta({mx.META_DRY_FAILURES: 1})

    meta = json.loads(profile.read_text(encoding="utf-8"))
    assert meta["account_source"] == "local_pool"
    assert meta["pool_account_id"] == "acc-1"
    assert meta["dry_failures"] == 1


def test_concurrent_shared_meta_writes_do_not_lose_pool_binding(tmp_path, monkeypatch):
    """Параллельные воркеры не видят полузаписанный profile.json и не теряют аккаунт."""
    import threading

    monkeypatch.setenv("MINIMAX_ACCOUNTS_DIR", str(tmp_path / "accounts"))
    monkeypatch.setenv("MINIMAX_WORK_AREA", "work")
    work = tmp_path / "accounts" / "work"
    work.mkdir(parents=True)
    profile = work / "profile.json"
    profile.write_text(
        json.dumps(
            {
                "account_source": "local_pool",
                "pool_account_id": "acc-1",
                "pool_file": "acc-1.json",
            }
        ),
        encoding="utf-8",
    )
    bad = []
    stop = threading.Event()

    def writer():
        for i in range(200):
            mx._write_shared_meta({mx.META_DRY_FAILURES: i})
        stop.set()

    def reader():
        while not stop.is_set():
            data = mx._read_profile_meta(work)
            if data.get("pool_account_id") != "acc-1":
                bad.append("lost")

    t_writer = threading.Thread(target=writer)
    t_reader = threading.Thread(target=reader)
    t_writer.start()
    t_reader.start()
    t_writer.join(timeout=30)
    stop.set()
    t_reader.join(timeout=30)

    assert not bad, f"profile.json под конкурентной записью терял привязку: {bad[:5]}"
