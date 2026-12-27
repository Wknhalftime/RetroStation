"""The one song-candidate rule's steps for a matched log name (artist model phase 4.3 PR 2a, SPEC
S1, S7, S2, E1; C16, C31; AUD-R121): when Step B searches, which step scores a file, how often
the candidate port is read, and the composed rule's links.

``tests/services/test_one_candidate_rule.py`` holds the rule's main cases; these pin the step
behaviour its cases leave open:

- a link-only Step A file at 80 or more is decided locally in every branch, with no
  MusicBrainz call (contract.md:281-288);
- a file reached only through a link to an artist with no MBID (by credit) is Step C's, as a
  link-only candidate, at local_file_fuzzy, with no search (contract.md:255-257, :263-265,
  :289-290);
- same-name membership is name equality, never the capped name lookup (contract.md:232-234);
- the candidate port is read once per name per stage, both trial chains sharing the read
  (contract.md:229-234, :356-357);
- without the port, the composed rule reaches through every active link, never the first one
  alone, and a two-acts tie shows the first link's file (contract.md:220-224, :178-183).

The world is ``tests/candidate_seed.py``'s; its docstring lists the title scores used here.
Each case runs through ``match_identities_for_playlist``, on the fakes and on PostgreSQL (the
``world`` fixture; SPEC S1), except the fake-only ones that read the fakes' own counters, the
composed path (the locked rigs' path, on the fakes, as in test_one_candidate_rule.py) and the
slow cap case.

A test whose docstring says "Guard (holds today)" passes on today's logic once the new names
exist: it pins behaviour the rule must keep, not behaviour it adds.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.domain.catalog import Artist
from backend.domain.enums import LogNameLinkOrigin, MatchStatus, MatchTier
from backend.services.matching_constants import SONG_NAME_LOOKUP_LIMIT
from tests.candidate_seed import (
    AUTO,
    EARLY_ID,
    LATE_ID,
    LOW,
    TIE,
    CandidateWorld,
    FakeCandidateWorld,
)

PRINCE_MBID = "0a000000-0000-4000-8000-0000000000b1"
VENOM_RECORDING = "0a000000-0000-4000-8000-0000000000c1"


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


def _prince(
    world: CandidateWorld, status: MatchStatus = MatchStatus.AUTO_MATCHED
) -> tuple[UUID, UUID, Artist]:
    """PRINCE, linked to Prince (an MBID artist), with one song, "Poison"."""
    name_id = world.name("PRINCE", status)
    prince = world.artist("prince", PRINCE_MBID)
    world.link(name_id, prince)
    return name_id, world.song(name_id), prince


def _searchable_venom(world: CandidateWorld) -> None:
    """A same-name "Venom" (18.2, far below every other file) with a recording MBID and no
    artist tag, so Step B's reach check (AUD-R031) is True on PostgreSQL too: a build that runs
    Step B here searches on both backends (the fakes' world has no reach port, so it always
    searches when Step B runs)."""
    world.file("Prince", "Venom", recording=VENOM_RECORDING)


# --- a link-only Step A file at 80 or more: decided locally, in every branch -------------------


def test_a_link_only_step_a_file_at_80_is_decided_locally_beside_a_higher_same_name_one(
    world: CandidateWorld,
) -> None:
    """contract.md:281-288 (SPEC S1, S7): a link-only Step A file scoring 80 or more ("Poisoned"
    under "Prince & The Revolution", tagged with Prince's MBID: 85.7) means Step B does not run,
    even when a same-name Step A file (under "Prince", tagged: "Poisons", 92.3) scores higher
    and does not auto-match (alone in Step A: review). The higher same-name file wins as today:
    Step C's 92.3 over Venom equals Step A's, and today's ``_better_of`` keeps Step A, so the
    song goes to review showing the tagged file at musicbrainz_id_exact. No MusicBrainz call.

    This pins reading 1 of "a link-only Step A best" (the coordinator ruled it on ask 2 of the
    lock request, 2026-12-27): ANY link-only Step A file at 80 or more, the higher same-name
    branch ("one scoring strictly higher wins as today ... In every branch Step B does not
    run") included. Under the other reading (Step A's best, only when that best is link-only)
    this song searches."""
    _, song, _ = _prince(world)
    _searchable_venom(world)
    mine = world.file("Prince", "Poisons", mbid=PRINCE_MBID)
    world.file("Prince & The Revolution", "Poisoned", mbid=PRINCE_MBID)

    world.run()

    assert world.mb.calls == []
    assert world.outcome(song) == LOW
    assert world.shown(song) == mine
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_EXACT


def test_a_strictly_higher_same_name_file_wins_with_no_musicbrainz_call(
    world: CandidateWorld,
) -> None:
    """contract.md:281-285 (SPEC S1, S7): the "one scoring strictly higher wins as today"
    branch. The link-only Step A file scores 92.3 ("Poisons"); an untagged same-name file
    scores 100 ("Poison", Step C's). The same-name file auto-matches, and the song made no
    recording search: the link-only 92.3 decided it locally. Today Step A has no same-name
    tagged file, so Step B searches."""
    _, song, _ = _prince(world)
    _searchable_venom(world)
    mine = world.file("Prince", "Poison")
    world.file("Prince & The Revolution", "Poisons", mbid=PRINCE_MBID)

    world.run()

    assert world.mb.calls == []
    assert (world.outcome(song), world.shown(song)) == (AUTO, mine)


def test_a_close_same_name_file_sends_a_link_only_winner_to_review_with_no_musicbrainz_call(
    world: CandidateWorld,
) -> None:
    """contract.md:281-285 with rule 3 (contract.md:316-321) (SPEC S1, S7): the "within 10
    below an 80-94 link-only winner" branch makes no MusicBrainz call either. The link-only
    winner scores 92.3 ("Poisons") and leads its own side's 75 ("Poison Ivy") by 17.3; a
    same-name file of another work scores 85.7 ("Poisoned"), 6.6 behind: review
    (AMBIGUOUS_GAP), the winner shown. Rule 3 for link-only winners is the builder's cautious
    reading of D4, not a ruling."""
    _, song, _ = _prince(world)
    _searchable_venom(world)
    world.file("Prince", "Poisoned")
    reached = world.file("Prince & The Revolution", "Poisons", mbid=PRINCE_MBID)
    world.file("The Revolution", "Poison Ivy", mbid=PRINCE_MBID)

    world.run()

    assert world.mb.calls == []
    assert world.outcome(song) == TIE
    assert world.shown(song) == reached


# --- a link to an artist with no MBID reaches by credit, at Step C ------------------------------


def test_a_link_to_an_artist_with_no_mbid_reaches_by_credit_at_step_c(
    world: CandidateWorld,
) -> None:
    """contract.md:255-257, :263-265, :289-290 (SPEC S1; C31): the matched name's only link is
    to a local-only artist (no MBID): no data fault. A performance of a work credits that
    artist, and the work's file is under another name ("The Purple One"). It is reached by
    credit only, so it is Step C's, a link-only candidate at local_file_fuzzy: it auto-matches
    (100), and with no linked MBID there is nothing to search. Today the name has no
    same-name file and no MBID, so the song gets no candidate (NO_LOCAL_FILES)."""
    name_id = world.name("PRINCE")
    song = world.song(name_id)
    local = world.artist("local", None)
    world.link(name_id, local)
    reached = world.file("The Purple One", work="work-poison")
    world.credit("work-poison", local)

    world.run()

    assert world.mb.calls == []
    assert (world.outcome(song), world.shown(song)) == (AUTO, reached)
    assert world.tier(song) == MatchTier.LOCAL_FILE_FUZZY


# --- same-name membership is name equality, never the capped lookup -----------------------------


@pytest.mark.slow
def test_a_same_name_file_past_the_name_lookup_cap_is_still_same_name() -> None:
    """Guard (holds today): contract.md:232-234 (SPEC S1; C16): "A file's same-name membership
    is file.audio.normalized_artist_name == name.normalized_name, never a test against the
    capped lookup." The name has SONG_NAME_LOOKUP_LIMIT other same-name files ("Venom"), and
    the line has one of them on record as rejected. The winner, under "Prince" and tagged with
    Prince's MBID, sorts past the cap (LATE_ID), so the capped same-name part leaves it out;
    only the link part reaches it. It is still same-name, so D15(b) (rule 5) does not apply: it
    auto-matches at Step A's tier. A build that tests membership against the capped lookup
    takes it for link-only and sends the song to review (REJECTED_FILE_ON_RECORD).

    Fake only: it seeds over a thousand files (marked slow)."""
    world = FakeCandidateWorld()
    name_id = world.name("PRINCE")
    world.link(name_id, world.artist("prince", PRINCE_MBID))
    venoms = [world.file("Prince", "Venom") for _ in range(SONG_NAME_LOOKUP_LIMIT)]
    target = world.file("Prince", mbid=PRINCE_MBID, file_id=LATE_ID)
    song = world.song(name_id, rejected=(venoms[0],))

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, target)
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_EXACT


# --- the candidate port is read once per name per stage -----------------------------------------


def test_the_candidate_port_is_read_once_per_name_per_stage() -> None:
    """contract.md:229-234 (reads stay lazy and per stage: each artist's reads once per stage)
    and :356-357 (trial mode, D5: both chains see the same candidates) (SPEC S1; D5,
    AUD-R100). Two songs of one matched
    name, in trial mode (AUD-R100), as the identity task always runs: the stage reads the name's
    candidates once, not once per song nor once per chain. Today the port is never read.

    Fake only: it reads the fake port's own record of its reads."""
    world = FakeCandidateWorld(trial=True)
    name_id, _, _ = _prince(world)
    world.song(name_id, "Poisons")
    world.file("Prince & The Revolution", mbid=PRINCE_MBID)

    world.run()

    assert world.candidates.reads == [name_id]


# --- the composed rule (no candidate port) reaches through every active link ---------------------


def test_the_composed_rule_reaches_through_every_active_link() -> None:
    """contract.md:220-224 (with no candidate port, "the link part from every active link ...
    None never selects the one-link behaviour") and :182-183 (each active link is its own
    group). A duet name (SPEC E1) linked to John (manual, so Tier 1's first link) and to Olivia
    (strength 90); the only file of the title is Olivia's, tagged with her MBID, under her own
    name. The second link reaches it: it auto-matches. A build that reaches through the first
    link alone finds nothing (NO_LOCAL_FILES), as today.

    On the fakes, the locked rigs' path; artist-MBID tags only (the composed path matches no
    album-artist tags or credits)."""
    composed = FakeCandidateWorld(wire_candidates=False)
    name_id = composed.name("JOHN & OLIVIA")
    song = composed.song(name_id)
    john = composed.artist("john", "mbid-john")
    olivia = composed.artist("olivia", "mbid-olivia")
    composed.link(name_id, john, origin=LogNameLinkOrigin.MANUAL)
    composed.link(name_id, olivia, strength=90)
    hers = composed.file("Olivia", mbid="mbid-olivia")

    composed.run()

    assert (composed.outcome(song), composed.shown(song)) == (AUTO, hers)


def test_the_composed_rule_ties_two_linked_acts_and_shows_the_first_links_file() -> None:
    """contract.md:178-183 and :220-224 (SPEC S1, E1): on the composed path too, two linked
    acts sharing the best score are a tie in review, and its shown file is the first link's
    in Tier 1's order. A duet name linked to John (manual, so first) and to Olivia (strength
    90); each act has one file of the title (100), under its own name and tagged with its MBID,
    so both are link-only Step A files of different works through disjoint links: TIE, showing
    his. His file has LATE_ID and hers EARLY_ID, so a build that picks the shown file by file id
    shows hers. A build that reaches through the first link alone reaches only his file and
    auto-matches it. Today both files are dropped by name and the search finds nothing, so the
    song gets NO_LOCAL_FILES.

    On the fakes, the locked rigs' path; artist-MBID tags only."""
    composed = FakeCandidateWorld(wire_candidates=False)
    name_id = composed.name("JOHN & OLIVIA")
    song = composed.song(name_id)
    john = composed.artist("john", "mbid-john")
    olivia = composed.artist("olivia", "mbid-olivia")
    composed.link(name_id, john, origin=LogNameLinkOrigin.MANUAL)
    composed.link(name_id, olivia, strength=90)
    his = composed.file("John", mbid="mbid-john", file_id=LATE_ID)
    composed.file("Olivia", mbid="mbid-olivia", file_id=EARLY_ID)

    composed.run()

    assert composed.outcome(song) == TIE
    assert composed.shown(song) == his
