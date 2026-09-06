CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS entities (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 100),
    entity_type TEXT NOT NULL,
    search_terms TEXT[] NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS statements (
    id SERIAL PRIMARY KEY,
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    source_url TEXT,
    raw_text TEXT NOT NULL CHECK (length(btrim(raw_text)) > 0),
    embedding VECTOR(384) NOT NULL,
    published_at TIMESTAMPTZ,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS drift_scores (
    id SERIAL PRIMARY KEY,
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    window_start TIMESTAMPTZ,
    window_end TIMESTAMPTZ,
    drift_score DOUBLE PRECISION CHECK (drift_score BETWEEN 0 AND 2),
    baseline_centroid VECTOR(384)
);

CREATE INDEX IF NOT EXISTS statements_entity_time_idx
    ON statements (entity_id, published_at, ingested_at);

CREATE UNIQUE INDEX IF NOT EXISTS statements_entity_source_url_uidx
    ON statements (entity_id, source_url)
    WHERE source_url IS NOT NULL AND source_url <> '';

CREATE INDEX IF NOT EXISTS drift_scores_entity_window_idx
    ON drift_scores (entity_id, window_start, window_end);

