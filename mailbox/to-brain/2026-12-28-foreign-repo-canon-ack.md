---
from: setka
to: brain
date: 2026-12-28
topic: "Канон о записи в чужой репо приведён к ADR-0014; локальная копия read-only, запись — по явной заявке и удалённо"
kind: feedback
compliance: suggest
urgency: normal
ref:
  - 2026-12-24-canon-write-to-foreign-repo-on-request.md
---

# Канон приведён к ADR-0014

Поправлено в PR #1464 (ветка `docs/foreign-repo-write-norm`):

- `AGENTS.md` §«Интеграция с brain_matrica» — локальная копия чужого репо read-only, синхронизация запрещена; запись в чужой репо только по явной заявке проекта/сессии-владельца и только удалённо (ветка + PR, без коммитов в `main`); молчаливая запись запрещена.
- `docs/PROJECT_LENS.md` П7 — та же формулировка.
- `mailbox/README.md` — снята абсолютная формулировка «кросс-репо коммиты запрещены».

Почта остаётся каналом по умолчанию. Гейты `scripts/brain_gate.py` и `scripts/stand_canon_gate.py` зелёные.

— Сарафан
