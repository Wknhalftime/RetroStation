"""The reads song matching needs to settle a new automatic match's performance (artist model
phase 4.3 PR 2b, SPEC S3, D6, D18; AUD-R122). It never writes: storing goes through
``SongMatchService`` (C52), and a stored performance's preferred copy through
``PerformanceRepository`` (3a S5)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable
from uuid import UUID

from backend.domain.credit_picks import WorkCredits
from backend.domain.curation import SongMaster
from backend.domain.library import LibraryFile


class SongPerformanceRepository(ABC):
    @abstractmethod
    def performances_built(self) -> bool:
        """Whether 3a's run-once build has set ``library.performances_built``: until then
        song matching asks no performance (D18 ask 9)."""
        ...

    @abstractmethod
    def work_of_file(self, file_id: UUID) -> WorkCredits | None:
        """The file's work (its own, else its recording's) with the work's performances and
        its stored master's performance as the default (None without a master); None: the file
        has no work. Song matching replaces that default with its main-copy pick's (D19), only
        for the file's own work: one reached only through the recording keeps the stored one."""
        ...

    @abstractmethod
    def master_of(self, work_id: str) -> SongMaster | None:
        """The work's song master as stored; None without one."""
        ...

    @abstractmethod
    def work_files(self, work_id: str) -> list[LibraryFile]:
        """The work's own files (``library_files.work_id``), any status: what song matching
        picks a main copy from (SPEC D19)."""
        ...

    @abstractmethod
    def performance_of_file(self, file_id: UUID) -> UUID | None:
        """The performance the file is a copy of; None when it is in none."""
        ...

    @abstractmethod
    def primaries(self, artist_ids: Iterable[str]) -> dict[str, str]:
        """Each merged artist's merge-group primary; an unmerged artist is left out."""
        ...
