-- Rollback of 0061_mapping_rules (artist model phase 4.3 PR 1, AUD-R109): mapping_rules and
-- its index come back empty, exactly as 0003 made them and 0016 renamed them (the primary
-- key keeps 0003's name), and 0061 is forgotten. The rules it dropped held no rows. A stored
-- artist_linker setting can't come back: its value is gone, and the code before 4.3 reads a
-- missing row as "dry_run" (D5: the old stage writes and the linker records its decisions).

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
