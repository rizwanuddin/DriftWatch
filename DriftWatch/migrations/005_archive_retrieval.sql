-- Expand lifecycle labels for policy reversals such as Netflix ads.
-- Safe to run after migration 004 on an existing database.

ALTER TABLE statements
    ADD COLUMN IF NOT EXISTS narrative_stage TEXT NOT NULL DEFAULT 'neutral';

ALTER TABLE statements
    DROP CONSTRAINT IF EXISTS statements_narrative_stage_check;

ALTER TABLE statements
    ADD CONSTRAINT statements_narrative_stage_check
    CHECK (
        narrative_stage IN (
            'promised', 'delayed', 'delivered',
            'opposed', 'adopted', 'neutral'
        )
    );
