"""Step B searches every linked MBID (artist model phase 4.3 PR 2a, SPEC S1, S7; AUD-R028 D16,
AUD-R031, AUD-R100, AUD-R121).

Tier 1's Step B (the MusicBrainz recording search, tier ``musicbrainz_id_search``) searched only
the one link Tier 1 used. Now, when Steps A and C don't settle a song locally, it searches the
MBIDs of every ACTIVE link's merge group (``linked_groups``), in Tier 1's link order and, within
a group, the root first; each MBID once per song. The files of every hit are pooled, kept only
when they are the line's candidates (same-name, or reached by a link), and scored together.

- The first transient failure defers the whole song (needs_review / MB_UNAVAILABLE), and no
  later MBID is searched (AUD-R028 D16).
- In trial mode each (MBID, title) is searched once for both scoring chains (AUD-R100).
- The reach check (AUD-R031) keeps its one-MBID port: Step B runs when it is True for ANY
  linked MBID, and then searches them all; False for all, no search.

On the fakes; the MusicBrainz double here answers by MBID whatever the title.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest

from backend.domain.enums import LogNameLinkOrigin, MatchStatus, MatchTier, ReasonCode
from backend.services.matching_constants import SONG_NAME_LOOKUP_LIMIT
from tests.candidate_seed import AUTO, LATE_ID, LOW, T0, FakeCandidateWorld
from tests.fakes.mb_client import FakeMbClient

HOUR = timedelta(hours=1)
JT = "0a000000-0000-4000-8000-0000000000d1"
ONJ = "0a000000-0000-4000-8000-0000000000d2"
THIRD = "0a000000-0000-4000-8000-0000000000d3"
DEFERRED = (MatchStatus.NEEDS_REVIEW, ReasonCode.MB_UNAVAILABLE)


class _Mb(FakeMbClient):
    """Recording searches answered by MBID; the *fail_at* call (1-based) fails transiently."""

    def __init__(
        self, hits: dict[str, list[str]] | None = None, fail_at: int | None = None
    ) -> None:
        super().__init__()
        self._hits = hits or {}
        self._fail_at = fail_at
        self.searched: list[str] = []

    def search_recording(
        self, artist_mbid: str, title: str, limit: int = 10
    ) -> list[dict[str, Any]]:
        self.searched.append(artist_mbid)
        if len(self.searched) == self._fail_at:
            raise httpx.ConnectError("simulated transient failure")
        return [{"id": rec, "title": title} for rec in self._hits.get(artist_mbid, [])]


def _duet(world: FakeCandidateWorld, *mbids: str) -> tuple[UUID, UUID]:
    """JOHN & OLIVIA, matched, linked to one act per MBID (the first by hand, the rest
    automatic, strongest first), with one song, "Poison"."""
    name_id = world.name("JOHN & OLIVIA")
    for n, mbid in enumerate(mbids):
        origin = LogNameLinkOrigin.MANUAL if n == 0 else LogNameLinkOrigin.AUTOMATIC
        world.link(name_id, world.artist(f"act{n}", mbid), origin=origin, strength=100 - n)
    return name_id, world.song(name_id)


def test_every_linked_mbid_is_searched_in_link_order() -> None:
    """The same-name file carries a recording the second act's search finds. Before, only the
    first act was searched, and the song matched at Step C; now Step B finds it."""
    world = FakeCandidateWorld()
    mb = world.mb = _Mb(hits={ONJ: ["rec-1"]})
    _, song = _duet(world, JT, ONJ)
    found = world.file("John & Olivia", recording="rec-1")

    world.run()

    assert mb.searched == [JT, ONJ]
    assert (world.outcome(song), world.shown(song)) == (AUTO, found)
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_SEARCH


def test_a_weaker_newer_manual_link_is_searched_before_a_stronger_older_automatic_one() -> None:
    """contract.md:178-182 (SPEC S1, S7): Step B searches the linked MBIDs in Tier 1's link
    order, manual first, then the strongest, then the oldest. The automatic ONJ link is added
    first, at full strength (100) and an hour older; the manual JT link comes second, weaker
    (40) and newer. Manual still comes first: [JT, ONJ]. The order comes from the candidate
    port's ``linked_groups`` (the fake's, here), so this catches a Step B that re-sorts that
    order or reads the links itself by strength, age or insertion ([ONJ, JT]); the port's own
    order is pinned in tests/song_candidate_cases.py. The name has no file, so Steps A and C
    settle nothing and Step B runs (no reach port). Today only Tier 1's own link (JT) is
    searched ([JT]), so it fails before PR 2a."""
    world = FakeCandidateWorld()
    mb = world.mb = _Mb()
    name_id = world.name("JOHN & OLIVIA")
    world.song(name_id)
    world.link(name_id, world.artist("olivia", ONJ), strength=100, at=T0 - HOUR)
    world.link(name_id, world.artist("john", JT), origin=LogNameLinkOrigin.MANUAL, strength=40)

    world.run()

    assert mb.searched == [JT, ONJ]


def test_a_merged_groups_members_are_searched_root_first() -> None:
    world = FakeCandidateWorld()
    mb = world.mb = _Mb()
    name_id = world.name("PRINCE")
    world.song(name_id)
    root = world.artist("the artist", "0a000000-0000-4000-8000-0000000000b2")
    member = world.artist("prince", "0a000000-0000-4000-8000-0000000000b1")
    world.merge(member, into=root)
    world.link(name_id, member)

    world.run()

    assert mb.searched == [root.mbid, member.mbid]


def test_each_mbid_is_searched_once_per_song() -> None:
    """Two links into one merge group: the group's MBIDs are searched once each."""
    world = FakeCandidateWorld()
    mb = world.mb = _Mb()
    name_id = world.name("PRINCE")
    world.song(name_id)
    root = world.artist("the artist", "0a000000-0000-4000-8000-0000000000b2")
    member = world.artist("prince", "0a000000-0000-4000-8000-0000000000b1")
    world.merge(member, into=root)
    world.link(name_id, root, origin=LogNameLinkOrigin.MANUAL)
    world.link(name_id, member)

    world.run()

    assert mb.searched == [root.mbid, member.mbid]


def test_a_hit_outside_the_candidate_set_is_never_a_candidate() -> None:
    """Guard (holds today): a recording MBID alone admits no file: the hit's file is under
    another name and no link reaches it, so the song is decided by its own (weak) same-name
    file."""
    world = FakeCandidateWorld()
    world.mb = _Mb(hits={JT: ["rec-1"]})
    _, song = _duet(world, JT, ONJ)
    world.file("Somebody Else", recording="rec-1")
    mine = world.file("John & Olivia", "Poison Ivy")

    world.run()

    assert (world.outcome(song), world.shown(song)) == (LOW, mine)


def test_step_b_still_runs_when_the_link_only_best_is_under_80() -> None:
    """Only a link-only Step A best at 80 or more is decided locally (S1). Here Step A's best is
    a link-only "Poison Ivy" (75), tagged with the first act's MBID, so Step B still runs, and
    its hit, a same-name "Poison" (100), is the match, at the search tier. Had Step B been
    skipped, Step C would have matched that file by name, at ``local_file_fuzzy``, with no
    search. Today the link-only file is dropped by name and only the first act is searched, so
    it is the search list (S7) that fails before PR 2a."""
    world = FakeCandidateWorld()
    mb = world.mb = _Mb(hits={JT: ["rec-1"]})
    _, song = _duet(world, JT, ONJ)
    world.file("Somebody Else", "Poison Ivy", mbid=JT)
    found = world.file("John & Olivia", recording="rec-1")

    world.run()

    assert mb.searched == [JT, ONJ]
    assert (world.outcome(song), world.shown(song)) == (AUTO, found)
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_SEARCH


def test_a_failure_defers_the_whole_song_and_stops_the_searches() -> None:
    """The second act's search fails: the song is deferred whole, though Step C would have
    matched its same-name file, and the third act is never searched."""
    world = FakeCandidateWorld()
    mb = world.mb = _Mb(fail_at=2)
    _, song = _duet(world, JT, ONJ, THIRD)
    world.file("John & Olivia")

    world.run()

    assert mb.searched == [JT, ONJ]
    assert world.outcome(song) == DEFERRED


def test_trial_mode_searches_each_mbid_once_for_both_chains() -> None:
    world = FakeCandidateWorld(trial=True)
    mb = world.mb = _Mb()
    _duet(world, JT, ONJ)

    world.run()

    assert mb.searched == [JT, ONJ]


def test_the_reach_check_searches_when_any_linked_mbid_leaves_a_file_out() -> None:
    """The only same-name file with a recording MBID is tagged with the first act's MBID (so
    for that MBID the search could add nothing), but not the second's: Step B runs, and
    searches both."""
    world = FakeCandidateWorld(reach=True)
    mb = world.mb = _Mb()
    _duet(world, JT, ONJ)
    world.file("John & Olivia", "Poison Ivy", mbid=JT, recording="rec-9")

    world.run()

    assert mb.searched == [JT, ONJ]


def test_the_reach_check_skips_the_search_when_no_file_could_be_added() -> None:
    """Guard (holds today): no same-name file carries a recording MBID, so no search for any
    linked MBID."""
    world = FakeCandidateWorld(reach=True)
    mb = world.mb = _Mb()
    _duet(world, JT, ONJ)
    world.file("John & Olivia", "Poison Ivy")

    world.run()

    assert mb.searched == []


def test_the_hits_of_every_linked_mbid_are_scored_together() -> None:
    """Step B pools every linked MBID's recording hits and scores them as one list
    (contract.md:266-270, SPEC S7): the first act's search finds a same-name "Poisons" (92.3),
    the second's a same-name "Poison Ivy" (75), and together "Poisons" leads by 17.3, so it
    auto-matches at the search tier. Scored apart, each hit stands alone (no competitor under
    95), so the search result is low confidence and keeps that over Step C's equal score. Today
    only the first act is searched, so it fails before PR 2a."""
    world = FakeCandidateWorld()
    world.mb = _Mb(hits={JT: ["rec-1"], ONJ: ["rec-2"]})
    _, song = _duet(world, JT, ONJ)
    found = world.file("John & Olivia", "Poisons", recording="rec-1")
    world.file("John & Olivia", "Poison Ivy", recording="rec-2")

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, found)
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_SEARCH


@pytest.mark.slow
def test_a_same_name_hit_past_the_name_lookup_cap_is_still_a_candidate() -> None:
    """Guard (holds today): Step B's filter is the uncapped same-name test, never the capped
    same-name part of the candidate read (contract.md:271-273). The name has
    ``SONG_NAME_LOOKUP_LIMIT`` other same-name files, and the search's hit sorts past them by
    id, so a capped filter would drop it and leave the "Venom" files (18.2, hidden); the hit
    (100) auto-matches at the search tier."""
    world = FakeCandidateWorld()
    world.mb = _Mb(hits={JT: ["rec-1"]})
    _, song = _duet(world, JT)
    for _ in range(SONG_NAME_LOOKUP_LIMIT):
        world.file("John & Olivia", "Venom")
    target = world.file("John & Olivia", recording="rec-1", file_id=LATE_ID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, target)
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_SEARCH
