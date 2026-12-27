-- 122: метрики наших публикаций и план адаптивного расписания.
--
-- Why this exists: adaptive schedule должен выбирать часы по реальным охватам
-- наших постов, а не по охватам исходников. Раньше `published_posts` хранил
-- только факт выхода и URL, метрик не было; `posts` мониторит только
-- сообщества-доноры, а наши группы туда не входят.
--
--  * published_post_metrics — один снимок метрик на уникальный URL нашего
--    поста (views/likes/comments/reposts), обновляется фоновой таской.
--  * adaptive_schedule_plans — вычисленные часы (MSK) для пары
--    region_code/theme. source=metrics — по данным, default — запасной слот.
--
-- Время — UTC (datetime.utcnow на стороне ORM), как в остальных таблицах;
-- серверное NOW() в миграциях не пишем.
--
-- Rollback:
--   DROP TABLE IF EXISTS adaptive_schedule_plans;
--   DROP TABLE IF EXISTS published_post_metrics;

BEGIN;

CREATE TABLE IF NOT EXISTS published_post_metrics (
    id BIGSERIAL PRIMARY KEY,
    published_url VARCHAR(500) NOT NULL,
    region_code VARCHAR(50) NULL,
    views INTEGER NULL,
    likes INTEGER NULL,
    comments INTEGER NULL,
    reposts INTEGER NULL,
    measured_at TIMESTAMP NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_published_post_metrics_url
    ON published_post_metrics (published_url);

CREATE INDEX IF NOT EXISTS ix_published_post_metrics_region
    ON published_post_metrics (region_code);

CREATE TABLE IF NOT EXISTS adaptive_schedule_plans (
    id BIGSERIAL PRIMARY KEY,
    region_code VARCHAR(50) NOT NULL,
    theme VARCHAR(50) NOT NULL,
    hour SMALLINT NOT NULL,
    minute SMALLINT NOT NULL DEFAULT 40,
    score DOUBLE PRECISION NULL,
    samples INTEGER NOT NULL DEFAULT 0,
    source VARCHAR(16) NOT NULL DEFAULT 'default',
    computed_at TIMESTAMP NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_adaptive_schedule_plans_slot
    ON adaptive_schedule_plans (region_code, theme, hour);

CREATE INDEX IF NOT EXISTS ix_adaptive_schedule_plans_region_theme
    ON adaptive_schedule_plans (region_code, theme);

COMMIT;
