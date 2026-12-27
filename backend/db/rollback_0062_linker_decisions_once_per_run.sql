-- Rollback of 0062_linker_decisions_once_per_run (artist model phase 4.3, the costs PR,
-- COST-2; AUD-R120). Run by hand, with the app stopped, in one transaction (the file has no
-- BEGIN/COMMIT of its own):
--   psql -1 -f backend/db/rollback_0062_linker_decisions_once_per_run.sql <database>
-- The unique index goes and 0062 is forgotten, so a run records a decision once per playlist
-- again. The copies 0062 deleted can't come back: they were the same decision under the same
-- run as the copy it kept. The code from the costs PR on still works without the index: its
-- ON CONFLICT DO NOTHING then never fires.

DROP INDEX IF EXISTS idx_linker_decisions_once_per_run;

DELETE FROM schema_migrations WHERE version = '0062_linker_decisions_once_per_run';
