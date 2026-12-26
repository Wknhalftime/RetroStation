"""Acceptance: a rejected name's song is held for review, and the hold is sticky (artist model
phase 4.3 R-1; AUD-R120; Lance 2026-12-24: "Hold for review", then "Do the recommended").

- ``hold_name_rejected``: while a song's log name is auto_rejected or manual_rejected, a result
  the run would auto-match becomes needs_review / NAME_REJECTED, keeping its file, tier and
  score. Every other result, and any result under a name that is not rejected, is kept.
- The re-check (``rewind_wave``, as both scopes run it) leaves a held song in review while its
  name is not matched, whatever else it rewinds; once the name is auto_matched or
  manual_matched, the held song goes back to pending like any undecided song, for Tier 1.
- The name itself is not held: an auto_rejected name still rewinds to pending, and a
  manual_rejected name is never rewound.
- Deleting a held song's missing file (Library › Missing Files, or the after-scan purge) keeps
  it held, without its file, and the re-check keeps it so (Lance 2026-12-24: "Keep the hold
  (Recommended)").
- scripts/dry_run_title_scoring.py says a held song whose name is not matched changes only when
  the name is matched (unless Lance decides it first), not at the next re-check, and it holds
  each song by its name's status as Re-run Matching leaves it: an auto_rejected name back to
  pending, a manual_rejected one kept, a held song's as matched.

The run itself (trial mode and today's chain alone) is in test_title_trial_mode.py; the same
on PostgreSQL, through the tasks, in test_name_rejected_hold_pg.py.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import ModuleType
from uuid import UUID, uuid4

import pytest

from backend.domain.broadcast import BroadcastArtist, BroadcastTrackIdentity
from backend.domain.enums import MatchStatus, MatchTier, ReasonCode
from backend.domain.library import MissingFileSelection
from backend.domain.matching import Match
from backend.services.identity_matching_service import IdentityMatchResult, hold_name_rejected
from backend.services.matching_reasons import format_name_rejected
from backend.services.matching_recheck_service import rewind_wave
from backend.services.missing_file_reconciliation_service import (
    delete_missing_files,
    purge_unmatched_missing,
)
from tests.fakes.broadcast_artists import FakeBroadcastArtistRepository
from tests.fakes.broadcast_track_identities import FakeBroadcastTrackIdentityRepository
from tests.services.missing_file_helpers import add_file, add_work, fake_repos

REJECTED = [MatchStatus.AUTO_REJECTED, MatchStatus.MANUAL_REJECTED]
NOT_REJECTED = [s for s in MatchStatus if s not in REJECTED]
MATCHED = [MatchStatus.AUTO_MATCHED, MatchStatus.MANUAL_MATCHED]
NOT_MATCHED = [
    MatchStatus.AUTO_REJECTED,
    MatchStatus.MANUAL_REJECTED,
    MatchStatus.PENDING,
    MatchStatus.NEEDS_REVIEW,
]
HELD_DETAIL = "Score 100% — artist name rejected, held for your review"
_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"

# --- hold_name_rejected ---------------------------------------------------------------------


def _result(status: MatchStatus, reason: ReasonCode | None = None) -> IdentityMatchResult:
    return IdentityMatchResult(
        status=status,
        tier=MatchTier.LOCAL_FILE_FUZZY,
        confidence_score=100.0,
        library_file_id=UUID("00000000-0000-0000-0000-0000000000f1"),
        work_id="work-1",
        reason_code=reason,
        reason_detail=None if reason is None else "the scorer's own words",
    )


@pytest.mark.parametrize("name_status", REJECTED)
def test_an_auto_match_under_a_rejected_name_is_held_with_its_file(
    name_status: MatchStatus,
) -> None:
    held = hold_name_rejected(_result(MatchStatus.AUTO_MATCHED), name_status)

    assert held == IdentityMatchResult(
        status=MatchStatus.NEEDS_REVIEW,
        tier=MatchTier.LOCAL_FILE_FUZZY,
        confidence_score=100.0,
        library_file_id=UUID("00000000-0000-0000-0000-0000000000f1"),
        work_id="work-1",
        reason_code=ReasonCode.NAME_REJECTED,
        reason_detail=HELD_DETAIL,
    )


@pytest.mark.parametrize("name_status", NOT_REJECTED)
def test_an_auto_match_under_any_other_name_is_kept(name_status: MatchStatus) -> None:
    result = _result(MatchStatus.AUTO_MATCHED)

    assert hold_name_rejected(result, name_status) == result


@pytest.mark.parametrize("name_status", list(MatchStatus))
@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (MatchStatus.NEEDS_REVIEW, ReasonCode.LOW_CONFIDENCE),
        (MatchStatus.NEEDS_REVIEW, ReasonCode.TITLE_SCORES_DISAGREE),
        (MatchStatus.AUTO_REJECTED, ReasonCode.LOW_CONFIDENCE),
        (MatchStatus.AUTO_REJECTED, ReasonCode.NO_CANDIDATES),
    ],
)
def test_a_result_that_is_not_an_auto_match_is_kept(
    name_status: MatchStatus, status: MatchStatus, reason: ReasonCode
) -> None:
    result = _result(status, reason)

    assert hold_name_rejected(result, name_status) == result


@pytest.mark.parametrize(
    ("score", "words"),
    [
        (100.0, HELD_DETAIL),
        (88.0, "Score 88% — artist name rejected, held for your review"),
        (88.5, "Score 89% — artist name rejected, held for your review"),
    ],
)
def test_the_held_songs_detail_names_its_score_and_why(score: float, words: str) -> None:
    assert format_name_rejected(score) == words


# --- the re-check ---------------------------------------------------------------------------


class _Log:
    """One log name and its songs, in the fakes the re-check rewinds (the songs' fake given
    the names, so it sees each song's name, as Pg does)."""

    def __init__(self, name_status: MatchStatus, *, with_names: bool = True) -> None:
        self.artists = FakeBroadcastArtistRepository()
        self.songs = FakeBroadcastTrackIdentityRepository(self.artists if with_names else None)
        self.name = self.artists.upsert(
            BroadcastArtist(
                id=uuid4(),
                original_name="GONE BAND",
                normalized_name="gone band",
                match_status=name_status,
            )
        )

    def song(
        self,
        title: str,
        status: MatchStatus,
        reason: ReasonCode | None,
        detail: str | None = None,
    ) -> UUID:
        song = self.songs.upsert(
            BroadcastTrackIdentity(
                id=uuid4(),
                broadcast_artist_id=self.name.id,
                original_title=title,
                normalized_title=title.lower(),
                normalized_signature=f"gone band:{title.lower()}",
                match_status=status,
                match_tier=None if status == MatchStatus.PENDING else MatchTier.LOCAL_FILE_FUZZY,
                reason_code=reason,
                reason_detail=detail,
            )
        )
        return song.id

    def held(self) -> UUID:
        return self.song(
            "First Light", MatchStatus.NEEDS_REVIEW, ReasonCode.NAME_REJECTED, HELD_DETAIL
        )

    def state(self, song_id: UUID) -> tuple[MatchStatus, ReasonCode | None, str | None]:
        song = self.songs.get_by_id(song_id)
        assert song is not None
        return song.match_status, song.reason_code, song.reason_detail

    def name_status(self) -> MatchStatus:
        name = self.artists.get_by_id(self.name.id)
        assert name is not None
        return name.match_status


_SCOPES = {"all": None, "changed": {"gone band"}}


@pytest.mark.parametrize("scope", list(_SCOPES))
@pytest.mark.parametrize("name_status", NOT_MATCHED)
def test_a_re_check_leaves_a_held_song_in_review_while_its_name_is_not_matched(
    name_status: MatchStatus, scope: str
) -> None:
    """Ruling (1): the held song keeps its status, reason and detail through the re-check, while
    the name's other undecided songs go back to pending as before: one in review for another
    reason, one in review with no reason at all, and one Reject Artist rejected (it keeps the
    NAME_REJECTED reason, but it is no longer in review, so it is not held)."""
    log = _Log(name_status)
    held = log.held()
    other_review = log.song("Second Wind", MatchStatus.NEEDS_REVIEW, ReasonCode.LOW_CONFIDENCE)
    no_reason = log.song("Third Rail", MatchStatus.NEEDS_REVIEW, None)
    rejected = log.song(
        "Fourth Wall", MatchStatus.AUTO_REJECTED, ReasonCode.NAME_REJECTED, HELD_DETAIL
    )

    counts = rewind_wave(_SCOPES[scope], log.artists, log.songs)

    assert log.state(held) == (MatchStatus.NEEDS_REVIEW, ReasonCode.NAME_REJECTED, HELD_DETAIL)
    for song in (other_review, no_reason, rejected):
        assert log.state(song) == (MatchStatus.PENDING, None, None)
    assert counts.songs == 3


@pytest.mark.parametrize(
    ("name_status", "after"),
    [
        (MatchStatus.AUTO_REJECTED, MatchStatus.PENDING),
        (MatchStatus.NEEDS_REVIEW, MatchStatus.PENDING),
        (MatchStatus.MANUAL_REJECTED, MatchStatus.MANUAL_REJECTED),
        (MatchStatus.PENDING, MatchStatus.PENDING),
    ],
)
def test_the_name_itself_is_not_held(name_status: MatchStatus, after: MatchStatus) -> None:
    """The name rewinds as before: auto_rejected and in review go to pending, manual_rejected
    never rewinds. Its held song stays in review either way."""
    log = _Log(name_status)
    held = log.held()

    rewind_wave(None, log.artists, log.songs)

    assert log.name_status() == after
    assert log.state(held)[:2] == (MatchStatus.NEEDS_REVIEW, ReasonCode.NAME_REJECTED)


@pytest.mark.parametrize("scope", list(_SCOPES))
@pytest.mark.parametrize("name_status", MATCHED)
def test_once_its_name_is_matched_a_held_song_goes_back_to_song_matching(
    name_status: MatchStatus, scope: str
) -> None:
    """Ruling (1): the name was linked or matched by hand after the hold, so the re-check
    rewinds the held song as any undecided song, for Tier 1 to decide."""
    log = _Log(MatchStatus.AUTO_REJECTED)
    held = log.held()
    log.artists.update_match_status(log.name.id, name_status)

    counts = rewind_wave(_SCOPES[scope], log.artists, log.songs)

    assert log.state(held) == (MatchStatus.PENDING, None, None)
    song = log.songs.get_by_id(held)
    assert song is not None
    assert song.match_tier is None
    assert counts.songs == 1


def test_a_re_check_held_twice_is_still_held() -> None:
    log = _Log(MatchStatus.AUTO_REJECTED)
    held = log.held()

    rewind_wave(None, log.artists, log.songs)
    rewind_wave(None, log.artists, log.songs)

    assert log.state(held) == (MatchStatus.NEEDS_REVIEW, ReasonCode.NAME_REJECTED, HELD_DETAIL)


def test_a_wave_without_the_name_leaves_everything() -> None:
    log = _Log(MatchStatus.AUTO_REJECTED)
    held = log.held()
    other = log.song("Second Wind", MatchStatus.NEEDS_REVIEW, ReasonCode.LOW_CONFIDENCE)

    counts = rewind_wave({"another band"}, log.artists, log.songs)

    assert log.state(held)[0] == MatchStatus.NEEDS_REVIEW
    assert log.state(other)[0] == MatchStatus.NEEDS_REVIEW
    assert (counts.artists, counts.songs) == (0, 0)


def test_the_songs_fake_without_the_names_keeps_every_held_song() -> None:
    """The fake built without the names cannot see a song's name, so it keeps a held song
    whatever the name's status; it still rewinds the rest."""
    log = _Log(MatchStatus.AUTO_MATCHED, with_names=False)
    held = log.held()
    other = log.song("Second Wind", MatchStatus.NEEDS_REVIEW, ReasonCode.LOW_CONFIDENCE)

    rewound = log.songs.rewind_undecided(None)

    assert log.state(held)[0] == MatchStatus.NEEDS_REVIEW
    assert log.state(other)[0] == MatchStatus.PENDING
    assert rewound == 1


# --- deleting a held song's missing file ----------------------------------------------------

FILE_REMOVED_DETAIL = "File removed — artist name rejected, held for your review"
# The two deletes of a missing file: the Missing Files page's, and the after-scan purge's
# (library.purge_missing = after_scan), which goes through the same release.
DELETES = ["missing_files", "after_scan_purge"]


def _delete_the_file_of(log: _Log, *song_ids: UUID, how: str = "missing_files") -> int:
    """Delete one missing file each of *song_ids* is matched to, *how* one of DELETES; how many
    matches it released. The file is under /m, which is not on disk."""
    repos = fake_repos()
    add_work(repos)
    gone = add_file(repos, "/m/first-light.flac", missing=True)
    for song_id in song_ids:
        repos.matches.create(
            Match(
                id=uuid4(),
                confidence_score=100.0,
                match_tier=MatchTier.LOCAL_FILE_FUZZY,
                identity_id=song_id,
                library_file_id=gone.id,
            )
        )
    if how == "after_scan_purge":
        return purge_unmatched_missing("/m", repos, log.songs).matches_released
    selection = MissingFileSelection(ids=(gone.id,))
    return delete_missing_files(selection, repos, log.songs).matches_released


@pytest.mark.parametrize("how", DELETES)
@pytest.mark.parametrize("name_status", list(MatchStatus))
def test_deleting_a_held_songs_missing_file_keeps_it_held(
    name_status: MatchStatus, how: str
) -> None:
    """Ruling 3a (Lance 2026-12-24: "Keep the hold (Recommended)"): the delete decides nothing
    about the song, so a held song stays needs_review / NAME_REJECTED, its tier cleared and its
    detail saying the file went, whatever its name is now. Every other song the delete leaves
    with no match goes back to review as LIBRARY_FILE_REMOVED, as before (spec C2): one in review
    for another reason, an auto-match, and one Reject Artist rejected (its reason kept, but no
    longer in review, so not held)."""
    log = _Log(name_status)
    held = log.held()
    other = log.song("Second Wind", MatchStatus.NEEDS_REVIEW, ReasonCode.LOW_CONFIDENCE, "60%")
    matched = log.song("Third Rail", MatchStatus.AUTO_MATCHED, None)
    rejected = log.song(
        "Fourth Wall", MatchStatus.AUTO_REJECTED, ReasonCode.NAME_REJECTED, HELD_DETAIL
    )

    released = _delete_the_file_of(log, held, other, matched, rejected, how=how)

    assert released == 4
    assert log.state(held) == (
        MatchStatus.NEEDS_REVIEW,
        ReasonCode.NAME_REJECTED,
        FILE_REMOVED_DETAIL,
    )
    for song_id in (other, matched, rejected):
        assert log.state(song_id) == (
            MatchStatus.NEEDS_REVIEW,
            ReasonCode.LIBRARY_FILE_REMOVED,
            None,
        )
    for song_id in (held, other, matched, rejected):
        song = log.songs.get_by_id(song_id)
        assert song is not None
        assert song.match_tier is None


@pytest.mark.parametrize("name_status", NOT_MATCHED)
def test_a_re_check_keeps_a_held_song_held_after_its_file_is_deleted(
    name_status: MatchStatus,
) -> None:
    """The kept hold is the sticky hold: Re-run Matching leaves the fileless held song in review
    while its name is not matched, and rewinds the songs the delete sent back to review."""
    log = _Log(name_status)
    held = log.held()
    other = log.song("Second Wind", MatchStatus.AUTO_MATCHED, None)
    _delete_the_file_of(log, held, other)

    rewind_wave(None, log.artists, log.songs)

    assert log.state(held) == (
        MatchStatus.NEEDS_REVIEW,
        ReasonCode.NAME_REJECTED,
        FILE_REMOVED_DETAIL,
    )
    assert log.state(other) == (MatchStatus.PENDING, None, None)


# --- the dry run's take-effect column -------------------------------------------------------


def _dry_run() -> ModuleType:
    if str(_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(_SCRIPTS))
    return importlib.import_module("dry_run_title_scoring")


@pytest.mark.parametrize(
    ("song_status", "reason", "name_status", "when"),
    [
        # Held, its name not matched: no re-check rewinds it.
        *[
            (MatchStatus.NEEDS_REVIEW, ReasonCode.NAME_REJECTED, s, "when the name is matched")
            for s in NOT_MATCHED
        ],
        # Held, its name matched since: the next re-check rewinds it.
        *[
            (MatchStatus.NEEDS_REVIEW, ReasonCode.NAME_REJECTED, s, "next re-check")
            for s in MATCHED
        ],
        # Not held: in review for another reason, or with none, or rejected with the reason kept.
        (MatchStatus.NEEDS_REVIEW, ReasonCode.LOW_CONFIDENCE, MatchStatus.PENDING, "next re-check"),
        (MatchStatus.NEEDS_REVIEW, None, MatchStatus.AUTO_REJECTED, "next re-check"),
        (
            MatchStatus.AUTO_REJECTED,
            ReasonCode.NAME_REJECTED,
            MatchStatus.MANUAL_REJECTED,
            "next re-check",
        ),
        (MatchStatus.AUTO_MATCHED, None, MatchStatus.AUTO_REJECTED, "never"),
    ],
)
def test_the_dry_run_says_when_a_held_song_would_change(
    song_status: MatchStatus,
    reason: ReasonCode | None,
    name_status: MatchStatus,
    when: str,
) -> None:
    """changed_songs.csv's take-effect column: a held song whose name is not matched changes only
    when the name is matched or Lance decides it, not at the next re-check (HOLD-02)."""
    dry_run = _dry_run()
    log = _Log(name_status)
    song = log.songs.get_by_id(log.song("First Light", song_status, reason))
    assert song is not None
    result = _result(MatchStatus.AUTO_MATCHED)

    label = dry_run.takes_effect(dry_run.SongResults(song, log.name, result, result, result))

    assert label.startswith(when)


@pytest.mark.parametrize(
    ("song_status", "reason", "name_status", "decided_under"),
    [
        # Held: decided again only once its name is matched, whatever the name is now.
        *[
            (MatchStatus.NEEDS_REVIEW, ReasonCode.NAME_REJECTED, s, MatchStatus.AUTO_MATCHED)
            for s in [*NOT_MATCHED, *MATCHED]
        ],
        # Any other song, pending, matched by hand (scored as if pending) or undecided:
        # Re-run Matching rewinds an auto_rejected name to pending first ...
        *[
            (s, r, MatchStatus.AUTO_REJECTED, MatchStatus.PENDING)
            for s, r in (
                (MatchStatus.PENDING, None),
                (MatchStatus.MANUAL_MATCHED, None),
                (MatchStatus.NEEDS_REVIEW, ReasonCode.LOW_CONFIDENCE),
                (MatchStatus.NEEDS_REVIEW, None),
                (MatchStatus.AUTO_REJECTED, ReasonCode.NAME_REJECTED),
                (MatchStatus.MANUAL_REJECTED, None),
            )
        ],
        # ... and never rewinds a manual_rejected one. Any other name holds no song either way,
        # so it is returned as it is (a needs_review one is rewound to pending too, which the
        # hold does not tell apart).
        *[
            (s, r, n, n)
            for s, r in (
                (MatchStatus.PENDING, None),
                (MatchStatus.MANUAL_MATCHED, None),
                (MatchStatus.NEEDS_REVIEW, ReasonCode.LOW_CONFIDENCE),
            )
            for n in (
                MatchStatus.MANUAL_REJECTED,
                MatchStatus.PENDING,
                MatchStatus.NEEDS_REVIEW,
                *MATCHED,
            )
        ],
    ],
)
def test_the_dry_run_holds_a_song_by_its_name_as_re_run_matching_leaves_it(
    song_status: MatchStatus,
    reason: ReasonCode | None,
    name_status: MatchStatus,
    decided_under: MatchStatus,
) -> None:
    """The name status the dry run holds today's and trial mode's results by (coordinator
    review 2, item 2; decision 0, 2026-12-24: "not held"): as Re-run Matching leaves the name,
    as far as the hold can tell. Nothing writes auto_rejected to a name since 4.3, so a rewound
    one stays unrejected, while a manual_rejected one is never rewound. A held song is decided
    again only once its name is matched."""
    dry_run = _dry_run()
    log = _Log(name_status)
    song = log.songs.get_by_id(log.song("First Light", song_status, reason))
    assert song is not None

    assert dry_run.name_status_when_decided(song, log.name) == decided_under
