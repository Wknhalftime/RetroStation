-- Rollback of 0061_mapping_rules (artist model phase 4.3 PR 1, AUD-R109). Run by hand, with
-- the app stopped, in one transaction (the file has no BEGIN/COMMIT of its own):
--   psql -1 -f backend/db/rollback_0061_mapping_rules.sql <database>
-- mapping_rules and its index come back empty, exactly as 0003 made them and 0016 renamed
-- them (the primary key keeps 0003's name), and 0061 is forgotten. The rules it dropped held
-- no rows.
-- A stored artist_linker setting can't come back: 0061 deleted its value. The code before
-- 4.3 reads a missing row as "dry_run" (D5), so after a rollback (code and database) the old
-- artist stage runs again, writing names and starting its cascades, while the linker only
-- records its decisions. To run the linker again, store artist_linker = 'linker' by hand.
-- The code before 4.3 can't read a song's NAME_REJECTED reason (phase 4.3 R-1): its row
-- mapper raises on a reason it doesn't know, and ingestion re-reads every song it plays
-- again. So the reason is cleared below, and a held song stays needs_review. A held song whose
-- missing file was deleted ("Keep the hold") has no match left: it gets LIBRARY_FILE_REMOVED
-- first, what the code before 4.3 writes on that delete, so its queue still lists the song.

UPDATE track_identities ti
SET reason_code = 'LIBRARY_FILE_REMOVED', reason_detail = NULL
WHERE ti.reason_code = 'NAME_REJECTED'
  AND ti.match_status = 'needs_review'
  AND NOT EXISTS (SELECT 1 FROM matches m WHERE m.identity_id = ti.id);

UPDATE track_identities SET reason_code = NULL WHERE reason_code = 'NAME_REJECTED';

CREATE TABLE IF NOT EXISTS mapping_rules (
    id             UUID        NOT NULL DEFAULT gen_random_uuid(),
    source_pattern TEXT        NOT NULL,
    target_type    TEXT        NOT NULL,
    target_id      TEXT        NOT NULL,
    priority       INTEGER     NOT NULL DEFAULT 0,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT global_mapping_rules_pkey PRIMARY KEY (id)
);

CREATE INDEX IF NOT EXISTS idx_mapping_rules_priority ON mapping_rules (priority DESC);

DELETE FROM schema_migrations WHERE version = '0061_mapping_rules';
