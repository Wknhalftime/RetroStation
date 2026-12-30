"""PostgreSQL adapter for the one song-candidate rule (artist model phase 4.3 PR 2a, SPEC S1, E2;
C16, C31, M33; AUD-R121).

Its ``__init__`` only stores the connection: every read is inside the two methods (the locked
stage rigs build the identity task's repos on a connection with no ``execute``).

Files are read through ``PgLibraryFileRepository`` on the same connection, so a candidate is the
same ``LibraryFile`` every other read builds: the same-name part is its
``get_by_normalized_artist_name`` (present files, by id, capped), and the files the link part
reaches are loaded with its ``get_by_ids``.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any
from uuid import UUID

import psycopg

from backend.db.repositories._pg_utils import translate_lost_connection
from backend.db.repositories.artist_merges import MERGE_ROOTS_CTE
from backend.db.repositories.library_files import PgLibraryFileRepository
from backend.domain.enums import LogNameLinkOrigin, LogNameLinkState
from backend.domain.library import LibraryFile
from backend.domain.matching import (
    SONG_NAME_LOOKUP_LIMIT,
    LinkedGroup,
    MatchingStorageError,
    SongCandidate,
)
from backend.repositories.song_candidates import SongCandidateRepository

# The name's ACTIVE links, each with its artist's merge root (M33; the artist itself when it is
# merged into nothing). Use after ``WITH RECURSIVE {MERGE_ROOTS_CTE},``.
_ACTIVE_LINKS_CTE = """active_links AS (
    SELECT l.id, l.artist_id, l.origin, l.strength, l.created_at,
           COALESCE(r.primary_id, l.artist_id) AS root_id
      FROM log_name_links l
      LEFT JOIN merge_roots r ON r.artist_id = l.artist_id
     WHERE l.broadcast_artist_id = %(name)s AND l.state = %(active)s
)"""

# The link part (C31): each (file, root) pair where a member of the root's group (the root and
# every artist merged into it) reaches the file, by tag (artist or album-artist MBID) or by
# credit (a performance of the file's work credits a member by artist id, or by MBID on a credit
# with no artist id). Any file status, no cap. One branch per index-backed join, so each read
# uses its own index. MBIDs are the members' current ones (``artists.mbid``), blanks left out.
# The groups' members come in as arrays, resolved first by ``_LINKED_GROUPS_SQL``: with the
# recursive merge CTE inline, the planner guessed tens of thousands of member rows (even with no
# merges) and read the file, performance and credit tables whole instead of by their indexes.
_LINK_PART_SQL = """WITH members AS (
    SELECT * FROM unnest(%(member_roots)s::text[], %(member_ids)s::text[]) AS m(root_id, member_id)
),
member_mbids AS (
    SELECT * FROM unnest(%(mbid_roots)s::text[], %(mbids)s::text[]) AS m(root_id, mbid)
)
SELECT f.id AS file_id, mm.root_id
  FROM member_mbids mm JOIN library_files f ON f.artist_mbid = mm.mbid
UNION
SELECT f.id, mm.root_id
  FROM member_mbids mm JOIN library_files f ON f.album_artist_mbid = mm.mbid
UNION
SELECT f.id, m.root_id
  FROM members m
  JOIN performance_credits c ON c.artist_id = m.member_id
  JOIN performances p ON p.id = c.performance_id
  JOIN library_files f ON f.work_id = p.work_id
UNION
SELECT f.id, mm.root_id
  FROM member_mbids mm
  JOIN performance_credits c ON c.artist_id IS NULL AND c.mbid = mm.mbid
  JOIN performances p ON p.id = c.performance_id
  JOIN library_files f ON f.work_id = p.work_id"""

# One row per ACTIVE link in Tier 1's link order (SPEC 1a S7, as ``_tier1_order``): manual
# first, then the strongest, then the oldest, then the id. One row per (link, member of its
# root's group, the root included): the link's artist, its root id, the member id and that
# member's current MBID. Python groups the rows by link and orders the members (root first,
# then by id), so the order is Python's, not a collation's.
_LINKED_GROUPS_SQL = f"""WITH RECURSIVE {MERGE_ROOTS_CTE},
{_ACTIVE_LINKS_CTE},
members AS (
    SELECT l.id AS link_id, l.root_id AS member_id FROM active_links l
    UNION
    SELECT l.id, r.artist_id FROM active_links l JOIN merge_roots r ON r.primary_id = l.root_id
)
SELECT l.id AS link_id, l.artist_id, l.root_id, m.member_id, a.mbid
  FROM active_links l
  JOIN members m ON m.link_id = l.id
  JOIN artists a ON a.id = m.member_id
 ORDER BY l.origin <> %(manual)s, l.strength DESC, l.created_at, l.id"""


def _link_params(broadcast_artist_id: UUID) -> dict[str, object]:
    """The parameters of ``_ACTIVE_LINKS_CTE``: the name and the active state."""
    return {"name": broadcast_artist_id, "active": LogNameLinkState.ACTIVE.value}


def _group_mbids(root_id: str, members: dict[str, str | None]) -> tuple[str, ...]:
    """The group's current MBIDs: the root's, then the members' by artist id; blanks dropped,
    each once."""
    order = [root_id] + sorted(set(members) - {root_id})
    mbids: list[str] = []
    for member in order:
        mbid = members.get(member)
        if mbid and mbid.strip() and mbid not in mbids:
            mbids.append(mbid)
    return tuple(mbids)


@translate_lost_connection(MatchingStorageError)
class PgSongCandidateRepository(SongCandidateRepository):
    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def candidates_for(self, broadcast_artist_id: UUID) -> list[SongCandidate]:
        normalized_name = self._normalized_name(broadcast_artist_id)
        if normalized_name is None:
            return []
        library = PgLibraryFileRepository(self._conn)
        files: dict[UUID, LibraryFile] = {
            file.id: file
            for file in library.get_by_normalized_artist_name(
                normalized_name, limit=SONG_NAME_LOOKUP_LIMIT
            )
        }
        groups = self._link_part(broadcast_artist_id)
        unread = sorted(set(groups) - set(files), key=str)
        files.update((file.id, file) for file in library.get_by_ids(unread))
        return [
            SongCandidate(file=files[file_id], link_groups=frozenset(groups.get(file_id, ())))
            for file_id in sorted(files, key=str)
        ]

    def linked_groups(self, broadcast_artist_id: UUID) -> list[LinkedGroup]:
        rows = self._linked_rows(broadcast_artist_id)
        # Rows come in link order; dicts keep insertion order, so each link keeps its place.
        links: dict[UUID, tuple[str, str]] = {}
        members: dict[UUID, dict[str, str | None]] = defaultdict(dict)
        for row in rows:
            link_id = row["link_id"]
            links.setdefault(link_id, (str(row["artist_id"]), str(row["root_id"])))
            members[link_id][str(row["member_id"])] = row["mbid"]
        return [
            LinkedGroup(
                artist_id=artist_id,
                root_id=root_id,
                mbids=_group_mbids(root_id, members[link_id]),
            )
            for link_id, (artist_id, root_id) in links.items()
        ]

    def _normalized_name(self, broadcast_artist_id: UUID) -> str | None:
        """The name's normalized spelling; None when the name is not on record."""
        row = self._conn.execute(
            "SELECT normalized_name FROM broadcast_artists WHERE id = %s",
            (broadcast_artist_id,),
        ).fetchone()
        return None if row is None else str(row["normalized_name"] or "")

    def _linked_rows(self, broadcast_artist_id: UUID) -> list[Any]:
        """``_LINKED_GROUPS_SQL``'s rows for the name: one per (ACTIVE link, group member)."""
        params = {**_link_params(broadcast_artist_id), "manual": LogNameLinkOrigin.MANUAL.value}
        return self._conn.execute(_LINKED_GROUPS_SQL, params).fetchall()

    def _link_part(self, broadcast_artist_id: UUID) -> dict[UUID, set[str]]:
        """Each file the name's ACTIVE links reach, with the root of every link that does."""
        linked = self._linked_rows(broadcast_artist_id)
        if not linked:
            return {}
        members = sorted({(str(row["root_id"]), str(row["member_id"])) for row in linked})
        # Blank MBIDs are left out, as SQL's TRIM(mbid) <> '' does (spaces only).
        mbids = sorted(
            {
                (str(row["root_id"]), str(row["mbid"]))
                for row in linked
                if row["mbid"] is not None and row["mbid"].strip(" ")
            }
        )
        params = {
            "member_roots": [root for root, _ in members],
            "member_ids": [member for _, member in members],
            "mbid_roots": [root for root, _ in mbids],
            "mbids": [mbid for _, mbid in mbids],
        }
        rows = self._conn.execute(_LINK_PART_SQL, params).fetchall()
        groups: dict[UUID, set[str]] = defaultdict(set)
        for row in rows:
            groups[row["file_id"]].add(str(row["root_id"]))
        return groups
