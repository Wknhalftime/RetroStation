from collections.abc import Collection
from dataclasses import replace
from uuid import UUID

from backend.domain.broadcast import BroadcastTrackIdentity
from backend.domain.enums import MatchStatus, MatchTier, ReasonCode
from backend.domain.matching import NAME_MATCHED_STATUSES
from backend.repositories.broadcast_artists import BroadcastArtistRepository
from backend.repositories.broadcast_track_identities import BroadcastTrackIdentityRepository

# The statuses a re-check rewinds (AUD-R022 D1, D2; spec 2026-10-05 §4.2), plus a song the
# curator rejected, which is re-checked on every run (spec 2026-10-13 R1).
_UNDECIDED = (MatchStatus.NEEDS_REVIEW, MatchStatus.AUTO_REJECTED, MatchStatus.MANUAL_REJECTED)


class FakeBroadcastTrackIdentityRepository(BroadcastTrackIdentityRepository):
    def __init__(self, artists: BroadcastArtistRepository | None = None) -> None:
        self._data: dict[UUID, BroadcastTrackIdentity] = {}
        self._playlist_identities: dict[UUID, set[UUID]] = {}
        # With the artists, the guarded write also checks the song's artist status
        # (artist_status_read), as Pg does with a subquery; without them it cannot.
        self._artists = artists

    def register_playlist_identity(self, playlist_id: UUID, identity_id: UUID) -> None:
        self._playlist_identities.setdefault(playlist_id, set()).add(identity_id)

    def upsert(self, identity: BroadcastTrackIdentity) -> BroadcastTrackIdentity:
        existing = self.get_by_signature(identity.normalized_signature)
        if existing:
            return existing
        self._data[identity.id] = identity
        return identity

    def get_by_id(self, identity_id: UUID) -> BroadcastTrackIdentity | None:
        return self._data.get(identity_id)

    def get_by_signature(self, normalized_signature: str) -> BroadcastTrackIdentity | None:
        return next(
            (i for i in self._data.values() if i.normalized_signature == normalized_signature), None
        )

    def get_for_artist(self, broadcast_artist_id: UUID) -> list[BroadcastTrackIdentity]:
        return [i for i in self._data.values() if i.broadcast_artist_id == broadcast_artist_id]

    def get_pending_for_playlist(self, playlist_id: UUID) -> list[BroadcastTrackIdentity]:
        ids = self._playlist_identities.get(playlist_id, set())
        return [
            i for i in self._data.values() if i.id in ids and i.match_status == MatchStatus.PENDING
        ]

    def get_unembedded_for_playlist(self, playlist_id: UUID) -> list[BroadcastTrackIdentity]:
        ids = self._playlist_identities.get(playlist_id, set())
        return [i for i in self._data.values() if i.id in ids and i.embedding is None]

    def update_match_status(
        self,
        identity_id: UUID,
        status: MatchStatus,
        tier: MatchTier | None,
        reason_code: ReasonCode | None = None,
        reason_detail: str | None = None,
    ) -> None:
        identity = self._data.get(identity_id)
        if identity is None:
            return
        # Mirror Pg UPDATE semantics: unconditionally overwrite reason fields.
        self._data[identity_id] = replace(
            identity,
            match_status=status,
            match_tier=tier,
            reason_code=reason_code,
            reason_detail=reason_detail,
        )

    def release_to_review(self, identity_id: UUID, held_detail: str) -> None:
        identity = self._data.get(identity_id)
        if identity is None:
            return
        # Mirrors Pg: a song held because its name is rejected keeps the hold (phase 4.3 R-1);
        # any other goes back to review as LIBRARY_FILE_REMOVED (spec C2). Tier cleared.
        held = (
            identity.match_status == MatchStatus.NEEDS_REVIEW
            and identity.reason_code == ReasonCode.NAME_REJECTED
        )
        self._data[identity_id] = replace(
            identity,
            match_status=MatchStatus.NEEDS_REVIEW,
            match_tier=None,
            reason_code=ReasonCode.NAME_REJECTED if held else ReasonCode.LIBRARY_FILE_REMOVED,
            reason_detail=held_detail if held else None,
        )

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
        current = self._data.get(identity_id)
        if current is None or current.match_status != MatchStatus.PENDING:
            return False
        if rejected_file_ids_read is not None and set(current.rejected_file_ids) != set(
            rejected_file_ids_read
        ):
            return False
        if artist_status_read is not None and self._artists is not None:
            artist = self._artists.get_by_id(current.broadcast_artist_id)
            if artist is None or artist.match_status != artist_status_read:
                return False
        self.update_match_status(identity_id, status, tier, reason_code, reason_detail)
        return True

    def update_embedding(self, identity_id: UUID, embedding: list[float]) -> None:
        if identity := self._data.get(identity_id):
            identity.embedding = embedding

    def bulk_reject_by_artist(self, broadcast_artist_id: UUID) -> None:
        # Match Pg semantics: only PENDING rows are flipped, and we zero out
        # any stale reason_code/reason_detail in the process.
        # Pg also deletes the flipped songs' match rows (spec 2026-10-05 §4.2). This fake
        # holds no match rows; tests/integration/test_matching_recheck_pg.py pins that half.
        for identity_id, identity in list(self._data.items()):
            if (
                identity.broadcast_artist_id == broadcast_artist_id
                and identity.match_status == MatchStatus.PENDING
            ):
                self._data[identity_id] = replace(
                    identity,
                    match_status=MatchStatus.AUTO_REJECTED,
                    match_tier=MatchTier.UNCLASSIFIED,
                    reason_code=None,
                    reason_detail=None,
                )

    def bulk_defer_by_artist(self, broadcast_artist_id: UUID) -> int:
        from backend.services.matching_reasons import format_deferred_retry

        # Pg also deletes the flipped songs' match rows (spec 2026-10-05 §4.2). This fake
        # holds no match rows; tests/integration/test_matching_recheck_pg.py pins that half.

        changed = 0
        for identity_id, identity in list(self._data.items()):
            if (
                identity.broadcast_artist_id == broadcast_artist_id
                and identity.match_status == MatchStatus.PENDING
            ):
                self._data[identity_id] = replace(
                    identity,
                    match_status=MatchStatus.NEEDS_REVIEW,
                    match_tier=MatchTier.UNCLASSIFIED,
                    reason_code=ReasonCode.DEFERRED_RETRY,
                    reason_detail=format_deferred_retry(),
                )
                changed += 1
        return changed

    def reset_deferred_by_artist_ids(self, artist_ids: list[UUID]) -> int:
        if not artist_ids:
            return 0
        ids = set(artist_ids)
        reset = 0
        for identity_id, identity in list(self._data.items()):
            if (
                identity.broadcast_artist_id in ids
                and identity.match_status == MatchStatus.NEEDS_REVIEW
                and identity.reason_code == ReasonCode.DEFERRED_RETRY
            ):
                # match_tier = None matches the initial state of fresh PENDING
                # rows (see Pg impl).
                self._data[identity_id] = replace(
                    identity,
                    match_status=MatchStatus.PENDING,
                    match_tier=None,
                    reason_code=None,
                    reason_detail=None,
                )
                reset += 1
        return reset

    # --- Targeted re-check (spec 2026-10-05 §4.2) ----------------------------------------

    def rewind_undecided(self, artist_ids: Collection[UUID] | None) -> int:
        # Mirrors Pg: undecided songs under those artists, whatever the artist's own status,
        # go to PENDING with tier and reason cleared. The fake holds no match rows; Pg keeps
        # them. None means every artist; an empty collection means none. A song held for
        # review because its name is rejected (NEEDS_REVIEW / NAME_REJECTED, phase 4.3 R-1)
        # stays while its name is not matched; without the artists the fake cannot see the
        # name, so it keeps every held song.
        wanted = None if artist_ids is None else set(artist_ids)
        rewound = 0
        for identity_id, identity in list(self._data.items()):
            if identity.match_status not in _UNDECIDED:
                continue
            if wanted is not None and identity.broadcast_artist_id not in wanted:
                continue
            if self._held(identity):
                continue
            self._data[identity_id] = replace(
                identity,
                match_status=MatchStatus.PENDING,
                match_tier=None,
                reason_code=None,
                reason_detail=None,
            )
            rewound += 1
        return rewound

    def _held(self, identity: BroadcastTrackIdentity) -> bool:
        """Held for review because its name is rejected, and that name is not matched."""
        if (
            identity.match_status != MatchStatus.NEEDS_REVIEW
            or identity.reason_code != ReasonCode.NAME_REJECTED
        ):
            return False
        if self._artists is None:
            return True
        artist = self._artists.get_by_id(identity.broadcast_artist_id)
        # Tier 1 decides a matched name's held song (phase 4.3 R-1).
        return artist is None or artist.match_status not in NAME_MATCHED_STATUSES

    def rewind_mb_unavailable(self) -> int:
        # Mirrors Pg: every NEEDS_REVIEW / MB_UNAVAILABLE song (deferred by a MusicBrainz
        # outage), whatever its artist, goes to PENDING with tier and reason cleared (AUD-R028,
        # D16). DEFERRED_RETRY songs keep artist matching's own reset. No match rows here.
        rewound = 0
        for identity_id, identity in list(self._data.items()):
            if (
                identity.match_status == MatchStatus.NEEDS_REVIEW
                and identity.reason_code == ReasonCode.MB_UNAVAILABLE
            ):
                self._data[identity_id] = replace(
                    identity,
                    match_status=MatchStatus.PENDING,
                    match_tier=None,
                    reason_code=None,
                    reason_detail=None,
                )
                rewound += 1
        return rewound

    def playlist_ids_with_pending(self) -> set[UUID]:
        return {
            playlist_id
            for playlist_id, identity_ids in self._playlist_identities.items()
            if any(
                self._data[i].match_status == MatchStatus.PENDING
                for i in identity_ids
                if i in self._data
            )
        }
