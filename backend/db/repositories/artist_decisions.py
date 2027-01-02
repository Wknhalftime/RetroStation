"""PostgreSQL adapter for the shared artist names (artist model phase 5 PR 4; AUD-R134,
AUD-R135)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from uuid import UUID

import psycopg
from psycopg.rows import DictRow

from backend.db.repositories._pg_utils import translate_lost_connection
from backend.db.repositories.artist_merges import MERGE_ROOTS_CTE
from backend.domain.artist_decisions import DecisionArtist, LinkerDuplicate, SharedArtistName
from backend.domain.enums import SuggestionReason
from backend.domain.library import LibraryStorageError
from backend.repositories.artist_decisions import ArtistDecisionRepository

# names: one row per name; held under both reasons, it answers as a shared_name (the greater).
# spelled: the name's shortest spelling on a present file, so not one with guests added.
# held: who holds the name today, a row per file: the artist of a present file's MBID, whatever
# that artist is called, and the name-only artist a present file is credited to. Under
# different_acts every artist of the name, with a file or none.
_NAMES = f"""
WITH RECURSIVE {MERGE_ROOTS_CTE},
names AS (
    SELECT normalized_name,
           (array_agg(id ORDER BY reason DESC))[1] AS id,
           max(reason) AS reason,
           bool_or(state = 'dismissed') AS kept,
           bool_or(reason = 'different_acts') AS acts
      FROM library_suggestions
     WHERE library_file_id IS NULL
     GROUP BY normalized_name
),
spelled AS (
    SELECT DISTINCT ON (n.id) n.id, f.artist_name
      FROM names n
      JOIN library_files f ON f.normalized_artist_name = n.normalized_name
     WHERE f.artist_name IS NOT NULL AND f.file_status = 'present'
     GROUP BY n.id, f.artist_name
     ORDER BY n.id, length(f.artist_name), count(*) DESC, f.artist_name
),
held AS (
    SELECT n.id AS row_id, a.id AS artist_id, f.id AS file_id
      FROM names n
      JOIN library_files f ON f.normalized_artist_name = n.normalized_name
                          AND f.file_status = 'present'
      JOIN artists a ON a.mbid = f.artist_mbid
    UNION
    SELECT n.id, a.id, f.id
      FROM names n
      JOIN artists a ON a.normalized_name = n.normalized_name AND (a.mbid IS NULL OR n.acts)
      LEFT JOIN performance_credits c ON c.artist_id = a.id
      LEFT JOIN library_files f ON f.performance_id = c.performance_id
                               AND f.file_status = 'present'
     WHERE n.acts OR f.id IS NOT NULL
)
SELECT n.id AS row_id, COALESCE(s.artist_name, n.normalized_name) AS row_name, n.reason, n.kept,
       a.id, NULLIF(a.name, a.mbid) AS name, a.disambiguation, a.mbid,
       count(DISTINCT h.file_id) AS files, COALESCE(r.primary_id, a.id) AS root_id,
       NULLIF(root.name, root.mbid) AS root_name
  FROM names n
  LEFT JOIN spelled s ON s.id = n.id
  LEFT JOIN held h ON h.row_id = n.id
  LEFT JOIN artists a ON a.id = h.artist_id
  LEFT JOIN merge_roots r ON r.artist_id = a.id
  LEFT JOIN artists root ON root.id = r.primary_id
 GROUP BY n.id, 2, n.reason, n.kept, a.id, r.primary_id, root.id
 ORDER BY n.id, files DESC, a.name, a.id
"""

# d is the duplicate, a each artist of its name, itself included. Only one artist of a name has no
# MBID (0047), so a name has one duplicate at most.
_DUPLICATES = f"""
WITH RECURSIVE {MERGE_ROOTS_CTE}
SELECT d.id AS duplicate_id,
       a.id, NULLIF(a.name, a.mbid) AS name, a.disambiguation, a.mbid,
       (SELECT count(DISTINCT f.id)
          FROM performance_credits c
          JOIN library_files f ON f.performance_id = c.performance_id
         WHERE c.artist_id = a.id AND f.file_status = 'present') AS files,
       COALESCE(r.primary_id, a.id) AS root_id, NULLIF(root.name, root.mbid) AS root_name
  FROM artists d
  JOIN artists a ON a.normalized_name = d.normalized_name
  LEFT JOIN merge_roots r ON r.artist_id = a.id
  LEFT JOIN artists root ON root.id = r.primary_id
 WHERE d.mb_lookup_outcome = 'duplicate' AND d.mbid IS NULL
   AND NOT EXISTS (SELECT 1 FROM merge_roots m WHERE d.id IN (m.artist_id, m.primary_id))
 ORDER BY d.id, files DESC, a.name, a.id
"""

_PLAYS = """
SELECT l.artist_id, l.broadcast_artist_id AS name_id, sum(sip.play_count)::bigint AS plays
  FROM log_name_links l
  JOIN track_identities ti ON ti.broadcast_artist_id = l.broadcast_artist_id
  JOIN station_identity_plays sip ON sip.identity_id = ti.id
 WHERE l.state = 'active' AND l.artist_id = ANY(%s)
 GROUP BY l.artist_id, l.broadcast_artist_id
"""

_SET_KEPT = """
UPDATE library_suggestions SET state = %s, updated_at = now()
 WHERE library_file_id IS NULL AND normalized_name =
       (SELECT normalized_name FROM library_suggestions
         WHERE id = %s AND library_file_id IS NULL)
"""


def _artist(row: DictRow) -> DecisionArtist:
    return DecisionArtist(
        id=row["id"],
        name=row["name"],
        disambiguation=row["disambiguation"],
        mbid=row["mbid"],
        files=row["files"],
        root_id=row["root_id"],
        root_name=row["root_name"],
    )


@translate_lost_connection(LibraryStorageError)
class PgArtistDecisionRepository(ArtistDecisionRepository):
    def __init__(self, conn: psycopg.Connection[DictRow]) -> None:
        self._conn = conn

    def names(self) -> Sequence[SharedArtistName]:
        held: dict[UUID, list[DictRow]] = defaultdict(list)
        for row in self._conn.execute(_NAMES):
            held[row["row_id"]].append(row)
        return [
            SharedArtistName(
                id=row_id,
                name=rows[0]["row_name"],
                reason=SuggestionReason(rows[0]["reason"]),
                kept=rows[0]["kept"],
                # A name none of whose files is left is one row without an artist.
                artists=tuple(_artist(row) for row in rows if row["id"] is not None),
            )
            for row_id, rows in held.items()
        ]

    def duplicates(self) -> Sequence[LinkerDuplicate]:
        of_name: dict[str, list[DecisionArtist]] = defaultdict(list)
        for row in self._conn.execute(_DUPLICATES):
            of_name[row["duplicate_id"]].append(_artist(row))
        return [
            LinkerDuplicate(
                artist=next(a for a in artists if a.id == duplicate_id),
                same_name=tuple(a for a in artists if a.id != duplicate_id),
            )
            for duplicate_id, artists in of_name.items()
        ]

    def plays_by_name(self, artist_ids: Collection[str]) -> Mapping[str, Mapping[UUID, int]]:
        plays: dict[str, dict[UUID, int]] = defaultdict(dict)
        for row in self._conn.execute(_PLAYS, (list(artist_ids),)):
            plays[row["artist_id"]][row["name_id"]] = row["plays"]
        return dict(plays)

    def set_kept(self, row_id: UUID, kept: bool) -> bool:
        state = "dismissed" if kept else "open"
        return self._conn.execute(_SET_KEPT, (state, row_id)).rowcount > 0
