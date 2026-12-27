"""The one song-candidate rule's ties, leads and copies, beyond test_one_candidate_rule.py (artist
model phase 4.3 PR 2a, SPEC S1, S2, E1, D4, D15(b); C20, C31; AUD-R121).

Each case runs through ``match_identities_for_playlist`` on the fakes and on PostgreSQL (the
``world`` fixture, copied from test_one_candidate_rule.py; SPEC S1: one cases file, both
backends). The world is ``tests/candidate_seed.py``'s; its docstring lists the title scores
used here (broadcast title "Poison"): "Poison" 100, "Poisons" 92.3, "Poisoned" 85.7,
"Poison Ivy" 75, "Venom" 18.2.

The contract cited is the PR 2a build contract (contract.md); its section "D4 tie, the lead,
and copies (S2)" holds rules 1-6 (contract.md:293-355).

A test whose docstring says "Guard (holds today)" passes on today's logic once the new names
exist: it pins behaviour the rule must keep, not behaviour it adds.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.domain.catalog import Artist
from backend.domain.enums import LogNameLinkOrigin, MatchStatus, MatchTier
from tests.candidate_seed import (
    AUTO,
    EARLY_ID,
    HIDDEN,
    LATE_ID,
    LOW,
    NO_LOCAL,
    T0,
    TIE,
    CandidateWorld,
    FakeCandidateWorld,
)

PRINCE_MBID = "0a000000-0000-4000-8000-0000000000b1"
VENOM_RECORDING = "0a000000-0000-4000-8000-0000000000c1"
JOHN_MBID = "mbid-john"
OLIVIA_MBID = "mbid-olivia"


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


def _duet(world: CandidateWorld) -> tuple[UUID, UUID]:
    """JOHN & OLIVIA, with one song, "Poison", and no link yet: each test links its own acts."""
    name_id = world.name("JOHN & OLIVIA")
    return name_id, world.song(name_id)


# --- rule 1 across steps: a link through a no-MBID artist, by credit (Step C) -----------------


def test_a_same_name_auto_match_ties_a_file_a_no_mbid_link_credits(world: CandidateWorld) -> None:
    """D4, S2; contract.md:297-305 (rule 1 across steps), :262-265 and :289-290 (a file reached
    only through a link whose artist has no MBID is a Step C link-only candidate,
    local_file_fuzzy), :333-334 (tier of the shown file's step). A same-name Step A file,
    tagged with Prince's MBID, scores 100; a file under another name, of another work, reached
    only by credit through a manual link to a local-only artist, scores 100 too. Step A's
    auto-match must not return early past it: a tie, review. The first link (manual) reaches
    the credited file, so it is shown, at Step C's tier; it is untagged and has the later id,
    so a pick by tag or by id shows the wrong file."""
    name_id = world.name("PRINCE")
    local = world.artist("local", None)
    world.link(name_id, local, origin=LogNameLinkOrigin.MANUAL)
    world.link(name_id, world.artist("prince", PRINCE_MBID))
    song = world.song(name_id)
    world.file("Prince", mbid=PRINCE_MBID, file_id=EARLY_ID)
    credited = world.file("The Purple One", work="work-x", file_id=LATE_ID)
    world.credit("work-x", local)

    world.run()

    assert world.outcome(song) == TIE
    assert world.shown(song) == credited
    assert world.tier(song) == MatchTier.LOCAL_FILE_FUZZY


def test_two_acts_tie_across_steps_a_and_c(world: CandidateWorld) -> None:
    """D4, S2; contract.md:297-305 (rule 1b, E1, across steps), :333-334 (the tier of the shown
    file's step; the score is the shared score). JOHN & OLIVIA: Olivia (no MBID, manual link,
    first) reaches her file by credit (Step C), John (an MBID) his by tag (Step A); both
    link-only, of different works, at 100. Two linked acts: review, the first link's file shown
    at its own step's tier, at 100. It has the later id and no tag, so a pick by tag or id
    shows the wrong file. The link-only Step A best is 100, so the song is decided locally,
    with no MusicBrainz call (contract.md:281-288). The same-name "Venom" (18.2, with a
    recording MBID and no artist tag) makes Step B's reach check (AUD-R031) True on PostgreSQL
    too, so a build that searches here searches on both backends; at 18.2 it changes no
    outcome."""
    name_id, song = _duet(world)
    olivia = world.artist("olivia", None)
    world.link(name_id, olivia, origin=LogNameLinkOrigin.MANUAL)
    world.link(name_id, world.artist("john", JOHN_MBID))
    world.file("John & Olivia", "Venom", recording=VENOM_RECORDING)
    world.file("John", mbid=JOHN_MBID, file_id=EARLY_ID)
    hers = world.file("Olivia", work="work-o", file_id=LATE_ID)
    world.credit("work-o", olivia)

    world.run()

    assert world.outcome(song) == TIE
    assert world.shown(song) == hers
    assert world.tier(song) == MatchTier.LOCAL_FILE_FUZZY
    assert world.score(song) == pytest.approx(100.0)
    assert world.mb.calls == []


def test_two_acts_same_name_files_tie_across_steps_a_and_c(world: CandidateWorld) -> None:
    """E1, S2; the coordinator's L3 (lock review, 2026-12-27, T4: contract.md's "Step A result
    is kept" clause holds only for files whose groups are not disjoint). JOHN & OLIVIA: John
    (an MBID, manual link, first) reaches a same-name file of one work by tag (Step A); Olivia
    (no MBID, second) reaches a same-name file of another work by credit (Step C). Both score
    100. Two linked acts share the best score across steps, so the song goes to review, also
    when every tied file is same-name, showing the first link's file at its own step's tier.
    John's file has the later id, so a pick by id shows the wrong file."""
    name_id, song = _duet(world)
    olivia = world.artist("olivia", None)
    world.link(name_id, world.artist("john", JOHN_MBID), origin=LogNameLinkOrigin.MANUAL)
    world.link(name_id, olivia)
    his = world.file("John & Olivia", mbid=JOHN_MBID, work="work-j", file_id=LATE_ID)
    world.file("John & Olivia", work="work-o", file_id=EARLY_ID)
    world.credit("work-o", olivia)

    world.run()

    assert world.outcome(song) == TIE
    assert world.shown(song) == his
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_EXACT


# --- rule 1: a tie below 95 -------------------------------------------------------------------


def test_a_tie_below_95_goes_to_review_showing_the_links_file(world: CandidateWorld) -> None:
    """D4, S2; contract.md:297-305 (rule 1: a tie is needs_review / AMBIGUOUS_GAP whatever the
    band; the shown file by link order), :333-334 (the tier of the shown file's step). A
    same-name file and a link-only file of another work both score 92.3 ("Poisons"), in the
    80-94 band: a tie (AMBIGUOUS_GAP), not the same-name file's own lone LOW_CONFIDENCE result
    kept. The link's file is shown, at Step A's tier; it has the later id, so a pick by id
    order shows the wrong file."""
    _, song, _ = _prince(world)
    world.file("Prince", "Poisons", file_id=EARLY_ID)
    reached = world.file("Prince & The Revolution", "Poisons", mbid=PRINCE_MBID, file_id=LATE_ID)

    world.run()

    assert world.outcome(song) == TIE
    assert world.shown(song) == reached
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_EXACT


# --- rule 1: a tie's shown file ----------------------------------------------------------------


def test_a_tie_shows_the_mbid_tagged_same_name_file_when_one_link_reaches_them(
    world: CandidateWorld,
) -> None:
    """D4, S2; contract.md:305-306 as the coordinator amended it on ask 1 (lock review,
    2026-12-27): the shown file is the first link's group's, within it a same-name file before
    a link-only one, THEN the MBID-tagged file, then the file id. Prince's one link reaches three
    files at 100, each of its own work: a same-name file tagged with Prince's MBID, a same-name
    file reached by credit, untagged, and a link-only file reached by credit. A tie (rule 1).
    Both same-name files come before the link-only one; of those the tagged file is shown
    although it has the later id, at Step A's tier."""
    _, song, prince = _prince(world)
    tagged = world.file("Prince", mbid=PRINCE_MBID, file_id=LATE_ID)
    world.file("Prince", work="work-x", file_id=EARLY_ID)
    world.credit("work-x", prince)
    world.file("The Purple One", work="work-y")
    world.credit("work-y", prince)

    world.run()

    assert world.outcome(song) == TIE
    assert world.shown(song) == tagged
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_EXACT


def test_a_tie_shows_the_same_name_file_before_a_link_only_one_both_tagged(
    world: CandidateWorld,
) -> None:
    """D4, S2; the coordinator's ruling on ask 1 (lock review, 2026-12-27, T1: within the first
    link's group, a same-name file before a link-only one, then the MBID-tagged file, then the
    id). Prince's one link reaches a same-name file and a link-only file of another work, both
    tagged with Prince's MBID, both at 100: a tie. The tag can't tell them apart and the
    link-only file has the earlier id, so only the same-name key shows the same-name file."""
    _, song, _ = _prince(world)
    mine = world.file("Prince", mbid=PRINCE_MBID, file_id=LATE_ID)
    world.file("Prince & The Revolution", mbid=PRINCE_MBID, file_id=EARLY_ID)

    world.run()

    assert world.outcome(song) == TIE
    assert world.shown(song) == mine
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_EXACT


def test_a_tie_follows_a_manual_link_over_a_stronger_automatic_one(
    world: CandidateWorld,
) -> None:
    """E1, S2; contract.md:178-182 and :305-306 (link order: manual first, then the strongest,
    then the oldest). E1 with John's automatic link at strength 100 and Olivia's manual link at
    40: the manual link comes first, so Olivia's file is shown (it has the later id)."""
    name_id, song = _duet(world)
    john = world.artist("john", JOHN_MBID)
    olivia = world.artist("olivia", OLIVIA_MBID)
    world.link(name_id, john, strength=100)
    world.link(name_id, olivia, origin=LogNameLinkOrigin.MANUAL, strength=40)
    hers = world.file("Olivia", mbid=OLIVIA_MBID, file_id=LATE_ID)
    world.file("John", mbid=JOHN_MBID, file_id=EARLY_ID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (TIE, hers)


def test_a_tie_follows_the_older_of_two_equal_links(world: CandidateWorld) -> None:
    """E1, S2; contract.md:178-182 and :305-306: two automatic links of equal strength; the
    older comes first. The newer link (John's) is added first, so insertion order would pick
    the wrong link; the older link's file (Olivia's) has the later id."""
    name_id, song = _duet(world)
    john = world.artist("john", JOHN_MBID)
    olivia = world.artist("olivia", OLIVIA_MBID)
    world.link(name_id, john, strength=80, at=T0 + timedelta(hours=1))
    world.link(name_id, olivia, strength=80, at=T0)
    hers = world.file("Olivia", mbid=OLIVIA_MBID, file_id=LATE_ID)
    world.file("John", mbid=JOHN_MBID, file_id=EARLY_ID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (TIE, hers)


def test_one_act_with_two_works_at_the_top_is_no_tie(world: CandidateWorld) -> None:
    """D4, E1, S2; contract.md:300 and :307-308 ("Disjoint link groups means two NON-EMPTY
    groups with no common root"). Two link-only files of different works, both reached through
    Prince's one link, score 100: one act, so no tie; today's 95-path auto-match on the first
    by rank (the earlier id), at Step A's tier."""
    _, song, _ = _prince(world)
    early = world.file("Prince & The Revolution", mbid=PRINCE_MBID, file_id=EARLY_ID)
    world.file("The Revolution", mbid=PRINCE_MBID, file_id=LATE_ID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, early)
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_EXACT


# --- rules 2 and 3: strictly higher, and the lead ----------------------------------------------


def test_a_link_only_file_at_100_needs_no_lead_over_a_close_same_name_file(
    world: CandidateWorld,
) -> None:
    """contract.md:314-322 (rule 2: strictly higher; rule 3's either-side lead applies to an
    80-94 link-only winner only). A link-only file at 100 beside a same-name file of another
    work at 92.3 (within 10) auto-matches on the 95 path, at Step A's tier."""
    _, song, _ = _prince(world)
    world.file("Prince", "Poisons")
    reached = world.file("Prince & The Revolution", mbid=PRINCE_MBID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, reached)
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_EXACT


def test_a_close_link_only_file_never_blocks_a_same_name_winner(world: CandidateWorld) -> None:
    """contract.md:321-322 ("A same-name winner is blocked only as today (its own side)") and
    :281-288 (a link-only Step A best at 80 or more is decided locally). The same-name winner
    scores 92.3 and leads its own side's 75 by 17.3; a link-only file of another work scores
    85.7, 6.6 behind. It still auto-matches. Guard (holds today) for the outcome: today Step C
    sees only the same-name files. The no-search part is new: the link-only Step A best is
    85.7, so no MusicBrainz call. The same-name "Venom" (18.2, with a recording MBID) makes
    Step B's reach check (AUD-R031) True on PostgreSQL, so a build that searches here searches
    on both backends; it changes no lead."""
    _, song, _ = _prince(world)
    world.file("Prince", "Venom", recording=VENOM_RECORDING)
    mine = world.file("Prince", "Poisons")
    world.file("Prince", "Poison Ivy")
    world.file("Prince & The Revolution", "Poisoned", mbid=PRINCE_MBID)

    world.run()

    assert world.mb.calls == []
    assert (world.outcome(song), world.shown(song)) == (AUTO, mine)


# --- rule 4: copies of one work -----------------------------------------------------------------


def test_a_lower_link_only_copy_of_the_winners_work_gives_no_lead(world: CandidateWorld) -> None:
    """contract.md:316-318 (the lead comes from a competitor on the winner's own side), :323-329
    (rule 4: copies of one work are one song; a work with no same-name copy is its best
    link-only copy). The link-only winner scores 92.3; the only other file is a copy of its own
    work at 75. That copy is no competitor, so there is no lead: a lone 92.3, review."""
    _, song, _ = _prince(world)
    reached = world.file("Prince & The Revolution", "Poisons", mbid=PRINCE_MBID, work="work-w")
    world.file("The Revolution", "Poison Ivy", mbid=PRINCE_MBID, work="work-w")

    world.run()

    assert world.outcome(song) == LOW
    assert world.shown(song) == reached


def test_link_only_copies_of_one_work_are_one_candidate(world: CandidateWorld) -> None:
    """contract.md:323-328 (rule 4: copies of one work are one song, with no tie; a work with
    no same-name copy is its best-scoring link-only copy, then the file id). Two link-only
    copies of one work score 92.3 ("Poisons"); a link-only file of another work scores 75. As
    one candidate the work leads by 17.3 and auto-matches, showing the copy with the earlier
    id; counted apart, the 0-point gap between the copies would send it to review."""
    _, song, _ = _prince(world)
    early = world.file(
        "Prince & The Revolution",
        "Poisons",
        mbid=PRINCE_MBID,
        work="work-poison",
        file_id=EARLY_ID,
    )
    world.file("The Revolution", "Poisons", mbid=PRINCE_MBID, work="work-poison", file_id=LATE_ID)
    world.file("The Revolution", "Poison Ivy", mbid=PRINCE_MBID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, early)
    assert world.tier(song) == MatchTier.MUSICBRAINZ_ID_EXACT


def test_two_acts_files_of_one_work_are_no_tie(world: CandidateWorld) -> None:
    """contract.md:297-300 (E1 needs files of DIFFERENT works), :323-328 (rule 4). JOHN &
    OLIVIA linked to both acts; each act's file is a copy of one work, at 100. Copies are one
    song: no two-acts tie. The work's best copy by score, then the file id, auto-matches: Olivia's
    (the earlier id), although John's link comes first."""
    name_id, song = _duet(world)
    john = world.artist("john", JOHN_MBID)
    olivia = world.artist("olivia", OLIVIA_MBID)
    world.link(name_id, john, origin=LogNameLinkOrigin.MANUAL)
    world.link(name_id, olivia, strength=90)
    world.file("John", mbid=JOHN_MBID, work="work-w", file_id=LATE_ID)
    early = world.file("Olivia", mbid=OLIVIA_MBID, work="work-w", file_id=EARLY_ID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, early)


def test_a_dropped_link_only_copy_close_behind_blocks_a_link_only_winners_lead(
    world: CandidateWorld,
) -> None:
    """The coordinator's L2 (lock review, 2026-12-27, T2; ask 9): rule 4 drops a link-only copy
    of a work that has a same-name copy, but the dropped copy still counts against a link-only
    winner. The link-only winner scores 92.3 and leads the link-only 75 behind it by 17.3; a
    link-only copy at 85.7 is dropped, since its work has a same-name copy (18.2, "Venom").
    The dropped copy is 6.6 behind the winner, so the winner has no 10-point lead: review
    (AMBIGUOUS_GAP), the winner shown, never the dropped copy."""
    _, song, _ = _prince(world)
    reached = world.file("Prince & The Revolution", "Poisons", mbid=PRINCE_MBID)
    world.file("The Revolution", "Poison Ivy", mbid=PRINCE_MBID)
    world.file("The Revolution", "Poisoned", mbid=PRINCE_MBID, work="work-d")
    world.file("Prince", "Venom", work="work-d")

    world.run()

    assert world.outcome(song) == TIE
    assert world.shown(song) == reached


def test_a_dropped_copy_of_another_act_ties_a_link_only_winner_at_100(
    world: CandidateWorld,
) -> None:
    """The coordinator's L2 (lock review, 2026-12-27, T3), with E1. JOHN & OLIVIA, linked to
    both acts, John's link first. Each act's link-only file is of its own work, at 100; John's
    work also has a same-name copy at 18.2 ("Venom"), so rule 4 drops John's file. It can't win
    and isn't shown, but it still counts against the link-only winner: two linked acts share
    100, a tie in review, showing Olivia's file (the only kept one) although John's link comes
    first."""
    name_id, song = _duet(world)
    world.link(name_id, world.artist("john", JOHN_MBID), origin=LogNameLinkOrigin.MANUAL)
    world.link(name_id, world.artist("olivia", OLIVIA_MBID))
    world.file("John", mbid=JOHN_MBID, work="work-j", file_id=EARLY_ID)
    hers = world.file("Olivia", mbid=OLIVIA_MBID, work="work-o", file_id=LATE_ID)
    world.file("John & Olivia", "Venom", work="work-j")

    world.run()

    assert world.outcome(song) == TIE
    assert world.shown(song) == hers


def test_same_name_copies_of_one_work_still_give_a_same_name_winner_its_lead(
    world: CandidateWorld,
) -> None:
    """Guard (holds today): contract.md:321-322 (a same-name winner is blocked only as today)
    and :355 (rule 6: same-name against same-name as today); rule 4's "as today" for a work's
    same-name copies (contract.md:323-327). Two same-name copies of one work score 92.3 and
    75; a link-only file of another work (18.2, "Venom") is in play. The same-name side is
    decided as today, the lower copy its competitor: a 17.3 lead, auto-match."""
    _, song, _ = _prince(world)
    mine = world.file("Prince", "Poisons", work="work-w")
    world.file("Prince", "Poison Ivy", work="work-w")
    world.file("Prince & The Revolution", "Venom", mbid=PRINCE_MBID)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, mine)


# --- rule 5 leaves a tie a tie -------------------------------------------------------------------


def test_a_line_with_a_rejected_file_keeps_a_tie_a_tie(world: CandidateWorld) -> None:
    """D15(b); contract.md:335-340 (rule 5 applies where the link-only file would auto-match),
    :353 ("A tie stays a tie (rule 1)"). The line has a rejected file on record; a same-name file
    and a link-only file of another work tie at 100. It stays AMBIGUOUS_GAP, not
    REJECTED_FILE_ON_RECORD, the link's file shown (it has the later id)."""
    name_id = world.name("PRINCE")
    world.link(name_id, world.artist("prince", PRINCE_MBID))
    rejected = world.file("Prince", "Venom")
    song = world.song(name_id, rejected=(rejected,))
    world.file("Prince", file_id=EARLY_ID)
    reached = world.file("Prince & The Revolution", mbid=PRINCE_MBID, file_id=LATE_ID)

    world.run()

    assert world.outcome(song) == TIE
    assert world.shown(song) == reached


def test_a_line_with_a_rejected_file_keeps_a_rule_3_review(world: CandidateWorld) -> None:
    """D15(b), D4; contract.md:316-322 (rule 3), :335-340 (rule 5 applies only where the
    link-only file would auto-match). The seed of
    test_a_close_same_name_file_of_another_work_blocks_a_link_only_lead, plus a rejected
    same-name "Venom" on the line: the link-only 92.3 leads its own side's 75, but a same-name
    file of another work scores 85.7, 6.6 behind, so rule 3 sends it to review
    (AMBIGUOUS_GAP). Rule 5 does not turn that into REJECTED_FILE_ON_RECORD."""
    name_id = world.name("PRINCE")
    world.link(name_id, world.artist("prince", PRINCE_MBID))
    rejected = world.file("Prince", "Venom")
    song = world.song(name_id, rejected=(rejected,))
    world.file("Prince", "Poisoned")
    reached = world.file("Prince & The Revolution", "Poisons", mbid=PRINCE_MBID)
    world.file("The Revolution", "Poison Ivy", mbid=PRINCE_MBID)

    world.run()

    assert world.outcome(song) == TIE
    assert world.shown(song) == reached


# --- a link-only file missing from disk (the coordinator's L1) ----------------------------------


def test_a_missing_link_only_file_never_displaces_a_present_same_name_file(
    world: CandidateWorld,
) -> None:
    """The coordinator's L1 (lock review, 2026-12-27, N1a; C16): a link-only file that is
    MISSING from disk is no candidate at all. A missing link-only file tagged with Prince's MBID
    scores 100; present same-name files score 92.3 and 75. The 92.3 file leads by 17.3 and
    auto-matches, as today; counted, the missing file would take the song to a file that isn't
    there. Guard (holds today): today a link-only file is never a candidate."""
    _, song, _ = _prince(world)
    mine = world.file("Prince", "Poisons")
    world.file("Prince", "Poison Ivy")
    world.file("Prince & The Revolution", mbid=PRINCE_MBID, missing=True)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, mine)


def test_a_missing_link_only_file_is_no_candidate_on_the_composed_path() -> None:
    """The coordinator's L1 (lock review, 2026-12-27: "the filter goes in the engine, on both the
    port path and the composed path"). N1a's seed with no candidate port: the rule is composed
    from the other ports, whose MBID read (``get_by_artist_mbid``) takes any file status, so
    the missing link-only file reaches Tier 1 and only the engine can drop it. On the fakes.
    Guard (holds today)."""
    world = FakeCandidateWorld(wire_candidates=False)
    _, song, _ = _prince(world)
    mine = world.file("Prince", "Poisons")
    world.file("Prince", "Poison Ivy")
    world.file("Prince & The Revolution", mbid=PRINCE_MBID, missing=True)

    world.run()

    assert (world.outcome(song), world.shown(song)) == (AUTO, mine)


def test_a_missing_link_only_file_alone_leaves_no_local_file(world: CandidateWorld) -> None:
    """The coordinator's L1 (lock review, 2026-12-27, N1b): a missing link-only file at 100 and
    nothing else. It is no candidate, so the matched name has no local file (NO_LOCAL_FILES)
    and no match row. Guard (holds today)."""
    _, song, _ = _prince(world)
    world.file("Prince & The Revolution", mbid=PRINCE_MBID, missing=True)

    world.run()

    assert world.outcome(song) == NO_LOCAL
    assert world.shown(song) is None


def test_a_missing_link_only_file_does_not_decide_the_song_locally(world: CandidateWorld) -> None:
    """The coordinator's L1 (lock review, 2026-12-27): a missing link-only file doesn't count for
    the local decision either (contract.md:281-288: a link-only Step A best at 80 or more makes
    no MusicBrainz search). A missing link-only file tagged with Prince's MBID scores 100; the
    only present file is a same-name "Venom" (18.2) with a recording MBID and no artist tag,
    so Step B's reach check (AUD-R031) is True on PostgreSQL too. Step B runs: one recording
    search. Guard (holds today): today Step B runs here."""
    _, song, _ = _prince(world)
    world.file("Prince", "Venom", recording=VENOM_RECORDING)
    world.file("Prince & The Revolution", mbid=PRINCE_MBID, missing=True)

    world.run()

    searched = [call.split(":")[:2] for call in world.mb.calls]
    assert searched == [["search_recording", PRINCE_MBID]]
    assert world.outcome(song) == HIDDEN
