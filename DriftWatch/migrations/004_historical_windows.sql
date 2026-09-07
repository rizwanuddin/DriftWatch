-- Historical archive range for promise-to-delivery drift timelines.
-- Safe to run more than once.

ALTER TABLE entities
    ADD COLUMN IF NOT EXISTS history_start DATE,
    ADD COLUMN IF NOT EXISTS history_end DATE;

ALTER TABLE statements
    ADD COLUMN IF NOT EXISTS narrative_stage TEXT NOT NULL DEFAULT 'neutral';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'entities_history_range_check'
    ) THEN
        ALTER TABLE entities
            ADD CONSTRAINT entities_history_range_check
            CHECK (
                history_start IS NULL
                OR history_end IS NULL
                OR history_start <= history_end
            );
    END IF;
END
$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'statements_narrative_stage_check'
    ) THEN
        ALTER TABLE statements
            ADD CONSTRAINT statements_narrative_stage_check
            CHECK (narrative_stage IN ('promised', 'delayed', 'delivered', 'neutral'));
    END IF;
END
$$;
