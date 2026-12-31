"""A link reopens the log name's songs (artist model phase 4.3 PR 2a, SPEC D13, D15(a))."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Collection
from uuid import UUID


class SongLinkRewindRepository(ABC):
    """The artist stage's one song write, and the read that queues song matching after it."""

    @abstractmethod
    def rewind_on_link(self, broadcast_artist_id: UUID) -> None:
        """Put back to pending every needs_review or auto_rejected song of this name, in every
        playlist (a line of a listed name excepted). Never touches manual_rejected (D15(a))."""
        ...

    @abstractmethod
    def playlists_with_pending_songs(self, broadcast_artist_ids: Collection[UUID]) -> set[UUID]:
        """Every playlist that plays a pending song of one of these names (a line of a listed
        name excepted). An empty collection: none."""
        ...
