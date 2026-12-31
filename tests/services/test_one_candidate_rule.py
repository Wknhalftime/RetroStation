"""One song-candidate rule for a matched log name (artist model phase 4.3 PR 2a, SPEC S1, S2, E1,
E5, D4, D9, D15; C16, C20, C31; AUD-R040, AUD-R121).

Song matching's Tier 1 (a name auto_matched or manual_matched) takes its candidates from the one
rule: the files under the name (same-name, C16: nothing that matches today stops matching) and
every file an ACTIVE link of the name reaches, through its artist's merge group, by tag or by
credit (C31). Every other name, linked or not, is matched by name, as today (ask 4, the
coordinator's ruling, 2026-12-27; E5).

Between the two kinds of file (C20, D4, S2):

- a file reached only through a link (link-only) displaces a same-name file of another work only
  with a strictly higher score; an equal score is a tie, and a tie goes to review
  (needs_review / AMBIGUOUS_GAP), on the 95 path too, and across Steps A and C;
- two linked acts whose files tie (E1: a duet name linked to both) go to review;
- copies of one work are one song: no tie; a work with a same-name copy is that copy, decided
  on its own score (the cautious reading, which the coordinator's lock review of 2026-12-27
  ruled on ask 9); a link-only copy dropped for that still counts against a link-only winner
  (the coordinator's L2, in test_one_candidate_rule_ties.py);
- the floor comes first: a tie under 56 is hidden (auto_rejected / LOW_CONFIDENCE), as today;
- the lead: an 80-94 auto-match needs a competitor 10 points lower on the winner's own side.
  Ask 3 (the coordinator's ruling) covers same-name winners only: their competitor and lead are
  counted among same-name files, so a link-only file never gives a same-name winner its lead.
  For a link-only winner the rules are the builder's cautious reading of D4, which the
  coordinator's lock review ruled as picked (ask 10; Lance may overrule): a same-name file never
  gives it the lead, and a same-name file of another work within 10 points takes the lead away;
- a link-only Step A best at 80 or more is decided locally, with no MusicBrainz call;
- D15(b) (Lance, 2026-12-27: "Ask me first (Recommended)"): a line with a rejected file on
  record never auto-matches a link-only file; it goes to review (REJECTED_FILE_ON_RECORD) with
  that file suggested. A same-name winner works as today.

The world is ``tests/candidate_seed.py``'s; its docstring lists the title scores used here.
Each case runs through ``match_identities_for_playlist``, the stage's public entry, on the fakes
and on PostgreSQL (the ``world`` fixture; SPEC S1). SPEC ids: ``test_tie_goes_to_review`` (S2),
``test_unlinked_name`` (E5), ``test_two_acts_one_title`` (E1). The last tests run the rule
composed from the other ports (no candidate port: the locked rigs' path), on the fakes.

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
from backend.domain.enums import (
    LogNameLinkOrigin,
    LogNameLinkState,
    MatchStatus,
    MatchTier,
    ReasonCode,
)
from tests.candidate_seed import (
    AUTO,
    EARLY_ID,
    HIDDEN,
    LATE_ID,
    LOW,
    NO_CANDIDATES,
    NO_LOCAL,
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


# --- the link part reaches beyond the name's spelling ---------------------------------------------


def test_a_link_only_file_matches_when_the_name_has_none(world: CandidateWorld) -> None:
    """S1: the file is under another spelling, tagged with Prince's MBID: today it is no
    candidate (the name filter drops it) and the song is rejected; now Step A matches it."""
    _, song, _ = _prince(world)
    reached = world.file("Prince & The Revolution", mbid=PRINCE_MBID)

    world.run()

    assert world.outcome(song) == AUTO
    assert world.shown(song) == reached
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_EXACT


def test_the_album_artist_tag_reaches_too(world: CandidateWorld) -> None:
    _, song, _ = _prince(world)
    reached = world.file("Various Artists", album_mbid=PRINCE_MBID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, reached)


def test_a_credit_reaches_a_file_through_its_work(world: CandidateWorld) -> None:
    """C31: a performance of the file's work credits Prince."""
    _, song, prince = _prince(world)
    reached = world.file("The Purple One", work="work-poison")
    world.credit("work-poison", prince)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, reached)


def test_a_merged_members_files_are_reached(world: CandidateWorld) -> None:
    """M33, E2: Prince is merged into The Artist; a file tagged with the root's MBID is reached
    through the link to the member."""
    _, song, prince = _prince(world)
    root = world.artist("the artist", "0a000000-0000-4000-8000-0000000000b2")
    world.merge(prince, into=root)
    reached = world.file("The Artist", mbid=root.mbid)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, reached)


def test_a_suggested_or_rejected_link_reaches_nothing(world: CandidateWorld) -> None:
    """Guard (holds today): only the active link reaches. The suggested and rejected links'
    files are no candidates, so the matched name's song has nothing: Tier 1's empty result
    (NO_LOCAL_FILES)."""
    name_id, song, _ = _prince(world)
    for label, state in (
        ("maybe", LogNameLinkState.SUGGESTED),
        ("no", LogNameLinkState.REJECTED),
    ):
        other = world.artist(label, f"mbid-{label}")
        world.link(name_id, other, state=state)
        world.file(f"Not Prince {label}", mbid=other.mbid)

    world.run()

    assert world.outcome(song) == NO_LOCAL


# --- C16: same-name files stay; C20: link-only displaces only when strictly higher --------------


def test_a_same_name_file_still_matches_beside_a_weaker_link_only_file(
    world: CandidateWorld,
) -> None:
    """Guard (holds today): C16, the same-name file at 100 beats a link-only 75."""
    _, song, _ = _prince(world)
    mine = world.file("Prince")
    world.file("Prince & The Revolution", "Poison Ivy", mbid=PRINCE_MBID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, mine)


def test_a_link_only_file_strictly_higher_displaces_a_same_name_file(world: CandidateWorld) -> None:
    """The same-name file scores 75 ("Poison Ivy"), the link-only one 100: it wins."""
    _, song, _ = _prince(world)
    world.file("Prince", "Poison Ivy")
    reached = world.file("Prince & The Revolution", mbid=PRINCE_MBID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, reached)


def test_tie_goes_to_review(world: CandidateWorld) -> None:
    """D4, C20: a same-name file and a link-only file of another work both score 100. Today the
    same-name file auto-matches; now the song goes to Lance, the link's file shown (it has the
    later id, so a pick by id order shows the wrong file). The shown file is tagged with the
    link's MBID, so Step A found it: the tie's tier is Step A's (contract.md:333-334), not the
    same-name file's Step C tier."""
    _, song, _ = _prince(world)
    world.file("Prince", file_id=EARLY_ID)
    reached = world.file("Prince & The Revolution", mbid=PRINCE_MBID, file_id=LATE_ID)

    world.run()

    assert world.outcome(song) == TIE
    assert world.shown(song) == reached
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_EXACT


def test_two_acts_one_title(world: CandidateWorld) -> None:
    """E1: a duet name linked to both acts; each act's file of the title, of different works,
    scores 100. Neither is the name's spelling. Review, the first link's file shown (it has the
    later id, so a pick by id order shows the wrong file), at Step A's tier (contract.md:333-334;
    a weak check: both files are Step A's, so the tier holds whichever is shown)."""
    name_id = world.name("JOHN & OLIVIA")
    song = world.song(name_id)
    john = world.artist("john", "mbid-john")
    olivia = world.artist("olivia", "mbid-olivia")
    world.link(name_id, john, origin=LogNameLinkOrigin.MANUAL)
    world.link(name_id, olivia, strength=90)
    his = world.file("John", mbid=john.mbid, file_id=LATE_ID)
    world.file("Olivia", mbid=olivia.mbid, file_id=EARLY_ID)

    world.run()

    assert world.outcome(song) == TIE
    assert world.shown(song) == his
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_EXACT


def test_copies_of_one_work_are_one_song(world: CandidateWorld) -> None:
    """Guard (holds today): today the name filter drops the link-only copy from Step A, so Step C
    alone matches the same-name copy, at its tier. S2: the two files are copies of one work: no
    tie. Once Step A reaches the link-only copy, the result must stay the same-name copy with
    Step C's tier (rule 4 across steps); the same-name copy has the later id, so a pick by id
    order shows the wrong file."""
    _, song, _ = _prince(world)
    mine = world.file("Prince", work="work-poison", file_id=LATE_ID)
    world.file("Prince & The Revolution", mbid=PRINCE_MBID, work="work-poison", file_id=EARLY_ID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, mine)
    assert world.tier(song) == MatchTier.LOCAL_FILE_FUZZY


def test_a_tie_under_the_floor_stays_hidden(world: CandidateWorld) -> None:
    """Guard (holds today): the floor first: both files score 18.2 ("Venom"); the song is
    hidden, as today."""
    _, song, _ = _prince(world)
    world.file("Prince", "Venom")
    world.file("Prince & The Revolution", "Venom", mbid=PRINCE_MBID)

    world.run()

    assert world.outcome(song) == HIDDEN


# --- the lead (same-name winners: ask 3; link-only winners: the builder's reading of D4) -------


def test_a_same_name_file_gives_no_lead_to_a_link_only_winner(world: CandidateWorld) -> None:
    """The link-only file scores 92.3 ("Poisons"), the same-name one 75 ("Poison Ivy"). Pooled,
    17.3 points is a lead; but the competitor is on the other side, so no auto-match. This pins
    the builder's cautious reading of D4 for link-only winners, not a ruling."""
    _, song, _ = _prince(world)
    world.file("Prince", "Poison Ivy")
    reached = world.file("Prince & The Revolution", "Poisons", mbid=PRINCE_MBID)

    world.run()

    assert world.outcome(song) == LOW
    assert world.shown(song) == reached


def test_a_link_only_file_gives_no_lead_to_a_same_name_winner(world: CandidateWorld) -> None:
    """Guard (holds today): the mirror: the same-name file scores 92.3, a link-only one 75. As
    today (Step C sees only same-name files), no competitor on its side: review (ask 3)."""
    _, song, _ = _prince(world)
    mine = world.file("Prince", "Poisons")
    world.file("Prince & The Revolution", "Poison Ivy", mbid=PRINCE_MBID)

    world.run()

    assert world.outcome(song) == LOW
    assert world.shown(song) == mine


def test_a_link_only_competitor_gives_a_link_only_winner_its_lead(world: CandidateWorld) -> None:
    _, song, _ = _prince(world)
    reached = world.file("Prince & The Revolution", "Poisons", mbid=PRINCE_MBID)
    world.file("The Revolution", "Poison Ivy", mbid=PRINCE_MBID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, reached)


# --- which names use the rule (ask 4, E5) --------------------------------------------------------


def test_a_pending_name_with_a_link_is_matched_by_name(world: CandidateWorld) -> None:
    """Guard (holds today): ask 4: link reach is for matched names only. A pending name's song
    goes to Tier 2, which sees only files under the name: the link-only file is no candidate,
    and Tier 2's empty result is NO_CANDIDATES."""
    _, song, _ = _prince(world, MatchStatus.PENDING)
    world.file("Prince & The Revolution", mbid=PRINCE_MBID)

    world.run()

    assert world.outcome(song) == NO_CANDIDATES


def test_a_rejected_names_song_is_matched_by_name_and_held(world: CandidateWorld) -> None:
    """Guard (holds today): E5, R-1: a rejected name is Tier 2, same-name only; its song that
    would auto-match is held for review, as today. The link-only file is never its candidate."""
    _, song, _ = _prince(world, MatchStatus.AUTO_REJECTED)
    mine = world.file("Prince")
    world.file("Prince & The Revolution", mbid=PRINCE_MBID)

    world.run()

    assert world.outcome(song) == (MatchStatus.NEEDS_REVIEW, ReasonCode.NAME_REJECTED)
    assert world.shown(song) == mine


def test_a_matched_name_with_no_active_link_is_a_data_fault(world: CandidateWorld) -> None:
    """Guard (holds today): as today (R6), a matched name whose links are all suggested is
    MISSING_MATCH_RECORD."""
    name_id = world.name("PRINCE")
    song = world.song(name_id)
    world.link(name_id, world.artist("maybe", "mbid-maybe"), state=LogNameLinkState.SUGGESTED)
    world.file("Prince")

    world.run()

    assert world.outcome(song) == (MatchStatus.NEEDS_REVIEW, ReasonCode.MISSING_MATCH_RECORD)


# --- D15(b): a rejected file on record ------------------------------------------------


def test_a_line_with_a_rejected_file_never_auto_matches_a_link_only_file(
    world: CandidateWorld,
) -> None:
    """Lance rejected a file for this line once; the link now reaches a file that would
    auto-match. It goes to review instead, that file suggested, its score and tier kept
    (contract.md:335-340, D15(b)): Step A's tier and the file's 100."""
    name_id = world.name("PRINCE")
    prince = world.artist("prince", PRINCE_MBID)
    world.link(name_id, prince)
    rejected = world.file("Prince", "Poison Ivy")
    song = world.song(name_id, rejected=(rejected,))
    reached = world.file("Prince & The Revolution", mbid=PRINCE_MBID)

    world.run()

    assert world.outcome(song) == (MatchStatus.NEEDS_REVIEW, ReasonCode.REJECTED_FILE_ON_RECORD)
    assert world.shown(song) == reached
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_EXACT
    assert world.score(song) == pytest.approx(100.0)


def test_a_line_with_a_rejected_file_still_auto_matches_a_same_name_file(
    world: CandidateWorld,
) -> None:
    """Guard (holds today): D15(b) is about link-only winners: a same-name winner works as
    today, even with a weaker link-only file (75, "Poison Ivy", of another work) among the
    candidates."""
    name_id = world.name("PRINCE")
    world.link(name_id, world.artist("prince", PRINCE_MBID))
    rejected = world.file("Prince", "Poison Ivy")
    song = world.song(name_id, rejected=(rejected,))
    mine = world.file("Prince")
    world.file("Prince & The Revolution", "Poison Ivy", mbid=PRINCE_MBID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, mine)


def test_a_line_with_a_rejected_file_auto_matches_a_same_name_file_a_link_reaches(
    world: CandidateWorld,
) -> None:
    """Guard (holds today): the winner is under the name AND tagged with the link's MBID
    (today's Step A file). It is same-name, so D15(b) does not apply: link-only means "not
    under the name", not "reached by a link"."""
    name_id = world.name("PRINCE")
    world.link(name_id, world.artist("prince", PRINCE_MBID))
    rejected = world.file("Prince", "Poison Ivy")
    song = world.song(name_id, rejected=(rejected,))
    mine = world.file("Prince", mbid=PRINCE_MBID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, mine)
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_EXACT


def test_a_rejected_line_a_recheck_left_undecided_is_still_protected_after_the_rewind(
    world: CandidateWorld,
) -> None:
    """The rulings' edge: a line Lance once rejected a file for, auto_rejected after a re-check
    and still carrying the rejected file, is rewound by the link (D13) and decided again: it
    goes to review with the link-only file suggested, never on air."""
    name_id = world.name("PRINCE")
    world.link(name_id, world.artist("prince", PRINCE_MBID))
    rejected = world.file("Prince", "Poison Ivy")
    song = world.song(name_id, rejected=(rejected,))
    # The line as a re-check left it while the name was still unmatched: Tier 2's empty result.
    world.set_status(
        song, MatchStatus.AUTO_REJECTED, MatchTier.LOCAL_FILE_FUZZY, ReasonCode.NO_CANDIDATES
    )
    world.rewind(name_id)
    assert world.outcome(song) == (MatchStatus.PENDING, None)
    reached = world.file("Prince & The Revolution", mbid=PRINCE_MBID)

    world.run()

    assert world.outcome(song) == (
        MatchStatus.NEEDS_REVIEW,
        ReasonCode.REJECTED_FILE_ON_RECORD,
    )
    assert world.shown(song) == reached


# --- a close file on the other side, copies that score differently ---------------------------


def test_a_close_same_name_file_of_another_work_blocks_a_link_only_lead(
    world: CandidateWorld,
) -> None:
    """The link-only file scores 92.3 ("Poisons") and leads its own side's 75 ("Poison Ivy")
    by 17.3; a same-name file of another work scores 85.7 ("Poisoned"), 6.6 behind. Rule 2
    holds (strictly higher), but the lead must hold against both sides: review. This pins the
    builder's cautious reading of D4 for link-only winners, not a ruling."""
    _, song, _ = _prince(world)
    world.file("Prince", "Poisoned")
    reached = world.file("Prince & The Revolution", "Poisons", mbid=PRINCE_MBID)
    world.file("The Revolution", "Poison Ivy", mbid=PRINCE_MBID)

    world.run()

    assert world.outcome(song) == TIE
    assert world.shown(song) == reached


def test_a_works_same_name_copy_stands_for_it_on_its_own_score(world: CandidateWorld) -> None:
    """Guard (holds today): today Step C sees only the same-name copy. One work: its same-name
    copy scores 85.7, its link-only copy 100. The same-name copy stands for the work and is
    decided on its own score, as today (a lone 85.7: review); the
    link-only copy's 100 never auto-matches through it (credit reach brings every file of a
    credited work, perhaps another act's)."""
    _, song, _ = _prince(world)
    mine = world.file("Prince", "Poisoned", work="work-poison")
    world.file("Prince & The Revolution", mbid=PRINCE_MBID, work="work-poison")

    world.run()

    assert (world.outcome(song), world.shown(song)) == (LOW, mine)


def test_a_lone_same_name_copy_is_decided_on_its_own_score(world: CandidateWorld) -> None:
    """Guard (holds today): the reverse: the same-name copy scores 100, the link-only copy of
    its work 85.7. The same-name copy matches, as today."""
    _, song, _ = _prince(world)
    mine = world.file("Prince", work="work-poison")
    world.file("Prince & The Revolution", "Poisoned", mbid=PRINCE_MBID, work="work-poison")

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, mine)


def test_a_same_name_file_a_link_reaches_is_no_link_only_file(world: CandidateWorld) -> None:
    """Guard (holds today): two same-name files of different works score 100; one is also
    tagged with the link's MBID (today's Step A file). Both are same-name, so there is no tie
    (rule 6, as today): Step A's file auto-matches, at its tier. It has the later id, so a pick
    by id order shows the wrong file."""
    _, song, _ = _prince(world)
    tagged = world.file("Prince", mbid=PRINCE_MBID, file_id=LATE_ID)
    world.file("Prince", file_id=EARLY_ID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, tagged)
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_EXACT


# --- a strong link-only result is decided locally -----------------------------------------------


@pytest.mark.parametrize(
    ("same_name_title", "link_title", "expected"),
    [
        (None, "Poison", AUTO),
        ("Poison", "Poison", TIE),
        ("Poison Ivy", "Poisons", LOW),
    ],
    ids=["alone", "a_tie", "no_lead_on_its_side"],
)
def test_a_strong_link_only_result_makes_no_musicbrainz_call(
    world: CandidateWorld,
    same_name_title: str | None,
    link_title: str,
    expected: tuple[MatchStatus, ReasonCode | None],
) -> None:
    """A link-only Step A best at 80 or more is decided by Steps A and C, locally: an
    auto-match, a tie, or review alike make no recording search, so MusicBrainz being down
    can never defer them (MB_UNAVAILABLE).

    Every case also has a same-name "Venom" (18.2, far below every other file) with a recording
    MBID, so Step B's reach check (AUD-R031) is True on PostgreSQL too: today, and in a build
    that runs Step B here, the stage searches on both backends."""
    _, song, _ = _prince(world)
    world.file("Prince", "Venom", recording=VENOM_RECORDING)
    if same_name_title is not None:
        world.file("Prince", same_name_title)
    world.file("Prince & The Revolution", link_title, mbid=PRINCE_MBID)

    world.run()

    assert world.mb.calls == []
    assert world.outcome(song) == expected


# --- E5 and the composed rule ------------------------------------------------------------------


def test_unlinked_name(world: CandidateWorld) -> None:
    """Guard (holds today): E5: a name with no active link (pending, as most are) gets only
    same-name files, as today: its file matches, and a file tagged with an MBID under another
    spelling is never its candidate."""
    name_id = world.name("PRINCE", MatchStatus.PENDING)
    song = world.song(name_id)
    mine = world.file("Prince")
    world.file("Prince & The Revolution", "Poison", mbid=PRINCE_MBID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, mine)


def test_the_composed_rule_reaches_by_the_links_artist_mbid() -> None:
    """With no candidate port (the locked rigs' path), the rule is composed from the other
    ports: the link part is every active link's artist-MBID tag (no credits, no merges)."""
    composed = FakeCandidateWorld(wire_candidates=False)
    _, song, _ = _prince(composed)
    reached = composed.file("Prince & The Revolution", mbid=PRINCE_MBID)

    composed.run()

    assert (composed.outcome(song), composed.shown(song)) == (AUTO, reached)


def test_the_composed_rule_sends_a_tie_to_review() -> None:
    """The link's file is shown; it has the later id, so a pick by id order shows the wrong
    file."""
    composed = FakeCandidateWorld(wire_candidates=False)
    _, song, _ = _prince(composed)
    composed.file("Prince", file_id=EARLY_ID)
    reached = composed.file("Prince & The Revolution", mbid=PRINCE_MBID, file_id=LATE_ID)

    composed.run()

    assert composed.outcome(song) == TIE
    assert composed.shown(song) == reached
