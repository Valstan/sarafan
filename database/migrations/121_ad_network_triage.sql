-- 121: разбор предложенных постов рекламной сети — вердикты, диалог, правила.
--
-- Why this exists: предложенные посты (предложка VK) копились годами, и владелец
-- не успевал их ни отсматривать, ни одобрять, ни выключать. Задача промта
-- КАРМАНА #282: разбирать накопившееся нейросетью по файлу правил, а не глазами
-- владельца.
--
-- Три таблицы — три разные сущности, которые нельзя было сложить в ad_requests:
--
--  * ad_network_verdicts — история вердиктов по заявке. Их много (агентский
--    вердикт + правки оператора), а у заявки одна колонка. Правки оператора —
--    это то, из чего дистиллятор учит правила (ADR-0005: машина предлагает,
--    человек решает).
--  * ad_network_dialog_messages — переписка с автором рекламной заявки. Диалог
--    виден по заявке, а не прячется в ленте сообщений VK.
--  * ad_network_rules — выученные правила сети: proposed (ждут согласования) и
--    approved (в деле со следующего прогона). Авто-применения нет.
--
-- Две колонки в ad_requests — состояние разбора самой заявки:
--   ad_network_state       — где заявка сейчас: pending|dialogue|pays|declines
--   ad_network_decided_at  — когда пришли к выводу (UTC)
-- NULL — заявку ещё не разбирали (обычное состояние для всех, кто не про разбор
-- предложек). Колонки nullable и без server_default: старые строки остаются
-- нетронутыми, а ORM ставит значения сам (как у max_notified_at, миграция 116).
--
-- Время — UTC (питоновский datetime.utcnow на стороне ORM), как в остальных
-- таблицах кабинета. Серверное NOW() в миграциях не пишем: timezone на проде
-- Host (гейт tests/test_migrations_utc_convention.py).
--
-- Rollback:
--   ALTER TABLE ad_requests DROP COLUMN IF EXISTS ad_network_decided_at;
--   ALTER TABLE ad_requests DROP COLUMN IF EXISTS ad_network_state;
--   DROP TABLE IF EXISTS ad_network_rules;
--   DROP TABLE IF EXISTS ad_network_dialog_messages;
--   DROP TABLE IF EXISTS ad_network_verdicts;

BEGIN;

ALTER TABLE ad_requests
    ADD COLUMN IF NOT EXISTS ad_network_state VARCHAR(16) NULL;

ALTER TABLE ad_requests
    ADD COLUMN IF NOT EXISTS ad_network_decided_at TIMESTAMP NULL;

CREATE INDEX IF NOT EXISTS ix_ad_requests_ad_network_state
    ON ad_requests (ad_network_state)
    WHERE ad_network_state IS NOT NULL;

CREATE TABLE IF NOT EXISTS ad_network_verdicts (
    id BIGSERIAL PRIMARY KEY,
    ad_request_id BIGINT NOT NULL REFERENCES ad_requests (id) ON DELETE CASCADE,
    outcome VARCHAR(20) NOT NULL,
    reason TEXT NULL,
    confidence SMALLINT NULL,
    source VARCHAR(16) NOT NULL DEFAULT 'agent',
    rules_version VARCHAR(64) NULL,
    created_at TIMESTAMP NULL
);

COMMENT ON TABLE ad_network_verdicts IS
    'Вердикты разбора предложек сети: ad_request|trash|regular|hold, source=agent|operator';

CREATE INDEX IF NOT EXISTS ix_ad_network_verdicts_request
    ON ad_network_verdicts (ad_request_id, id);

CREATE INDEX IF NOT EXISTS ix_ad_network_verdicts_outcome
    ON ad_network_verdicts (outcome, created_at);

CREATE TABLE IF NOT EXISTS ad_network_dialog_messages (
    id BIGSERIAL PRIMARY KEY,
    ad_request_id BIGINT NOT NULL REFERENCES ad_requests (id) ON DELETE CASCADE,
    direction VARCHAR(8) NOT NULL,
    body TEXT NOT NULL,
    vk_message_id BIGINT NULL,
    created_at TIMESTAMP NULL
);

COMMENT ON TABLE ad_network_dialog_messages IS
    'Переписка с автором рекламной заявки: direction=out|in';

CREATE INDEX IF NOT EXISTS ix_ad_network_dialog_request
    ON ad_network_dialog_messages (ad_request_id, id);

CREATE TABLE IF NOT EXISTS ad_network_rules (
    id BIGSERIAL PRIMARY KEY,
    rule_text TEXT NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'proposed',
    source VARCHAR(16) NOT NULL DEFAULT 'routine',
    rationale TEXT NULL,
    evidence JSONB NULL,
    norm_key TEXT NULL,
    created_at TIMESTAMP NULL,
    decided_at TIMESTAMP NULL
);

COMMENT ON TABLE ad_network_rules IS
    'Выученные правила сети: proposed (ждут согласования) | approved (в деле) | rejected';

CREATE UNIQUE INDEX IF NOT EXISTS uq_ad_network_rules_norm
    ON ad_network_rules (norm_key);

CREATE INDEX IF NOT EXISTS ix_ad_network_rules_status
    ON ad_network_rules (status, created_at);

COMMIT;

-- Проверка:
--    SELECT outcome, count(*) FROM ad_network_verdicts GROUP BY outcome;
--    SELECT status, count(*) FROM ad_network_rules GROUP BY status;
