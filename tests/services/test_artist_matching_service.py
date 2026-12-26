"""What outlives the old artist stage in its service module (artist model phase 4.3 PR 1, S8).

Phase 4.3 retired the old stage: its engine, strategies, thresholds and cascades went, with
their tests (AUD-R111 to AUD-R116). The stage always runs the linker, whose behaviour is
tests/services/test_linker_writes_evidence.py's and test_linker_always_on.py's. Left here: the
repos are frozen, a log name's reason lives on the dataclass, and the per-playlist reset of
names left ``DEFERRED_RETRY`` (D8 keeps it).
"""

from __future__ import annotations

import dataclasses
from uuid import uuid4

import pytest

from backend.domain.broadcast import BroadcastArtist
from backend.domain.enums import MatchStatus, ReasonCode
from backend.services.artist_matching_service import ArtistMatchingRepos
from backend.services.normalization import normalize_artist
from tests.fakes.artists import FakeArtistRepository
from tests.fakes.broadcast_artists import FakeBroadcastArtistRepository
from tests.linker_rig import fake_linker_inputs


def _pending_artist(
    name: str,
    broadcast_artist_repo: FakeBroadcastArtistRepository,
    playlist_id: object,
) -> BroadcastArtist:
    artist = BroadcastArtist(
        id=uuid4(),
        original_name=name,
        normalized_name=normalize_artist(name),
    )
    broadcast_artist_repo.upsert(artist)
    broadcast_artist_repo.register_playlist_artist(playlist_id, artist.id)  # type: ignore[arg-type]
    return artist


def test_artist_matching_repos_is_frozen() -> None:
    """`frozen=True` is load-bearing: AUD-040 exists precisely so this object
    is built once per task and never mutated afterwards. Guards against the
    `frozen=True` -> `frozen=False` mutant."""
    repos = ArtistMatchingRepos(
        broadcast_artist_repo=FakeBroadcastArtistRepository(),
        artist_repo=FakeArtistRepository(),
        linker=fake_linker_inputs(),
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        repos.artist_repo = FakeArtistRepository()  # type: ignore[misc]


def test_broadcast_artist_dataclass_carries_reason_code_after_update() -> None:
    """Reason state is on the dataclass, not in a sidecar. Tests assert via
    repo.get_by_id(...).reason_code, never via repo._reason_codes."""
    repo = FakeBroadcastArtistRepository()
    playlist_id = uuid4()
    artist = _pending_artist("ARTIST", repo, playlist_id)

    repo.update_match_status(
        artist.id,
        MatchStatus.NEEDS_REVIEW,
        reason_code=ReasonCode.LOW_CONFIDENCE,
        reason_detail="Score 55% — below confidence threshold",
    )

    stored = repo.get_by_id(artist.id)
    assert stored is not None
    assert stored.reason_code == ReasonCode.LOW_CONFIDENCE
    assert stored.reason_detail == "Score 55% — below confidence threshold"


def test_reset_deferred_by_ids_promotes_only_deferred_returns_count() -> None:
    """Caller passes the artist IDs (typically derived from the current
    playlist's artist set), not names. ID-keying makes scope explicit and
    avoids accidental cross-playlist mutation if the API is later misused."""
    from backend.services.matching_reasons import format_deferred_retry

    repo = FakeBroadcastArtistRepository()
    playlist_id = uuid4()

    deferred = _pending_artist("ARTIST A", repo, playlist_id)
    repo.update_match_status(
        deferred.id,
        MatchStatus.NEEDS_REVIEW,
        reason_code=ReasonCode.DEFERRED_RETRY,
        reason_detail=format_deferred_retry(),
    )
    auto_matched = _pending_artist("ARTIST B", repo, playlist_id)
    repo.update_match_status(auto_matched.id, MatchStatus.AUTO_MATCHED)
    other_review = _pending_artist("ARTIST C", repo, playlist_id)
    repo.update_match_status(
        other_review.id,
        MatchStatus.NEEDS_REVIEW,
        reason_code=ReasonCode.LOW_CONFIDENCE,
        reason_detail="Score 55%",
    )
    # Out-of-scope row: DEFERRED_RETRY but its ID is NOT passed in, so it
    # must remain DEFERRED_RETRY (proves scope is honored).
    out_of_scope = _pending_artist("ARTIST D", repo, playlist_id)
    repo.update_match_status(
        out_of_scope.id,
        MatchStatus.NEEDS_REVIEW,
        reason_code=ReasonCode.DEFERRED_RETRY,
        reason_detail=format_deferred_retry(),
    )

    rows_reset = repo.reset_deferred_by_ids([deferred.id, auto_matched.id, other_review.id])

    assert rows_reset == 1
    assert repo.get_by_id(deferred.id).match_status == MatchStatus.PENDING  # type: ignore[union-attr]
    assert repo.get_by_id(deferred.id).reason_code is None  # type: ignore[union-attr]
    assert repo.get_by_id(auto_matched.id).match_status == MatchStatus.AUTO_MATCHED  # type: ignore[union-attr]
    assert repo.get_by_id(other_review.id).match_status == MatchStatus.NEEDS_REVIEW  # type: ignore[union-attr]
    assert repo.get_by_id(out_of_scope.id).match_status == MatchStatus.NEEDS_REVIEW  # type: ignore[union-attr]
    assert repo.get_by_id(out_of_scope.id).reason_code == ReasonCode.DEFERRED_RETRY  # type: ignore[union-attr]


def test_reset_deferred_by_ids_empty_input_returns_zero() -> None:
    repo = FakeBroadcastArtistRepository()
    assert repo.reset_deferred_by_ids([]) == 0
