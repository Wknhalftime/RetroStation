-- 0061_mapping_rules.sql
-- Artist model phase 4.3 PR 1 (SPEC S6, D1; AUD-R109, AUD-R117).
--
-- mapping_rules retires (design C70): the rule tier is gone from both matching stages, and
-- nothing reads or writes the table. It held 0 rows when this was written (2026-12-22).
-- Its index goes with it. rollback_0061_mapping_rules.sql (in backend/db/) recreates both
-- empty, as 0016 left them.
--
-- The artist_linker setting retires too (D1: the artist stage always runs the linker), so a
-- stored artist_linker row goes. Nothing reads it; PUT /settings/{key} can still store one,
-- which is harmless.
SET LOCAL lock_timeout = '5s';

DROP TABLE IF EXISTS mapping_rules;

DELETE FROM user_settings WHERE key = 'artist_linker';
