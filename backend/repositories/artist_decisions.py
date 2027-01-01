"""Port for the shared artist names (artist model phase 5 PR 4; AUD-R134, AUD-R135)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Collection, Mapping, Sequence
from uuid import UUID

from backend.domain.artist_decisions import LinkerDuplicate, SharedArtistName


class ArtistDecisionRepository(ABC):
    @abstractmethod
    def names(self) -> Sequence[SharedArtistName]:
        """Each name the library holds a suggestion for, once, whatever is decided about it, its
        artists with the most files first."""

    @abstractmethod
    def duplicates(self) -> Sequence[LinkerDuplicate]:
        """Each artist the linker recorded as a duplicate that is on no side of a merge."""

    @abstractmethod
    def plays_by_name(self, artist_ids: Collection[str]) -> Mapping[str, Mapping[UUID, int]]:
        """Artist -> log name actively linked to it -> that name's plays."""

    @abstractmethod
    def set_kept(self, row_id: UUID, kept: bool) -> bool:
        """Keep the name of row *row_id* separate, or put it back, under every reason it is held
        for. False when there is no such row."""
