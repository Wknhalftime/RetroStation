"""``linker_decisions`` on PostgreSQL (artist model phase 4.2 PR 2, SPEC S5; migration 0059).

The adapter writes in the caller's transaction and commits nothing.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from backend.db.repositories._pg_utils import translate_lost_connection
from backend.domain.enums import LinkKind
from backend.domain.linking import LinkerDecisionRow
from backend.domain.system import StorageUnavailableError
from backend.repositories.linker_decisions import LinkerDecisionRepository


@translate_lost_connection(StorageUnavailableError)
class PgLinkerDecisionRepository(LinkerDecisionRepository):
    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def record(self, rows: Sequence[LinkerDecisionRow]) -> None:
        if not rows:
            return
        with self._conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO linker_decisions
                       (broadcast_artist_id, run_id, decision, target_key, target_name, evidence)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                [
                    (
                        row.broadcast_artist_id,
                        row.run_id,
                        row.kind.value,
                        row.target_key,
                        row.target_name,
                        Jsonb(dict(row.evidence)),
                    )
                    for row in rows
                ],
            )

    def for_name(self, broadcast_artist_id: UUID) -> list[LinkerDecisionRow]:
        rows = self._conn.execute(
            """SELECT broadcast_artist_id, run_id, decision, target_key, target_name, evidence
                 FROM linker_decisions WHERE broadcast_artist_id = %s
                ORDER BY decided_at, id""",
            (broadcast_artist_id,),
        ).fetchall()
        return [
            LinkerDecisionRow(
                broadcast_artist_id=UUID(str(r["broadcast_artist_id"])),
                run_id=r["run_id"],
                kind=LinkKind(r["decision"]),
                target_key=r["target_key"],
                target_name=r["target_name"],
                evidence=r["evidence"],
            )
            for r in rows
        ]
