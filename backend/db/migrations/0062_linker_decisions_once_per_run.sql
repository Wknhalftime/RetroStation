-- 0062_linker_decisions_once_per_run.sql
-- Artist model phase 4.3, the costs PR (COST-2, option B; Lance 2026-12-24: "Follow-up PR";
-- AUD-R120).
--
-- A linker decision is recorded once per matching run. A re-check hands every playlist that
-- plays a pending name to the artist stage, and each stage decides every pending name it
-- reads, so a name played in k playlists was recorded k times in one run. This keeps the
-- earliest of a name's copies of one decision (its kind and its target) under one run_id, by
-- decided_at and then id, and the unique index below keeps it so:
-- PgLinkerDecisionRepository.record inserts with ON CONFLICT DO NOTHING, so the first copy
-- stays, as here. A decision with no run_id (ingestion's own stage) is not touched, and is
-- still recorded every time.
--
-- Waits: two transactions inserting the same decision wait on each other at this index, and
-- get_pending_for_playlist reads its names in no set order, so two artist stages running at
-- once could deadlock. They don't: each Huey consumer runs exactly one worker (AUD-R017), so
-- one stage runs at a time. Raising the worker count has to deal with this too.
--
-- rollback_0062_linker_decisions_once_per_run.sql (in backend/db/) drops the index and
-- forgets 0062. The copies deleted here stay deleted.
SET LOCAL lock_timeout = '5s';

DELETE FROM linker_decisions
WHERE id IN (
    SELECT id FROM (
        SELECT id, row_number() OVER (
                   PARTITION BY broadcast_artist_id, run_id, decision, COALESCE(target_key, '')
                   ORDER BY decided_at, id) AS copy
          FROM linker_decisions
         WHERE run_id IS NOT NULL
    ) ranked
    WHERE copy > 1
);

CREATE UNIQUE INDEX idx_linker_decisions_once_per_run
    ON linker_decisions (broadcast_artist_id, run_id, decision, (COALESCE(target_key, '')))
    WHERE run_id IS NOT NULL;
