"""Link check's sample and labels on PostgreSQL (artist model phase 4.2 PR 2, SPEC S7; D3, D6;
migration 0059).

``sweep_made`` is D3's recompute: an artist is sweep-made when every present file carrying its
MBID holds several real MBIDs (placeholders aren't real), and at least one does. The adapter
writes in the caller's transaction and commits nothing.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from backend.db.repositories._pg_utils import translate_lost_connection
from backend.domain.catalog import SPECIAL_PURPOSE_MBIDS
from backend.domain.enums import LabelledBy, LinkCheckSource, LinkLabel
from backend.domain.link_check import Label, SampleLink, SampleRow
from backend.domain.system import StorageUnavailableError
from backend.repositories.link_check import LinkCheckRepository

_ROWS = """
SELECT s.id, s.broadcast_artist_id, s.log_name, s.target_key, s.target_mbid, s.target_name,
       s.evidence, s.source, s.shown_round,
       c.label AS c_label, c.sure AS c_sure, c.basis AS c_basis, c.labelled_at AS c_at,
       l.label AS l_label, l.labelled_at AS l_at
  FROM link_check_sample s
  LEFT JOIN link_check_labels c ON c.sample_id = s.id AND c.labelled_by = 'claude'
  LEFT JOIN link_check_labels l ON l.sample_id = s.id AND l.labelled_by = 'lance'
 ORDER BY s.created_at, s.id
"""

# D3: the real MBIDs each present file holds, then each MBID whose files all hold several.
_SWEEP_MADE = """
WITH held AS (
    SELECT f.id AS file_id, lower(m.mbid) AS mbid
      FROM library_files f
      CROSS JOIN LATERAL unnest(f.artist_mbids) AS m(mbid)
     WHERE f.file_status = 'present' AND NOT (lower(m.mbid) = ANY(%(special)s))
),
per_file AS (SELECT file_id, count(DISTINCT mbid) AS n FROM held GROUP BY file_id)
SELECT h.mbid
  FROM held h JOIN per_file p ON p.file_id = h.file_id
 GROUP BY h.mbid
HAVING bool_and(p.n >= 2)
"""


@translate_lost_connection(StorageUnavailableError)
class PgLinkCheckRepository(LinkCheckRepository):
    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def add_sample(self, links: Sequence[SampleLink]) -> list[UUID]:
        ids: list[UUID] = []
        for link in links:
            row = self._conn.execute(
                """INSERT INTO link_check_sample
                       (broadcast_artist_id, log_name, decision, target_key, target_mbid,
                        target_name, evidence, source)
                   VALUES (%s, %s, 'link', %s, %s, %s, %s, %s) RETURNING id""",
                (
                    link.broadcast_artist_id,
                    link.log_name,
                    link.target_key,
                    link.target_mbid,
                    link.target_name,
                    Jsonb(dict(link.evidence)),
                    link.source.value,
                ),
            ).fetchone()
            assert row is not None
            ids.append(UUID(str(row["id"])))
        return ids

    def rows(self) -> list[SampleRow]:
        return [_row(r) for r in self._conn.execute(_ROWS).fetchall()]

    def add_label(self, sample_id: UUID, label: Label) -> None:
        self._conn.execute(
            """INSERT INTO link_check_labels
                   (sample_id, label, labelled_by, sure, basis, labelled_at)
               VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (sample_id, labelled_by) DO UPDATE
                  SET label = EXCLUDED.label, sure = EXCLUDED.sure, basis = EXCLUDED.basis,
                      labelled_at = EXCLUDED.labelled_at""",
            (
                sample_id,
                label.label.value,
                label.labelled_by.value,
                label.sure if label.labelled_by is LabelledBy.CLAUDE else None,
                list(label.basis) if label.labelled_by is LabelledBy.CLAUDE else None,
                label.labelled_at,
            ),
        )

    def show(self, sample_ids: Collection[UUID], shown_round: int) -> None:
        if not sample_ids:
            return
        self._conn.execute(
            """UPDATE link_check_sample SET shown_round = %s
                WHERE id = ANY(%s) AND shown_round IS NULL""",
            (shown_round, list(sample_ids)),
        )

    def sweep_made(self) -> frozenset[str]:
        rows = self._conn.execute(
            _SWEEP_MADE, {"special": sorted(SPECIAL_PURPOSE_MBIDS)}
        ).fetchall()
        return frozenset(f"mbid:{r['mbid']}" for r in rows)


def _row(r: dict[str, Any]) -> SampleRow:
    claude = (
        None
        if r["c_label"] is None
        else Label(
            label=LinkLabel(r["c_label"]),
            labelled_by=LabelledBy.CLAUDE,
            labelled_at=r["c_at"],
            sure=r["c_sure"],
            basis=tuple(r["c_basis"] or ()),
        )
    )
    lance = (
        None
        if r["l_label"] is None
        else Label(LinkLabel(r["l_label"]), LabelledBy.LANCE, r["l_at"])
    )
    return SampleRow(
        id=UUID(str(r["id"])),
        link=SampleLink(
            broadcast_artist_id=UUID(str(r["broadcast_artist_id"])),
            log_name=r["log_name"],
            target_key=r["target_key"],
            target_mbid=r["target_mbid"],
            target_name=r["target_name"],
            evidence=r["evidence"],
            source=LinkCheckSource(r["source"]),
        ),
        shown_round=r["shown_round"],
        claude=claude,
        lance=lance,
    )
