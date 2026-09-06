-- Run this only if 001_init.sql was already applied to an existing database.
-- It preserves valid rows, removes exact source-URL duplicates, and adds the
-- constraints/indexes expected by the hardened application.

DELETE FROM statements
WHERE entity_id IS NULL OR embedding IS NULL OR raw_text IS NULL OR btrim(raw_text) = '';
DELETE FROM drift_scores WHERE entity_id IS NULL;

UPDATE entities SET search_terms = '{}' WHERE search_terms IS NULL;
UPDATE entities SET created_at = now() WHERE created_at IS NULL;
UPDATE statements SET ingested_at = now() WHERE ingested_at IS NULL;

DELETE FROM statements newer
USING statements older
WHERE newer.entity_id = older.entity_id
  AND newer.source_url = older.source_url
  AND newer.source_url IS NOT NULL
  AND newer.source_url <> ''
  AND newer.id > older.id;

ALTER TABLE entities
    ALTER COLUMN search_terms SET DEFAULT '{}',
    ALTER COLUMN search_terms SET NOT NULL,
    ALTER COLUMN created_at SET NOT NULL;

ALTER TABLE statements
    ALTER COLUMN entity_id SET NOT NULL,
    ALTER COLUMN raw_text SET NOT NULL,
    ALTER COLUMN embedding SET NOT NULL,
    ALTER COLUMN ingested_at SET NOT NULL;

ALTER TABLE drift_scores
    ALTER COLUMN entity_id SET NOT NULL;

ALTER TABLE statements DROP CONSTRAINT IF EXISTS statements_entity_id_fkey;
ALTER TABLE statements
    ADD CONSTRAINT statements_entity_id_fkey
    FOREIGN KEY (entity_id) REFERENCES entities(id) ON DELETE CASCADE;

ALTER TABLE drift_scores DROP CONSTRAINT IF EXISTS drift_scores_entity_id_fkey;
ALTER TABLE drift_scores
    ADD CONSTRAINT drift_scores_entity_id_fkey
    FOREIGN KEY (entity_id) REFERENCES entities(id) ON DELETE CASCADE;

CREATE INDEX IF NOT EXISTS statements_entity_time_idx
    ON statements (entity_id, published_at, ingested_at);

CREATE UNIQUE INDEX IF NOT EXISTS statements_entity_source_url_uidx
    ON statements (entity_id, source_url)
    WHERE source_url IS NOT NULL AND source_url <> '';

CREATE INDEX IF NOT EXISTS drift_scores_entity_window_idx
    ON drift_scores (entity_id, window_start, window_end);
