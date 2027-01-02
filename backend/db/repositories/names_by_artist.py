"""The Resolution Center's "By artist" reads, on the request's async connection (artist model
phase 5 PR 1, SPEC S1 to S4; AUD-R127)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg import AsyncConnection

from backend.db.repositories.artist_merges import MERGE_ROOTS_CTE
from backend.domain.names_by_artist import (
    ArtistGroup,
    ArtistGroupPage,
    GroupedName,
    NamedArtist,
    Performer,
    UnlinkedName,
    UnlinkedNamePage,
)
from backend.repositories.names_by_artist import NamesByArtistReader


def _shown(column: str, evidence_key: str) -> str:
    """What to show of the artist ``a``: its own *column*, or while it is a stub, whose name is its
    MBID, what the oldest link that names it kept in its evidence. NULL when none did."""
    return f"""CASE WHEN a.name IS DISTINCT FROM a.mbid THEN a.{column} ELSE (
        SELECT e.evidence ->> '{evidence_key}' FROM log_name_links e
         WHERE e.artist_id = a.id AND e.evidence ->> 'target_name' IS NOT NULL
         ORDER BY e.created_at, e.id LIMIT 1) END"""


_NAME = _shown("name", "target_name")
_DISAMBIGUATION = _shown("disambiguation", "target_disambiguation")

_NOT_LISTED = """NOT EXISTS (SELECT 1 FROM log_name_placeholders ph
                       WHERE ph.normalized_name = ba.normalized_name)"""

# strpos, not LIKE: a searched %, _ or \ is a plain character.
_NAME_FOUND = "strpos(lower(ba.original_name), lower(%(search)s::text)) > 0"

_NAME_PLAYS = """name_plays AS MATERIALIZED (
    SELECT ti.broadcast_artist_id AS name_id, sum(sip.play_count)::bigint AS plays
      FROM station_identity_plays sip
      JOIN track_identities ti ON ti.id = sip.identity_id
     GROUP BY ti.broadcast_artist_id
)"""

# One row, whatever the page holds, so the totals stand on a page past the end.
# linked: each name and the main artist of each of its active links, once.
# found_roots: the groups some member of which the search names.
# listed: the rows of linked to show, a group's names and plays.
_ARTIST_GROUPS_SQL = f"""
WITH RECURSIVE {MERGE_ROOTS_CTE},
{_NAME_PLAYS},
linked AS MATERIALIZED (
    SELECT DISTINCT l.broadcast_artist_id AS name_id,
           COALESCE(mr.primary_id, l.artist_id) AS root_id
      FROM log_name_links l
      JOIN broadcast_artists ba ON ba.id = l.broadcast_artist_id
      LEFT JOIN merge_roots mr ON mr.artist_id = l.artist_id
     WHERE l.state = 'active' AND {_NOT_LISTED}
),
found_roots AS MATERIALIZED (
    SELECT DISTINCT k.root_id
      FROM linked k
      JOIN LATERAL (SELECT k.root_id AS id
                    UNION ALL
                    SELECT mr.artist_id FROM merge_roots mr WHERE mr.primary_id = k.root_id
                   ) member ON TRUE
      JOIN artists a ON a.id = member.id
     WHERE %(search)s::text IS NOT NULL
       AND strpos(lower({_NAME}), lower(%(search)s::text)) > 0
),
listed AS MATERIALIZED (
    SELECT k.root_id, k.name_id, ba.original_name, ba.match_status,
           COALESCE(np.plays, 0) AS plays
      FROM linked k
      JOIN broadcast_artists ba ON ba.id = k.name_id
      LEFT JOIN name_plays np ON np.name_id = k.name_id
     WHERE %(search)s::text IS NULL
        OR {_NAME_FOUND}
        OR k.root_id IN (SELECT root_id FROM found_roots)
),
page AS (
    SELECT root_id, sum(plays)::bigint AS plays
      FROM listed
     GROUP BY root_id
     ORDER BY sum(plays) DESC, root_id
     LIMIT %(limit)s OFFSET %(offset)s
)
SELECT (SELECT count(DISTINCT root_id) FROM listed) AS group_total,
       (SELECT count(DISTINCT name_id) FROM listed) AS total,
       (SELECT json_agg(g ORDER BY g.plays DESC, g.artist_id) FROM (
          SELECT page.root_id AS artist_id, {_NAME} AS name, a.mbid,
                 {_DISAMBIGUATION} AS disambiguation, page.plays,
                 (SELECT json_agg(json_build_object(
                             'id', n.name_id, 'original_name', n.original_name,
                             'match_status', n.match_status, 'plays', n.plays,
                             'other_artists', (
                                 SELECT json_agg(json_build_object(
                                            'artist_id', a.id, 'name', {_NAME}, 'mbid', a.mbid)
                                            ORDER BY a.id)
                                   FROM linked other JOIN artists a ON a.id = other.root_id
                                  WHERE other.name_id = n.name_id
                                    AND other.root_id <> page.root_id))
                             ORDER BY n.plays DESC, n.original_name, n.name_id)
                    FROM listed n
                   WHERE n.root_id = page.root_id) AS names
            FROM page JOIN artists a ON a.id = page.root_id
       ) g) AS groups
"""

_UNLINKED_NAMES_SQL = f"""
WITH {_NAME_PLAYS},
unlinked AS MATERIALIZED (
    SELECT ba.id, ba.original_name, ba.match_status, COALESCE(np.plays, 0) AS plays
      FROM broadcast_artists ba
      LEFT JOIN name_plays np ON np.name_id = ba.id
     WHERE NOT EXISTS (SELECT 1 FROM log_name_links l
                        WHERE l.broadcast_artist_id = ba.id AND l.state = 'active')
       AND {_NOT_LISTED}
       AND (%(search)s::text IS NULL OR {_NAME_FOUND})
)
SELECT (SELECT count(*) FROM unlinked) AS total,
       (SELECT json_agg(u ORDER BY u.plays DESC, u.original_name, u.id) FROM (
          SELECT * FROM unlinked
           ORDER BY plays DESC, original_name, id
           LIMIT %(limit)s OFFSET %(offset)s
       ) u) AS names
"""

_PERFORMERS_SQL = f"""
WITH RECURSIVE {MERGE_ROOTS_CTE}
SELECT a.id AS artist_id, {_NAME} AS name, {_DISAMBIGUATION} AS disambiguation, a.mbid, l.origin,
       (SELECT json_build_object('artist_id', a.id, 'name', {_NAME}, 'mbid', a.mbid)
          FROM merge_roots mr JOIN artists a ON a.id = mr.primary_id
         WHERE mr.artist_id = l.artist_id) AS merged_into
  FROM log_name_links l
  JOIN artists a ON a.id = l.artist_id
 WHERE l.broadcast_artist_id = %s AND l.state = 'active'
 ORDER BY l.created_at, l.id
"""


class AsyncNamesByArtistReader(NamesByArtistReader):
    """The "By artist" reads, on the request's async connection."""

    def __init__(self, conn: AsyncConnection[Any]) -> None:
        self._conn = conn

    async def artist_groups(self, search: str | None, limit: int, offset: int) -> ArtistGroupPage:
        row = await self._one(_ARTIST_GROUPS_SQL, search, limit, offset)
        return ArtistGroupPage(
            groups=[
                ArtistGroup(**{**group, "names": [_grouped_name(n) for n in group["names"]]})
                for group in row["groups"] or []
            ],
            group_total=row["group_total"],
            total=row["total"],
        )

    async def unlinked_names(self, search: str | None, limit: int, offset: int) -> UnlinkedNamePage:
        row = await self._one(_UNLINKED_NAMES_SQL, search, limit, offset)
        names = [UnlinkedName(**{**n, "id": UUID(n["id"])}) for n in row["names"] or []]
        return UnlinkedNamePage(names=names, total=row["total"])

    async def performers(self, name_id: UUID) -> list[Performer]:
        cur = await self._conn.execute(_PERFORMERS_SQL, (name_id,))
        return [
            Performer(
                **{
                    **row,
                    "merged_into": NamedArtist(**row["merged_into"])
                    if row["merged_into"]
                    else None,
                }
            )
            for row in await cur.fetchall()
        ]

    async def _one(self, sql: str, search: str | None, limit: int, offset: int) -> dict[str, Any]:
        cur = await self._conn.execute(sql, {"search": search, "limit": limit, "offset": offset})
        row: dict[str, Any] | None = await cur.fetchone()
        assert row is not None  # a SELECT of subqueries is always one row
        return row


def _grouped_name(row: dict[str, Any]) -> GroupedName:
    others = [NamedArtist(**artist) for artist in row["other_artists"] or []]
    return GroupedName(**{**row, "id": UUID(row["id"]), "other_artists": others})
