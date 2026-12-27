"""A rejection rules out the whole work, through links too (artist model phase 4.3 PR 2a, SPEC
S1, D15; M26; AUD-R022 D3, AUD-R040, AUD-R121).

AUD-R022 D3 stands: a file Lance rejected for a line is never its candidate again, nor is any
file of the same work. Under the one song-candidate rule the candidates reach past the name's
spelling, so the rule must too: a copy of the rejected work that only a link reaches is ruled
out, and so is a same-name copy of a link-only file Lance rejected. A file of another work stays
a candidate; because the line has a rejection on record, it can't auto-match when only a link
reaches it (D15(b), Lance 2026-12-27: "Ask me first (Recommended)").
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.domain.enums import MatchStatus, ReasonCode
from tests.candidate_seed import AUTO, NO_LOCAL, CandidateWorld, FakeCandidateWorld

PRINCE_MBID = "0a000000-0000-4000-8000-0000000000b1"


@pytest.fixture(params=["fake", pytest.param("pg", marks=pytest.mark.integration)])
def world(request: pytest.FixtureRequest) -> Iterator[CandidateWorld]:
    """The world on the fakes, or on PostgreSQL (SPEC S1: one cases file, both backends)."""
    if request.param == "fake":
        yield FakeCandidateWorld()
        return
    from tests.candidate_seed_pg import PgCandidateWorld

    url = request.getfixturevalue("migrated_db")
    with psycopg.connect(url, row_factory=dict_row, autocommit=True) as conn:
        yield PgCandidateWorld(conn)


def _prince(world: CandidateWorld) -> UUID:
    name_id = world.name("PRINCE")
    world.link(name_id, world.artist("prince", PRINCE_MBID))
    return name_id


def test_a_link_only_copy_of_the_rejected_work_is_ruled_out(world: CandidateWorld) -> None:
    """Guard (holds today): today the name filter drops the link-only copy. Lance rejected the
    same-name file of work W; the link reaches another copy of W, under another spelling. It is
    no candidate: nothing is left, Tier 1's empty result (NO_LOCAL_FILES: the name is matched)."""
    name_id = _prince(world)
    rejected = world.file("Prince", work="work-w")
    world.file("Prince & The Revolution", mbid=PRINCE_MBID, work="work-w")
    song = world.song(name_id, rejected=(rejected,))

    world.run()

    assert world.outcome(song) == NO_LOCAL
    assert world.shown(song) is None


def test_a_same_name_copy_of_a_rejected_link_only_file_is_ruled_out(world: CandidateWorld) -> None:
    """Guard (holds today): today's work exclusion already rules out W's same-name copy, and
    "Poisons" (92.3) leads "Poison Ivy" (75) by 17.3. Lance rejected the link-only file of work
    W (it was suggested through the link); the same-name copy of W is ruled out with it, and the
    same-name file of another work matches."""
    name_id = _prince(world)
    rejected = world.file("Prince & The Revolution", mbid=PRINCE_MBID, work="work-w")
    world.file("Prince", work="work-w")
    other = world.file("Prince", "Poisons", work="work-x")
    world.file("Prince", "Poison Ivy", work="work-y")
    song = world.song(name_id, rejected=(rejected,))

    world.run()

    assert world.outcome(song) == AUTO
    assert world.shown(song) == other


def test_a_link_only_file_of_another_work_stays_a_candidate_for_review(
    world: CandidateWorld,
) -> None:
    """The rejected work is ruled out; a link-only file of another work is still a candidate,
    shown to Lance for review (D15(b)), never auto-matched."""
    name_id = _prince(world)
    rejected = world.file("Prince", work="work-w")
    reached = world.file("Prince & The Revolution", mbid=PRINCE_MBID, work="work-x")
    song = world.song(name_id, rejected=(rejected,))

    world.run()

    assert world.outcome(song) == (MatchStatus.NEEDS_REVIEW, ReasonCode.REJECTED_FILE_ON_RECORD)
    assert world.shown(song) == reached
