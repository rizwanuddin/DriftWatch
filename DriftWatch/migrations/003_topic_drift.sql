-- Topic-aware drift tracking.
-- Safe to run more than once. Existing entities remain readable, but create
-- a new subject after applying this migration so it has a topic anchor.

ALTER TABLE entities
    ADD COLUMN IF NOT EXISTS topic TEXT,
    ADD COLUMN IF NOT EXISTS anchor_text TEXT,
    ADD COLUMN IF NOT EXISTS aliases TEXT[] NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS source_scope TEXT NOT NULL DEFAULT 'coverage',
    ADD COLUMN IF NOT EXISTS official_domains TEXT[] NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS topic_embedding VECTOR(384);

ALTER TABLE statements
    ADD COLUMN IF NOT EXISTS title TEXT,
    ADD COLUMN IF NOT EXISTS snippet TEXT,
    ADD COLUMN IF NOT EXISTS source_name TEXT,
    ADD COLUMN IF NOT EXISTS relevance_score DOUBLE PRECISION;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'entities_source_scope_check'
    ) THEN
        ALTER TABLE entities
            ADD CONSTRAINT entities_source_scope_check
            CHECK (source_scope IN ('coverage', 'official'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'statements_relevance_score_check'
    ) THEN
        ALTER TABLE statements
            ADD CONSTRAINT statements_relevance_score_check
            CHECK (relevance_score IS NULL OR relevance_score BETWEEN -1 AND 1);
    END IF;
END
$$;

CREATE INDEX IF NOT EXISTS statements_entity_relevance_idx
    ON statements (entity_id, relevance_score DESC);

