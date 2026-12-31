"""PostgreSQL adapter for the names a change reaches through artists (phase 4.4 PR 1; AUD-R123)."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from backend.db.repositories._pg_utils import translate_lost_connection
from backend.db.repositories.artist_merges import MERGE_ROOTS_CTE
from backend.domain.catalog import CatalogStorageError
from backend.domain.enums import MatchStatus
from backend.domain.matching import NAME_MATCHED_STATUSES
from backend.repositories.artist_wave import ArtistWaveRepository

# A matched name's songs that a change of its links' groups may decide otherwise. Not
# manual_rejected: the re-check after a click leaves those alone (D15(a)).
_OPEN_SONG_STATUSES = (MatchStatus.PENDING, MatchStatus.NEEDS_REVIEW, MatchStatus.AUTO_REJECTED)

# The artists a change after ``%(when)s`` touches: the changed files' tags and credits, and the
# artists the linker identified. A credit with no artist id counts by its MBID; a blank MBID is
# no artist.
_CHANGED_ARTISTS_SQL = """
WITH changed AS MATERIALIZED (
    SELECT artist_mbid, album_artist_mbid, work_id
      FROM library_files
     WHERE indexed_at > %(when)s OR missing_since > %(when)s
),
tagged AS (
    SELECT artist_mbid AS mbid FROM changed
    UNION
    SELECT album_artist_mbid FROM changed
),
credited AS (
    SELECT DISTINCT pc.artist_id, pc.mbid
      FROM (SELECT DISTINCT work_id FROM changed WHERE work_id IS NOT NULL) w
      JOIN performances p ON p.work_id = w.work_id
      JOIN performance_credits pc ON pc.performance_id = p.id
)
SELECT a.id FROM tagged t JOIN artists a ON a.mbid = t.mbid WHERE TRIM(t.mbid) <> ''
UNION
SELECT artist_id FROM credited WHERE artist_id IS NOT NULL
UNION
SELECT a.id
  FROM credited c
  JOIN artists a ON a.mbid = c.mbid
 WHERE c.artist_id IS NULL AND TRIM(c.mbid) <> ''
UNION
SELECT id FROM artists WHERE mb_lookup_outcome = 'linked' AND mb_lookup_at > %(when)s
"""

# The log names ``ba`` with an active link into the merge group of an artist of ``%(artists)s``.
# The ids are bound as an array, never read by a CTE of the same statement: the planner can't
# estimate one, and picks a bad join (as PgSongCandidateRepository's).
_NAMES_LINKED_INTO_GROUPS = f"""
WITH RECURSIVE {MERGE_ROOTS_CTE},
roots AS (
    SELECT DISTINCT COALESCE(r.primary_id, w.id) AS root_id
      FROM unnest(%(artists)s::text[]) AS w(id)
      LEFT JOIN merge_roots r ON r.artist_id = w.id
),
members AS (
    SELECT root_id AS artist_id FROM roots
    UNION
    SELECT r.artist_id FROM merge_roots r JOIN roots ON r.primary_id = roots.root_id
)
SELECT DISTINCT ba.id, ba.normalized_name
  FROM members m
  JOIN log_name_links l ON l.artist_id = m.artist_id AND l.state = 'active'
  JOIN broadcast_artists ba ON ba.id = l.broadcast_artist_id
"""

_MATCHED_WITH_OPEN_SONGS_SQL = f"""{_NAMES_LINKED_INTO_GROUPS}
 WHERE ba.match_status = ANY(%(matched)s)
   AND EXISTS (SELECT 1 FROM track_identities ti
                WHERE ti.broadcast_artist_id = ba.id AND ti.match_status = ANY(%(open)s))
"""

# The names with a song in review that shows a changed file, or another file of its work.
_NAMES_SHOWING_CHANGES_SQL = """
WITH changed AS MATERIALIZED (
    SELECT id, work_id
      FROM library_files
     WHERE indexed_at > %(when)s OR missing_since > %(when)s
),
shown AS (
    SELECT id FROM changed
    UNION
    SELECT f.id FROM library_files f JOIN changed c ON f.work_id = c.work_id
)
SELECT DISTINCT ba.normalized_name
  FROM shown s
  JOIN matches m ON m.library_file_id = s.id
  JOIN track_identities ti ON ti.id = m.identity_id AND ti.match_status = 'needs_review'
  JOIN broadcast_artists ba ON ba.id = ti.broadcast_artist_id
"""


@translate_lost_connection(CatalogStorageError)
class PgArtistWaveRepository(ArtistWaveRepository):
    """Reads only; it commits nothing."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def names_reaching_changes_since(self, when: datetime) -> set[str]:
        since = {"when": when}
        artists = [row["id"] for row in self._conn.execute(_CHANGED_ARTISTS_SQL, since)]
        linked = self._conn.execute(_NAMES_LINKED_INTO_GROUPS, {"artists": artists})
        names = {row["normalized_name"] for row in linked}
        showing = self._conn.execute(_NAMES_SHOWING_CHANGES_SQL, since)
        return names | {row["normalized_name"] for row in showing}

    def matched_names_with_open_songs(self, artist_ids: Collection[str]) -> set[UUID]:
        if not artist_ids:
            return set()
        rows = self._conn.execute(
            _MATCHED_WITH_OPEN_SONGS_SQL,
            {
                "artists": list(artist_ids),
                "matched": [status.value for status in NAME_MATCHED_STATUSES],
                "open": [status.value for status in _OPEN_SONG_STATUSES],
            },
        )
        return {row["id"] for row in rows}
