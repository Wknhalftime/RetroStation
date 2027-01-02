"""Which of a log name's songs change when one of its performers is unlinked or replaced (artist
model phase 5 PR 2, SPEC S5, E2; AUD-R128, extending AUD-R037).

``plan_link_change`` is the one rule the off-air preview and both actions ask. A song stays as it
is when it was decided by hand, when it was matched automatically to a file under the log name's
own spelling, or when it was matched automatically to a file whose performance credits an artist
the name still links to after the change. Merges are followed on both sides. Every other song
changes: back to review, its matches deleted.

An artist is its catalog id; one that only an MBID names, with no catalog artist holding it, is
``mbid:<the MBID>``, as Credit picks name it. ``linked`` is what the name links to after the
change, so Replace's new artist is in it and the artist unlinked is not.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from uuid import uuid4

import pytest

from backend.domain.artist_cascade import CascadeLine, plan_cascade
from backend.domain.enums import CascadeAction, MatchStatus
from backend.domain.link_change import LinkChangeCounts, LinkChangeLine, plan_link_change

NELLY = "artist-nelly"
EDGE = "artist-edge"
NO_MERGES: Mapping[str, str] = {}

BY_HAND = [MatchStatus.MANUAL_MATCHED, MatchStatus.MANUAL_REJECTED]
NOT_MATCHED = [MatchStatus.PENDING, MatchStatus.NEEDS_REVIEW, MatchStatus.AUTO_REJECTED]


def _line(
    status: MatchStatus = MatchStatus.AUTO_MATCHED,
    *,
    same_name: bool = False,
    credited: Iterable[str] = (),
    plays: int = 1,
) -> LinkChangeLine:
    return LinkChangeLine(
        identity_id=uuid4(),
        status=status,
        same_name=same_name,
        plays=plays,
        credited=frozenset(credited),
    )


def _stays(
    line: LinkChangeLine, linked: Iterable[str], primary_of: Mapping[str, str] = NO_MERGES
) -> bool:
    plan = plan_link_change([line], frozenset(linked), primary_of)
    assert {*plan.kept, *plan.changed} == {line}
    assert len(plan.kept) + len(plan.changed) == 1
    return bool(plan.kept)


# --- each rule alone -----------------------------------------------------------------------------


@pytest.mark.parametrize("status", BY_HAND)
def test_a_song_decided_by_hand_stays(status: MatchStatus) -> None:
    assert _stays(_line(status), linked=[])


def test_a_song_matched_to_a_file_under_the_names_own_spelling_stays() -> None:
    assert _stays(_line(same_name=True), linked=[])


def test_a_song_whose_file_is_credited_to_a_performer_still_linked_stays() -> None:
    assert _stays(_line(credited=[NELLY]), linked=[NELLY])


def test_one_credit_in_common_is_enough() -> None:
    assert _stays(_line(credited=[EDGE, NELLY]), linked=[NELLY, "artist-other"])


@pytest.mark.parametrize("credited", [[EDGE], []], ids=["another-artist", "nobody"])
def test_any_other_matched_song_changes(credited: list[str]) -> None:
    assert not _stays(_line(credited=credited), linked=[NELLY])


@pytest.mark.parametrize("status", NOT_MATCHED)
def test_a_song_not_matched_changes_whatever_file_it_holds(status: MatchStatus) -> None:
    """The file is a suggestion, not a match: neither its spelling nor its credit keeps it."""
    assert not _stays(_line(status, same_name=True, credited=[NELLY]), linked=[NELLY])


# --- merges, and credits with only an MBID -------------------------------------------------------


def test_a_credit_to_an_artist_merged_into_a_linked_one_keeps_the_song() -> None:
    merges = {"artist-old-nelly": NELLY}

    assert _stays(_line(credited=["artist-old-nelly"]), linked=[NELLY], primary_of=merges)


def test_a_link_to_an_artist_merged_into_the_credited_one_keeps_the_song() -> None:
    merges = {"artist-old-nelly": NELLY}

    assert _stays(_line(credited=[NELLY]), linked=["artist-old-nelly"], primary_of=merges)


def test_two_artists_merged_into_the_same_one_are_one_artist() -> None:
    merges = {"artist-old-nelly": NELLY, "artist-nelly-2": NELLY}

    assert _stays(
        _line(credited=["artist-nelly-2"]), linked=["artist-old-nelly"], primary_of=merges
    )


def test_a_merge_with_neither_side_keeps_nothing() -> None:
    merges = {"artist-old-nelly": NELLY}

    assert not _stays(_line(credited=["artist-old-nelly"]), linked=[EDGE], primary_of=merges)


def test_a_credit_with_only_an_mbid_counts_by_it() -> None:
    line = _line(credited=["mbid:aaaa"])

    assert _stays(line, linked=["mbid:aaaa"])
    assert not _stays(line, linked=["mbid:bbbb"])


# --- the change ----------------------------------------------------------------------------------


def test_replace_counts_its_new_artist_and_unlink_has_none() -> None:
    """The same song: Replace links the artist its file credits, Unlink links nobody new."""
    line = _line(credited=["artist-new"])

    assert _stays(line, linked=["artist-new"])
    assert not _stays(line, linked=[])


def test_with_no_link_left_exactly_the_songs_unmatch_changes_change() -> None:
    """E2, over every status, with and without a same-name file."""
    lines = [
        _line(status, same_name=same_name, credited=[NELLY])
        for status in MatchStatus
        for same_name in (False, True)
    ]
    unmatch = plan_cascade(
        CascadeAction.UNMATCH,
        [CascadeLine(line.identity_id, line.status, line.same_name, line.plays) for line in lines],
    )

    plan = plan_link_change(lines, frozenset(), NO_MERGES)

    assert [line.identity_id for line in plan.changed] == [x.identity_id for x in unmatch.changed]
    assert [line.identity_id for line in plan.kept] == [x.identity_id for x in unmatch.kept]


def test_the_counts_are_of_songs_on_air_each_counted_once() -> None:
    """A song kept for two reasons counts under the first: by hand, own spelling, credit."""
    lines = [
        _line(credited=[EDGE], plays=3),
        _line(credited=[], plays=4),
        _line(MatchStatus.NEEDS_REVIEW, plays=100),
        _line(MatchStatus.PENDING, plays=100),
        _line(MatchStatus.AUTO_REJECTED, plays=100),
        _line(MatchStatus.MANUAL_REJECTED, plays=100),
        _line(MatchStatus.MANUAL_MATCHED, same_name=True, credited=[NELLY], plays=100),
        _line(same_name=True, credited=[NELLY], plays=100),
        _line(same_name=True, plays=100),
        _line(credited=[NELLY], plays=100),
        _line(credited=[NELLY], plays=100),
        _line(credited=[NELLY, EDGE], plays=100),
    ]

    counts = plan_link_change(lines, frozenset({NELLY}), NO_MERGES).counts()

    assert counts == LinkChangeCounts(
        off_air_lines=2, off_air_plays=7, kept_manual=1, kept_same_name=2, kept_credited=3
    )


def test_a_name_with_no_songs_changes_nothing() -> None:
    plan = plan_link_change([], frozenset({NELLY}), NO_MERGES)

    assert (plan.kept, plan.changed) == ((), ())
    assert plan.counts() == LinkChangeCounts(0, 0, 0, 0, 0)
