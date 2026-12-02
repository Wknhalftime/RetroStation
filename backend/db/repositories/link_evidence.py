"""The linker's evidence on PostgreSQL (artist model phase 4.2 PR 2, SPEC S2; D13; design C8,
C32, C43, C67, M33; R-k).

- **A file's credit** is its performance's credits (3a), in order: an artist by its id, or an
  MBID no artist holds yet (an MBID an artist now holds reads as that artist). A performer's key
  is ``mbid:`` and the MBID when it has one, else ``artist:`` and the artist's id; its name is
  the artist's, else the credited name.
- **Merge (M33):** an artist merged into another reads as the root its chain ends at
  (``MERGE_ROOTS_CTE``), in credits, exact names and C8's count.
- **C8's count (D13):** distinct acts per title, from the same credit keys, plus the root of
  each active link of a log name playing the title. 4.1's fill keeps its own SQL.
- **A cut title** is matched by ``starts_with()``, so LIKE's wildcards never apply.
- A missing file, a placeholder (``SPECIAL_PURPOSE_MBIDS``) and an unnamed stub hold nothing:
  a credit to an unnamed stub reads by its credited name.

The catalog, and the active links C8 counts, are read once per adapter, so once per run (C32,
R-k). The adapter commits nothing.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from typing import Any
from uuid import UUID

import psycopg

from backend.db.repositories._pg_utils import translate_lost_connection
from backend.db.repositories.artist_merges import MERGE_ROOTS_CTE
from backend.domain.catalog import SPECIAL_PURPOSE_MBIDS
from backend.domain.linking import Credit, Performer, PlayedTitle, TitleActs
from backend.domain.system import StorageUnavailableError
from backend.repositories.link_evidence import LinkEvidenceRepository

_SPECIAL = sorted(SPECIAL_PURPOSE_MBIDS)

# The performer key and name of the root artist ``ra`` (an artist row, never a placeholder).
_ARTIST_KEY = """CASE WHEN coalesce(ra.mbid, '') <> '' THEN 'mbid:' || lower(ra.mbid)
                      ELSE 'artist:' || ra.id END"""

_PLAYED = """
WITH lines AS (
    SELECT ti.normalized_title, ti.original_title,
           coalesce(sum(sip.play_count), 0)::bigint AS plays
      FROM track_identities ti
      LEFT JOIN station_identity_plays sip ON sip.identity_id = ti.id
     WHERE ti.broadcast_artist_id = %(id)s AND coalesce(ti.normalized_title, '') <> ''
     GROUP BY ti.id
)
SELECT normalized_title, sum(plays)::bigint AS plays,
       (array_agg(original_title ORDER BY plays DESC, original_title))[1] AS title
  FROM lines
 GROUP BY normalized_title
 ORDER BY plays DESC, normalized_title
"""

# Each present file holding a wanted title (an equal title, or one a cut title starts), and
# each performer of its performance's credit, in order.
_FILE_CREDITS = f"""
WITH RECURSIVE {MERGE_ROOTS_CTE},
matched AS (
    SELECT w.title AS wanted, f.id AS file_id, f.performance_id
      FROM unnest(%(titles)s::text[]) AS w(title)
      JOIN library_files f ON f.normalized_title = w.title
     WHERE f.file_status = 'present' AND f.performance_id IS NOT NULL
    UNION ALL
    SELECT w.title, f.id, f.performance_id
      FROM unnest(%(prefixes)s::text[]) AS w(title)
      JOIN library_files f ON starts_with(f.normalized_title, w.title)
     WHERE f.file_status = 'present' AND f.performance_id IS NOT NULL
)
SELECT m.wanted, m.file_id, pc.position,
       CASE WHEN ra.id IS NULL THEN 'mbid:' || lower(pc.mbid) ELSE {_ARTIST_KEY} END AS key,
       coalesce(nullif(ra.name, ra.mbid), pc.credited_name, pc.mbid) AS name
  FROM matched m
  JOIN performance_credits pc ON pc.performance_id = m.performance_id
  LEFT JOIN artists held ON pc.artist_id IS NULL AND held.mbid = pc.mbid
  LEFT JOIN merge_roots mr ON mr.artist_id = coalesce(pc.artist_id, held.id)
  LEFT JOIN artists ra ON ra.id = coalesce(mr.primary_id, pc.artist_id, held.id)
 WHERE NOT (coalesce(ra.mbid, pc.mbid, '') = ANY(%(special)s))
 ORDER BY m.wanted, m.file_id, pc.position
"""

# The acts the log names playing a wanted title (as logged, cut or not) are actively linked to.
_LINKED_ACTS = f"""
WITH RECURSIVE {MERGE_ROOTS_CTE}
SELECT DISTINCT w.title AS wanted, {_ARTIST_KEY} AS key
  FROM unnest(%(titles)s::text[]) AS w(title)
  JOIN track_identities ti ON ti.normalized_title = w.title
  JOIN log_name_links l
    ON l.broadcast_artist_id = ti.broadcast_artist_id AND l.state = 'active'
   AND l.id = ANY(%(linked)s::uuid[])
  LEFT JOIN merge_roots mr ON mr.artist_id = l.artist_id
  JOIN artists ra ON ra.id = coalesce(mr.primary_id, l.artist_id)
 WHERE NOT (coalesce(ra.mbid, '') = ANY(%(special)s))
"""

_NAMED = f"""
WITH RECURSIVE {MERGE_ROOTS_CTE},
named AS (
    SELECT a.id FROM artists a WHERE a.normalized_name = %(name)s
    UNION
    SELECT n.artist_id FROM artist_names n WHERE n.normalized_name = %(name)s
)
SELECT DISTINCT {_ARTIST_KEY} AS key, ra.name
  FROM named
  LEFT JOIN merge_roots mr ON mr.artist_id = named.id
  JOIN artists ra ON ra.id = coalesce(mr.primary_id, named.id)
 WHERE NOT (coalesce(ra.mbid, '') = ANY(%(special)s))
   AND ra.name IS DISTINCT FROM ra.mbid
 ORDER BY key
"""

_CATALOG = f"""
SELECT {_ARTIST_KEY} AS key, ra.name
  FROM artists ra
 WHERE NOT EXISTS (SELECT 1 FROM artist_merges m WHERE m.artist_id = ra.id)
   AND NOT (coalesce(ra.mbid, '') = ANY(%(special)s))
   AND ra.name IS NOT NULL AND ra.name IS DISTINCT FROM ra.mbid
 ORDER BY key
"""

_ACTIVE_LINKS = "SELECT id FROM log_name_links WHERE state = 'active'"

_MANUAL = """
SELECT EXISTS (
    SELECT 1 FROM log_name_links
     WHERE broadcast_artist_id = %(id)s AND origin = 'manual' AND state = 'active'
) AS manual
"""


@translate_lost_connection(StorageUnavailableError)
class PgLinkEvidenceRepository(LinkEvidenceRepository):
    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn
        self._catalog: list[Performer] | None = None
        self._linked: list[UUID] | None = None

    def _active_links(self) -> list[UUID]:
        """The active links C8 counts, read once per adapter (R-k): a link the linker writes
        later in the run never changes a later name's count, so linker mode decides as the dry
        run did, whatever order the names come in."""
        if self._linked is None:
            self._linked = [r["id"] for r in self._conn.execute(_ACTIVE_LINKS).fetchall()]
        return self._linked

    def played_titles(self, broadcast_artist_id: UUID) -> list[PlayedTitle]:
        rows = self._conn.execute(_PLAYED, {"id": broadcast_artist_id}).fetchall()
        return [
            PlayedTitle(str(r["normalized_title"]), str(r["title"]), int(r["plays"])) for r in rows
        ]

    def _file_credits(
        self, normalized_titles: Collection[str], prefixes: Collection[str]
    ) -> dict[str, list[Credit]]:
        """Per title asked, the distinct credits of the present files holding it, in file
        order."""
        rows = self._conn.execute(
            _FILE_CREDITS,
            {"titles": list(normalized_titles), "prefixes": list(prefixes), "special": _SPECIAL},
        ).fetchall()
        by_file: dict[tuple[str, Any], list[Performer]] = defaultdict(list)
        for r in rows:
            performer = Performer(str(r["key"]), str(r["name"]))
            held = by_file[(str(r["wanted"]), r["file_id"])]
            if performer not in held:
                held.append(performer)
        found: dict[str, list[Credit]] = {}
        for (wanted, _file), performers in by_file.items():
            credit = Credit(tuple(performers))
            if credit not in found.setdefault(wanted, []):
                found[wanted].append(credit)
        return found

    def library_credits(
        self, normalized_titles: Collection[str], prefixes: Collection[str] = ()
    ) -> dict[str, list[Credit]]:
        return self._file_credits(normalized_titles, prefixes)

    def performers_named(self, normalized_name: str) -> list[Performer]:
        rows = self._conn.execute(_NAMED, {"name": normalized_name, "special": _SPECIAL}).fetchall()
        return [Performer(str(r["key"]), str(r["name"])) for r in rows]

    def catalog(self) -> list[Performer]:
        if self._catalog is None:
            rows = self._conn.execute(_CATALOG, {"special": _SPECIAL}).fetchall()
            self._catalog = [Performer(str(r["key"]), str(r["name"])) for r in rows]
        return list(self._catalog)

    def title_acts(
        self, normalized_titles: Collection[str], prefixes: Collection[str] = ()
    ) -> dict[str, TitleActs]:
        wanted = [*normalized_titles, *prefixes]
        acts: dict[str, set[str]] = {title: set() for title in wanted}
        for title, credits in self._file_credits(normalized_titles, prefixes).items():
            acts[title] |= {p.key for credit in credits for p in credit.performers}
        rows = self._conn.execute(
            _LINKED_ACTS,
            {"titles": wanted, "special": _SPECIAL, "linked": self._active_links()},
        ).fetchall()
        for r in rows:
            acts[str(r["wanted"])].add(str(r["key"]))
        return {
            title: TitleActs(count=len(keys), sole=next(iter(keys)) if len(keys) == 1 else None)
            for title, keys in acts.items()
        }

    def holds_manual_link(self, broadcast_artist_id: UUID) -> bool:
        row = self._conn.execute(_MANUAL, {"id": broadcast_artist_id}).fetchone()
        return bool(row is not None and row["manual"])
