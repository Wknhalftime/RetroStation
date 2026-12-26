from abc import ABC, abstractmethod
from collections.abc import Collection
from uuid import UUID

from backend.domain.broadcast import BroadcastTrackIdentity
from backend.domain.enums import MatchStatus, MatchTier, ReasonCode


class BroadcastTrackIdentityRepository(ABC):
    @abstractmethod
    def upsert(self, identity: BroadcastTrackIdentity) -> BroadcastTrackIdentity:
        """Insert or ignore on normalized_signature conflict. Always returns stored row."""
        ...

    @abstractmethod
    def get_by_id(self, identity_id: UUID) -> BroadcastTrackIdentity | None: ...

    @abstractmethod
    def get_by_signature(self, normalized_signature: str) -> BroadcastTrackIdentity | None: ...

    @abstractmethod
    def get_for_artist(self, artist_id: UUID) -> list[BroadcastTrackIdentity]: ...

    @abstractmethod
    def get_pending_for_playlist(self, playlist_id: UUID) -> list[BroadcastTrackIdentity]:
        """Identities linked to this playlist's events with match_status=PENDING, each once.

        In the order they were first played in this playlist, ties by id. (The fake keeps no play
        times: it returns them in the order they were added.)

        Their embedding is not loaded (None): matching never reads it (AUD-R020)."""
        ...

    @abstractmethod
    def get_unembedded_for_playlist(self, playlist_id: UUID) -> list[BroadcastTrackIdentity]:
        """Identities linked to this playlist's events with embedding IS NULL."""
        ...

    @abstractmethod
    def update_match_status(
        self,
        identity_id: UUID,
        status: MatchStatus,
        tier: MatchTier | None,
        reason_code: ReasonCode | None = None,
        reason_detail: str | None = None,
    ) -> None:
        """Update match status plus optional reason metadata.

        tier is required to be passed explicitly — even as None — so callers
        make a conscious choice for statuses like AUTO_MATCHED that require a
        tier and cannot silently null it by omitting the argument. reason_code
        / reason_detail default to None; passing None explicitly clears any
        previously-persisted reason.
        """
        ...

    @abstractmethod
    def release_to_review(self, identity_id: UUID, held_detail: str) -> None:
        """Put a song whose last match was just released (its file deleted) back in review.

        It becomes needs_review / LIBRARY_FILE_REMOVED, tier cleared (spec C2), unless it is
        held for review because its name is rejected (needs_review / NAME_REJECTED, phase 4.3
        R-1): then it stays needs_review / NAME_REJECTED, with *held_detail* as its detail, so
        the hold is kept (Lance 2026-12-24: "Keep the hold"). One guarded write: the song's
        state as the write finds it decides, not an earlier read.
        """
        ...

    @abstractmethod
    def update_match_status_if_pending(
        self,
        identity_id: UUID,
        status: MatchStatus,
        tier: MatchTier | None,
        reason_code: ReasonCode | None = None,
        reason_detail: str | None = None,
        rejected_file_ids_read: Collection[UUID] | None = None,
        artist_status_read: MatchStatus | None = None,
    ) -> bool:
        """`update_match_status`, but only while the row is still PENDING.

        Used by the matching worker (AUD-R018): the API runs in another process, so a
        decision the user makes while the worker runs must not be overwritten. Returns True
        when the row was still PENDING and was updated; False, changing nothing, otherwise.

        With ``rejected_file_ids_read`` (the rejected files the worker scored the song
        against), the row must also still hold exactly those files, compared as a set. A
        song rejected and sent back to pending while the run held its old read is left
        pending for the matching job that sent it back (docs/tla/MatchingStatus.tla,
        NoRejectedStaleWrite).

        With ``artist_status_read`` (the status of the song's artist when the worker read it),
        the artist must still have that status. A song whose artist the curator linked or
        rejected while the run held its old read is left pending for the matching job the
        link enqueued (tests/integration/test_stale_artist_link_pg.py). A relink to another
        target keeps the status, so it is not caught.
        """
        ...

    @abstractmethod
    def update_embedding(self, identity_id: UUID, embedding: list[float]) -> None: ...

    @abstractmethod
    def bulk_reject_by_artist(self, artist_id: UUID) -> None:
        """Set PENDING identities for this artist to AUTO_REJECTED, and delete their match
        rows."""
        ...

    @abstractmethod
    def bulk_defer_by_artist(self, broadcast_artist_id: UUID) -> int:
        """Set PENDING identities under this artist to NEEDS_REVIEW/DEFERRED_RETRY.

        Mirrors ``bulk_reject_by_artist`` but uses the retryable DEFERRED_RETRY
        reason code (so the next playlist's reset path picks them back up)
        instead of the terminal AUTO_REJECTED status. Already-matched identities
        are left alone. Returns rows changed. Their match rows are deleted in the same
        statement.
        """
        ...

    @abstractmethod
    def reset_deferred_by_artist_ids(self, artist_ids: list[UUID]) -> int:
        """Reset NEEDS_REVIEW/DEFERRED_RETRY identities under the given artists
        back to PENDING. Returns rows reset.

        Empty input returns 0 without hitting the DB. Reason-code-scoped:
        AUTO_REJECTED rows and non-DEFERRED_RETRY NEEDS_REVIEW rows are
        untouched.
        """
        ...

    @abstractmethod
    def rewind_undecided(self, artist_ids: Collection[UUID] | None) -> int:
        """Return undecided songs (NEEDS_REVIEW, AUTO_REJECTED, MANUAL_REJECTED) under these
        broadcast artists to PENDING with tier and reason cleared; returns rows changed. None
        means every song, an empty collection none. Status only: match rows and
        rejected_file_ids stay (AUD-R022 D1/D2, spec 2026-10-05 §4.2; MANUAL_REJECTED:
        AUD-R029, spec 2026-10-13 R1). The artist's own status matters only for a held song:
        one held for review because its name is rejected (NEEDS_REVIEW / NAME_REJECTED) stays
        in review while its name is not auto_matched or manual_matched (phase 4.3 R-1: the
        hold is sticky)."""
        ...

    @abstractmethod
    def rewind_mb_unavailable(self) -> int:
        """Return every NEEDS_REVIEW / MB_UNAVAILABLE song (deferred by a MusicBrainz outage),
        whatever its artist, to PENDING with tier and reason cleared; returns rows changed.
        MusicBrainz coming back changes no library file, so a re-check's wave cannot name such
        a song (AUD-R028, D16). Other statuses that keep the reason, DEFERRED_RETRY songs and
        artists are untouched."""
        ...

    @abstractmethod
    def playlist_ids_with_pending(self) -> set[UUID]:
        """Every playlist with a play of a PENDING song (the re-check's fan-out)."""
        ...
