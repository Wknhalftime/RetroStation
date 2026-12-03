-- Evidence linking, phase 4.2 PR 2 (SPEC S5, S7; D3, D6; design C23, C30; AUD-R096).
-- The runner wraps this file in one transaction. It only creates tables: nothing is filled here.
-- Each table reaches broadcast_artists through a cascading foreign key, so a log name's rows go
-- with it (and the tests' TRUNCATE ... CASCADE empties them).
SET LOCAL lock_timeout = '5s';

-- S5: what each run of the linker decided for each name it read, one row per decision: its
-- kind, the performer it names (none for a wait) and its evidence v1. The dry run writes only
-- these; nothing reads them back to link.
CREATE TABLE linker_decisions (
    id                  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    broadcast_artist_id UUID        NOT NULL REFERENCES broadcast_artists(id) ON DELETE CASCADE,
    run_id              TEXT,
    decided_at          TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    decision            TEXT        NOT NULL
                        CHECK (decision IN ('link', 'suggest', 'review', 'wait')),
    target_key          TEXT,
    target_name         TEXT,
    evidence            JSONB       NOT NULL,
    CONSTRAINT linker_decisions_wait_names_nobody
        CHECK ((decision = 'wait') = (target_key IS NULL))
);

CREATE INDEX idx_linker_decisions_name ON linker_decisions (broadcast_artist_id, decided_at);

-- S7, C23: the sample's automatic links, drawn by a linker dry run on the staging copy. The
-- target has no foreign key: a dry run's target may have no artists row yet. shown_round is
-- the round of Link check that first put the row on the page (null until then).
CREATE TABLE link_check_sample (
    id                  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    broadcast_artist_id UUID        NOT NULL REFERENCES broadcast_artists(id) ON DELETE CASCADE,
    log_name            TEXT        NOT NULL,
    decision            TEXT        NOT NULL CHECK (decision = 'link'),
    target_key          TEXT        NOT NULL,
    target_mbid         TEXT,
    target_name         TEXT        NOT NULL,
    evidence            JSONB       NOT NULL,
    source              TEXT        NOT NULL CHECK (source IN ('random', 'sweep_made')),
    shown_round         SMALLINT    CHECK (shown_round BETWEEN 1 AND 3),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (broadcast_artist_id, target_key)
);

-- S7, D6: each row's labels, at most one by Claude (sure or unsure, and what it rests on) and
-- one by Lance.
CREATE TABLE link_check_labels (
    id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    sample_id   UUID        NOT NULL REFERENCES link_check_sample(id) ON DELETE CASCADE,
    label       TEXT        NOT NULL CHECK (label IN ('right', 'wrong')),
    labelled_by TEXT        NOT NULL CHECK (labelled_by IN ('claude', 'lance')),
    sure        BOOLEAN,
    basis       TEXT[],
    labelled_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (sample_id, labelled_by),
    CONSTRAINT link_check_labels_sure_is_claude_s
        CHECK ((labelled_by = 'claude') = (sure IS NOT NULL))
);
