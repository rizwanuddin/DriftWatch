-- Phase 1: the regex stage labels were written for one Netflix example and
-- mislabeled every other topic. Dropping the column also drops its CHECK.
ALTER TABLE statements DROP COLUMN IF EXISTS narrative_stage;
