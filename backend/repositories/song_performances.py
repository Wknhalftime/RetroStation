"""The reads song matching needs to settle a new automatic match's performance (artist model
phase 4.3 PR 2b, SPEC S3, D6, D18; AUD-R122). It never writes: storing goes through
``SongMatchService`` (C52), and a stored performance's preferred copy through
``PerformanceRepository`` (3a S5)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable
from uuid import UUID

from backend.domain.credit_picks import WorkCredits


class SongPerformanceRepository(ABC):
    @abstractmethod
    def performances_built(self) -> bool:
        """Whether 3a's run-once build has set ``library.performances_built``: until then
        song matching asks no performance (D18 ask 9)."""
        ...

    @abstractmethod
    def work_of_file(self, file_id: UUID) -> WorkCredits | None:
        """The file's work (its own, else its recording's) with the work's performances and
        default (its master's performance, None without a master); None: the file has no
        work."""
        ...

    @abstractmethod
    def primaries(self, artist_ids: Iterable[str]) -> dict[str, str]:
        """Each merged artist's merge-group primary; an unmerged artist is left out."""
        ...
