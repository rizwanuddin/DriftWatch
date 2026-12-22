-- Phase 1: keep articles the filter threw away, so its accuracy can be measured.
-- relevance_score is NULL when an article failed before the meaning check.
CREATE TABLE IF NOT EXISTS rejected_articles (
    id SERIAL PRIMARY KEY,
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    title TEXT,
    snippet TEXT,
    source_name TEXT,
    source_url TEXT,
    published_at TIMESTAMPTZ,
    relevance_score DOUBLE PRECISION,
    reject_reason TEXT NOT NULL CHECK (
        reject_reason IN ('no_subject_mention', 'not_official_source', 'low_relevance')
    ),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS rejected_articles_entity_source_url_uidx
    ON rejected_articles (entity_id, source_url)
    WHERE source_url IS NOT NULL AND source_url <> '';
