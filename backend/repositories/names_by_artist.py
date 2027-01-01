from __future__ import annotations

from abc import ABC, abstractmethod
from uuid import UUID

from backend.domain.names_by_artist import ArtistGroupPage, Performer, UnlinkedNamePage


class NamesByArtistReader(ABC):
    """The Resolution Center's "By artist" reads (phase 5 PR 1, AUD-R127).

    Plays are ``station_identity_plays``' counts, so a play of a playlist with no station isn't
    counted. Both lists come most played first, in a fixed order, so pages never repeat or skip
    a row. ``search`` is plain text, in any case; None lists everything.
    """

    @abstractmethod
    async def artist_groups(self, search: str | None, limit: int, offset: int) -> ArtistGroupPage:
        """The names with an active link, under their artists after merges. A group is found by any
        of its artists' names, and then lists all its names, or by a log name, and then lists the
        names found."""

    @abstractmethod
    async def unlinked_names(self, search: str | None, limit: int, offset: int) -> UnlinkedNamePage:
        """The names with no active link that aren't on the not-an-artist list."""

    @abstractmethod
    async def performers(self, name_id: UUID) -> list[Performer]:
        """The log name's active links, oldest first."""
