"""The one song-candidate rule's reads (artist model phase 4.3 PR 2a, SPEC S1; C16, C31, M33)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from uuid import UUID

from backend.domain.matching import LinkedGroup, SongCandidate


class SongCandidateRepository(ABC):
    """The library files a log name's songs may match, and the name's active links as groups."""

    @abstractmethod
    def candidates_for(self, broadcast_artist_id: UUID) -> list[SongCandidate]:
        """Each candidate file once: the name's same-name part (PRESENT files whose normalized
        artist name is the name's, by id, at most ``SONG_NAME_LOOKUP_LIMIT``) and its link part
        (every file an ACTIVE link reaches, through merges, by tag or credit; uncapped)."""
        ...

    @abstractmethod
    def linked_groups(self, broadcast_artist_id: UUID) -> list[LinkedGroup]:
        """One entry per ACTIVE link, in Tier 1's link order (manual first, then the
        strongest, then the oldest)."""
        ...
