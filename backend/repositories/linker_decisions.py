"""What each linker run decided (artist model phase 4.2 PR 2, SPEC S5; R-b; migration 0059).

One row per decision of each name the linker read: its kind, the performer it names (none for
a wait) and its evidence v1. The dry run writes only these; nothing reads them back to link.
"""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from uuid import UUID

from backend.domain.linking import LinkerDecisionRow


class LinkerDecisionRepository(ABC):
    @abstractmethod
    def record(self, rows: Sequence[LinkerDecisionRow]) -> None:
        """Add *rows*, in the caller's transaction. On PostgreSQL a row its run already holds
        (the same name, kind and target under one run_id) is skipped (migration 0062, COST-2)."""
        ...

    @abstractmethod
    def for_name(self, broadcast_artist_id: UUID) -> list[LinkerDecisionRow]:
        """Every decision recorded for the log name, oldest first."""
        ...
