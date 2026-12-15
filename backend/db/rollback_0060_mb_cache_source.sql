-- Rollback of 0060_mb_cache_source (AUD-R108, ask 7): the cache's source column goes, and 0060 is
-- forgotten. Every row stays; which service answered it is no longer recorded.

ALTER TABLE mb_cache DROP COLUMN IF EXISTS source;

DELETE FROM schema_migrations WHERE version = '0060_mb_cache_source';
