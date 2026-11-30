"""In-memory LinkerDecisionRepository (artist model phase 4.2 PR 2, SPEC S5; R-b).

``linker_decisions`` holds what each run of the linker decided for each name it read: one row
per decision (``LinkerDecisionRow``), its kind, the performer it names (none for ``wait``), and
its evidence v1. The dry run writes only these; nothing reads them back to link.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from backend.domain.linking import LinkerDecisionRow
from backend.repositories.linker_decisions import LinkerDecisionRepository


class FakeLinkerDecisionRepository(LinkerDecisionRepository):
    def __init__(self) -> None:
        self.rows: list[LinkerDecisionRow] = []

    def record(self, rows: Sequence[LinkerDecisionRow]) -> None:
        self.rows.extend(rows)

    def for_name(self, broadcast_artist_id: UUID) -> list[LinkerDecisionRow]:
        return [row for row in self.rows if row.broadcast_artist_id == broadcast_artist_id]
