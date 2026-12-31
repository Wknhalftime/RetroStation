"""The one song-candidate rule: a missing same-name file reached through an MBID link is a Step A
candidate only, never a Step C competitor (artist model phase 4.3 PR 2a, SPEC S1, S7; rule 6;
L1; AUD-R121). Drafted after the 2a lock for the review finding rule-engine-1 (2026-12-28);
Lance approves and locks it.

Today, Step C's same-name files are the PRESENT files under the log name; a file that is not
present reaches the rule only through Step A, by its MBID tag. The port path once also handed
Step C a missing same-name file tagged with the linked artist's MBID: a far lower competitor
that, beside a present untagged file, made a clear lead and auto-matched a song that goes to
review today. The composed path never did. Both paths are run here.

The world is ``tests/candidate_seed.py``'s. Title scores of "Poison" (today's scorer):
"Poisoned" 85.7, "Poison Kiss" 70.6.
"""

from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.domain.enums import MatchStatus
from tests.candidate_seed import LOW, CandidateWorld, FakeCandidateWorld

PRINCE_MBID = "0a000000-0000-4000-8000-0000000000b1"


@pytest.fixture(params=["fake", "composed", pytest.param("pg", marks=pytest.mark.integration)])
def world(request: pytest.FixtureRequest) -> Iterator[CandidateWorld]:
    """The world on the fakes with the candidate port, on the fakes without it (the composed
    rule), or on PostgreSQL with ``PgSongCandidateRepository`` (SPEC S1)."""
    if request.param == "fake":
        yield FakeCandidateWorld()
        return
    if request.param == "composed":
        yield FakeCandidateWorld(wire_candidates=False)
        return
    from tests.candidate_seed_pg import PgCandidateWorld

    url = request.getfixturevalue("migrated_db")
    with psycopg.connect(url, row_factory=dict_row, autocommit=True) as conn:
        yield PgCandidateWorld(conn)


def test_a_missing_same_name_file_tagged_with_the_linked_mbid_is_no_step_c_competitor(
    world: CandidateWorld,
) -> None:
    """Rule 6, L1 (SPEC S1, S7): PRINCE, matched and linked to Prince (an MBID artist), sings
    "Poison". Two same-name files under "PRINCE": "Poison Kiss" (70.6), tagged with Prince's
    MBID and MISSING from disk, and "Poisoned" (85.7), present and untagged.

    The tagged file is Step A's (70.6, below 80: Step A settles nothing). Step C's same-name
    files are the present ones, so "Poisoned" stands alone there at 85.7 and the song goes to
    review showing it, as today. Were the missing file a Step C competitor too, "Poisoned"
    would lead it by 15.1 and auto-match."""
    name_id = world.name("PRINCE", MatchStatus.AUTO_MATCHED)
    prince = world.artist("prince", PRINCE_MBID)
    world.link(name_id, prince)
    song = world.song(name_id)
    world.file("PRINCE", "Poison Kiss", mbid=PRINCE_MBID, missing=True)
    present = world.file("PRINCE", "Poisoned")

    world.run()

    assert world.outcome(song) == LOW
    assert world.shown(song) == present
    assert world.score(song) == pytest.approx(85.7, abs=0.05)
