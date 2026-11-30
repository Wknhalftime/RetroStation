"""What evidence linking's local sources read (artist model phase 4.2 PR 1, SPEC S2; design C8,
C32, C43, C67, M33). PR 2 adds the PostgreSQL adapter and its contract test.

A merged artist is read as the artist it merged into (M33), in credits and in C8's count alike.
A played title the log cut short ("...") is passed in ``prefixes``: it matches every library
title it starts (C67).
"""

from abc import ABC, abstractmethod
from collections.abc import Collection
from uuid import UUID

from backend.domain.linking import Credit, Performer, PlayedTitle, TitleActs


class LinkEvidenceRepository(ABC):
    @abstractmethod
    def played_titles(self, broadcast_artist_id: UUID) -> list[PlayedTitle]:
        """The titles the log name played, most played first."""
        ...

    @abstractmethod
    def library_credits(
        self, normalized_titles: Collection[str], prefixes: Collection[str] = ()
    ) -> dict[str, list[Credit]]:
        """Per title asked, the distinct credits of the present library files holding it."""
        ...

    @abstractmethod
    def performers_named(self, normalized_name: str) -> list[Performer]:
        """The artists an exact name points at: an artist's own name or one of its
        ``artist_names`` (C43), each through Merge to its survivor (M33)."""
        ...

    @abstractmethod
    def catalog(self) -> list[Performer]:
        """Every artist not merged into another, for the close-name shortlist (C32)."""
        ...

    @abstractmethod
    def title_acts(
        self, normalized_titles: Collection[str], prefixes: Collection[str] = ()
    ) -> dict[str, TitleActs]:
        """C8, per title asked: the distinct acts holding it, each performer of a present
        file's credit once and each act a log name playing it is actively linked to once."""
        ...

    @abstractmethod
    def holds_manual_link(self, broadcast_artist_id: UUID) -> bool:
        """Whether the log name holds a manual link (C18): the linker leaves it alone."""
        ...
