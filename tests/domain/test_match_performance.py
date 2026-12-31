"""``performance_for_match``: what a new automatic match of a linked name does with
``choose_performance``'s answer (artist model phase 4.3 PR 2b; SPEC S3, E3, D6, D18; M21, M28;
AUD-R122). The run end to end is ``tests/integration/test_match_stores_performance_pg.py``."""

from __future__ import annotations

from uuid import UUID

from backend.domain.credit_picks import WorkCredits
from backend.domain.match_performance import (
    MatchPerformance,
    MatchPerformanceOutcome,
    performance_for_match,
)
from backend.domain.performances import CreditedPerformance, PerformanceReason

ALICE, BOB, CAROL, DAVE = "alice", "bob", "carol", "dave"
P1 = UUID("00000000-0000-4000-8000-000000000001")
P2 = UUID("00000000-0000-4000-8000-000000000002")
P3 = UUID("00000000-0000-4000-8000-000000000003")

STORE = MatchPerformanceOutcome.STORE
NORMAL = MatchPerformanceOutcome.NORMAL
REVIEW = MatchPerformanceOutcome.REVIEW


def work(default: UUID | None, *performances: tuple[UUID, set[str]]) -> WorkCredits:
    return WorkCredits(
        work_id="w",
        default_performance_id=default,
        performances=tuple(CreditedPerformance(p, frozenset(a)) for p, a in performances),
    )


def answer(
    line: set[str],
    credits: WorkCredits | None,
    version: str | None = None,
    primary_of: dict[str, str] | None = None,
) -> MatchPerformance:
    return performance_for_match(frozenset(line), version, credits, primary_of or {})


def test_credit_is_stored() -> None:
    assert answer({ALICE, BOB}, work(P1, (P1, {ALICE}), (P2, {ALICE, BOB}))) == MatchPerformance(
        STORE, P2, PerformanceReason.CREDIT
    )


def test_shared_artist_is_stored() -> None:
    got = answer({ALICE, BOB}, work(P1, (P1, {CAROL}), (P2, {ALICE, DAVE})))
    assert got == MatchPerformance(STORE, P2, PerformanceReason.SHARED_ARTIST)


def test_default_stores_nothing() -> None:
    assert answer({ALICE}, work(P1, (P1, {ALICE}), (P2, {ALICE, BOB}))).outcome == NORMAL


def test_cover_never_crosses() -> None:
    """E3: the other act's default is never what the line plays."""
    got = answer({ALICE}, work(P1, (P1, {CAROL}), (P2, {ALICE})))
    assert got == MatchPerformance(STORE, P2, PerformanceReason.CREDIT)


def test_no_performer_reviews() -> None:
    got = answer({ALICE}, work(P1, (P1, {CAROL})))
    assert got == MatchPerformance(REVIEW, None, PerformanceReason.NO_PERFORMER)


def test_tie_follows_the_default() -> None:
    """Ask 8: a tie stores nothing; the act's own default plays, another act's goes to review."""
    own = work(P1, (P1, {ALICE, DAVE}), (P2, {ALICE}), (P3, {BOB}))
    other = work(P1, (P1, {CAROL}), (P2, {ALICE}), (P3, {BOB}))
    assert answer({ALICE, BOB}, own).outcome == NORMAL
    assert answer({ALICE, BOB}, other).outcome == REVIEW


def test_version_line_stores_nothing() -> None:
    """C57: a title naming a version stores nothing; the default decides (ask 8)."""
    own = work(P1, (P1, {ALICE}), (P2, {ALICE, BOB}))
    other = work(P1, (P1, {CAROL}), (P2, {ALICE}))
    assert answer({ALICE, BOB}, own, version="live").outcome == NORMAL
    assert answer({ALICE}, other, version="live").outcome == REVIEW


def test_title_words_are_no_version() -> None:
    """Bracketed words that read as no version (the Unmapped page's rule) don't stop a store."""
    got = answer({ALICE}, work(P1, (P1, {CAROL}), (P2, {ALICE})), version="feat. bob")
    assert got.outcome == STORE


def test_no_work_or_no_performances_reviews() -> None:
    """Ask 9."""
    assert answer({ALICE}, None) == MatchPerformance(REVIEW)
    assert answer({ALICE}, work(None)) == MatchPerformance(REVIEW)


def test_no_master_stores_nothing() -> None:
    """Ask 9 (M28): no default performance, nothing stored."""
    assert answer({ALICE}, work(None, (P1, {CAROL}), (P2, {ALICE}))) == MatchPerformance(NORMAL)


def test_merges_compare_as_primaries() -> None:
    """A line linked to a merged member shares an artist with its primary's performance."""
    primary_of = {"alice-solo": ALICE}
    got = answer({"alice-solo"}, work(P1, (P1, {CAROL}), (P2, {ALICE})), primary_of=primary_of)
    assert got.outcome == STORE and got.performance_id == P2
    tie = work(P1, (P1, {ALICE, DAVE}), (P2, {ALICE}), (P3, {BOB}))
    tied = answer({"alice-solo", BOB}, tie, primary_of=primary_of)
    assert tied.outcome == NORMAL
