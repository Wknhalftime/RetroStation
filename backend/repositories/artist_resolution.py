"""The Resolution Center's artist Resolve and Unmatch: what they write on a log name and its
songs, moved from ``routers/matching.py`` unchanged when the two routes became sync routes
(phase 1a, C75). A log name's links are written through ``LogNameLinkService``, never here.
"""

from abc import ABC, abstractmethod
from uuid import UUID

from backend.domain.enums import MatchStatus


class ArtistResolutionRepository(ABC):
    @abstractmethod
    def exists(self, broadcast_artist_id: UUID) -> bool:
        """Whether the log name exists."""
        ...

    @abstractmethod
    def status_of(self, broadcast_artist_id: UUID) -> MatchStatus | None:
        """The log name's status; None when it does not exist."""
        ...

    @abstractmethod
    def reopen_songs_in_review(self, broadcast_artist_id: UUID) -> None:
        """Put the name's pending and undecided songs (needs_review, auto_rejected,
        manual_rejected: SONG_UNDECIDED_STATUSES, #222) back to pending, tier and reason
        cleared, so the next run re-matches them against the name's new link. A song held for
        review because the name was rejected (NAME_REJECTED, phase 4.3 R-1) goes back too: the
        name is now matched, so Tier 1 decides it."""
        ...

    @abstractmethod
    def delete_pending_song_matches(self, broadcast_artist_id: UUID) -> None:
        """Delete the match rows of every pending song of the name."""
        ...

    @abstractmethod
    def playlists_playing(self, broadcast_artist_id: UUID) -> list[UUID]:
        """Every playlist that played one of the name's songs."""
        ...

    @abstractmethod
    def unmatch_if_decided(self, broadcast_artist_id: UUID) -> bool:
        """Put a matched or rejected log name back in review (USER_UNMATCHED), in one
        statement; whether it was in such a state."""
        ...
