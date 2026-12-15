"""Each MusicBrainz cache row says which service answered it (AUD-R108, ask 7), on PostgreSQL.

Lance, 2026-12-14, asked whether to tag cache rows with their source: "Add a source column".

Migration 0060 adds ``mb_cache.source``: text, never null, ``'musicbrainz.org'`` by default. So
every row written before it, and every writer that names no source, is the website's (R107's
local copy caches nothing, its D4). A row the local search service answered says ``'local'``,
the local endpoint's name. The column is metadata only: no rows are rewritten and no index is
added, so 0057's logged-cache checks and the cache's index list are as they were.

The repository writes each row's source and reads it back; a later answer for the same key
replaces the source with its own. The rollback, ``backend/db/rollback_0060_mb_cache_source.sql``,
drops the column and forgets 0060.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from backend.db.repositories.musicbrainz_cache import PgMusicBrainzCacheRepository
from backend.domain.system import MusicBrainzCache

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
VERSION = "0060_mb_cache_source"
MIGRATION = ROOT / "backend" / "db" / "migrations" / f"{VERSION}.sql"
ROLLBACK = ROOT / "backend" / "db" / f"rollback_{VERSION}.sql"


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row) as connection:
        yield connection
        connection.rollback()


def entry(key: str, **source: str) -> MusicBrainzCache:
    now = datetime.now(UTC)
    return MusicBrainzCache(
        id=uuid4(),
        cache_key=key,
        entity_type=key.split(":", 1)[0],
        entity_mbid="",
        response_data={"count": 0, "recordings": []},
        cached_at=now,
        expires_at=now + timedelta(days=7),
        **source,
    )


def source_of(conn: Conn, key: str) -> str:
    row = conn.execute("SELECT source FROM mb_cache WHERE cache_key = %s", (key,)).fetchone()
    assert row is not None, key
    return str(row["source"])


# --- The column ---------------------------------------------------------------------------------


def test_the_migration_is_recorded(conn: Conn) -> None:
    row = conn.execute(
        "SELECT count(*) AS n FROM schema_migrations WHERE version = %s", (VERSION,)
    ).fetchone()

    assert row is not None and row["n"] == 1


def test_the_column_is_text_never_null_and_the_website_by_default(conn: Conn) -> None:
    row = conn.execute(
        """SELECT data_type, is_nullable, column_default FROM information_schema.columns
           WHERE table_name = 'mb_cache' AND column_name = 'source'"""
    ).fetchone()

    assert row is not None, "mb_cache has a source column"
    assert (row["data_type"], row["is_nullable"]) == ("text", "NO")
    assert row["column_default"] == "'musicbrainz.org'::text"


def test_a_row_written_without_a_source_is_the_websites(conn: Conn) -> None:
    """Rows from before the column, and writers that name no source, are the website's."""
    now = datetime.now(UTC)
    conn.execute(
        """INSERT INTO mb_cache (id, cache_key, entity_type, entity_mbid, response_data,
                                 cached_at, expires_at)
           VALUES (%s, 'recording:old', 'recording', 'old', %s, %s, %s)""",
        (uuid4(), Jsonb({}), now, now + timedelta(days=1)),
    )

    assert source_of(conn, "recording:old") == "musicbrainz.org"


def test_the_migration_adds_one_column_under_a_lock_timeout_and_no_index() -> None:
    text = MIGRATION.read_text(encoding="utf-8").lower()

    assert "set local lock_timeout" in text
    assert "add column source" in text
    assert "create index" not in text
    assert "begin;" not in text and "commit;" not in text


def test_the_rollback_drops_the_column_and_forgets_0060(migrated_db: str) -> None:
    with psycopg.connect(migrated_db, row_factory=dict_row) as conn:
        try:
            conn.execute(ROLLBACK.read_text(encoding="utf-8"))
            column = conn.execute(
                """SELECT count(*) AS n FROM information_schema.columns
                   WHERE table_name = 'mb_cache' AND column_name = 'source'"""
            ).fetchone()
            forgotten = conn.execute(
                "SELECT count(*) AS n FROM schema_migrations WHERE version = %s", (VERSION,)
            ).fetchone()
        finally:
            conn.rollback()

    assert column is not None and column["n"] == 0
    assert forgotten is not None and forgotten["n"] == 0


# --- The repository -----------------------------------------------------------------------------


def test_the_repository_writes_and_reads_each_rows_source(conn: Conn) -> None:
    repo = PgMusicBrainzCacheRepository(conn)
    first = "recording-name-title:alpha:one"
    second = "recording-name-title:bravo:two"
    website = "artist-aliases:x"

    repo.set(entry(first, source="local"))
    repo.set_many([entry(second, source="local"), entry(website)])

    assert source_of(conn, first) == "local"
    assert source_of(conn, website) == "musicbrainz.org"
    got = repo.get_many([first, second, website])
    assert {key: row.source for key, row in got.items()} == {
        first: "local",
        second: "local",
        website: "musicbrainz.org",
    }
    single = repo.get(first)
    assert single is not None and single.source == "local"


@pytest.mark.parametrize(
    ("before", "after"), [("musicbrainz.org", "local"), ("local", "musicbrainz.org")]
)
def test_a_later_answer_for_the_same_key_replaces_the_source(
    conn: Conn, before: str, after: str
) -> None:
    repo = PgMusicBrainzCacheRepository(conn)
    key = "recording-name-title:charlie:three"

    repo.set(entry(key, source=before))
    repo.set(entry(key, source=after))

    assert source_of(conn, key) == after
