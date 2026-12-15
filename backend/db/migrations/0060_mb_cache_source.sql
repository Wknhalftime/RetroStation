-- The service that answered each MusicBrainz cache row (AUD-R108, ask 7; Lance: "Add a source
-- column"). The value is the client endpoint's name: 'musicbrainz.org' or 'local' (the local
-- search service). Every row before this one is the website's (AUD-R107's local copy caches
-- nothing, its D4), so the default is true for them. A constant default is metadata only on
-- PostgreSQL 11 and later: no row is rewritten, so the lock is brief, and no ANALYZE is needed.
-- No index: parity filters on it once a run, and the cache's index list stays as 0057 left it.
-- Rollback: backend/db/rollback_0060_mb_cache_source.sql.
SET LOCAL lock_timeout = '5s';

ALTER TABLE mb_cache ADD COLUMN source TEXT NOT NULL DEFAULT 'musicbrainz.org';
