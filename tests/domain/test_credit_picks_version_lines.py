"""Which Credit picks lines are version lines (performances phase 3a SPEC S8, C65; versions
phase 2b S10; the drift audit's D2, 2026-12-01).

S8 lists a line apart for a per-line pick when it names a version "recognised by
``read_log_version``: the Unmapped page's predicate". That page reads a text as a version when it
reads as neither title words nor the original (``version_pages.reads_as_version``; #248's
question C: an original is never on the Unmapped page). 2b S10's ``read_log_version`` reads
"Album Version", "LP Version", "Studio Version" and "Original Mix" as the original.

So a duet line naming the original is an ordinary ``credit`` proposal, on the list Lance applies
in one go, and a tie naming it is a ``tie``; a line naming a real version ("live") is still a
``version_line``. The reader's first matching rule decides, so "live album version" and
"remastered album version" are versions: the live and remaster rules come before the album
version one.

Texts are as ``track_identities.version_text`` holds them: the trailing bracket groups,
lowercased, brackets dropped (C59).
"""

from __future__ import annotations

from uuid import UUID

import pytest

from backend.domain.credit_picks import (
    LineCredit,
    ProposalAnswer,
    ProposalKind,
    WorkCredits,
    names_a_version,
    propose,
)
from backend.domain.log_version_reader import read_log_version
from backend.domain.performances import CreditedPerformance, PerformanceReason
from backend.domain.version_pages import reads_as_version

BON_JOVI = "artist-bon-jovi"
NETTLES = "artist-nettles"

SOLO = UUID(int=1)  # the default: the master's performance, Bon Jovi alone
DUET = UUID(int=2)  # Bon Jovi with Jennifer Nettles
DUET_TWO = UUID(int=3)  # a second duet recording, crediting the same two
MATCH = UUID(int=10)
LINE = UUID(int=20)

ORIGINALS = [
    "album version",
    "lp version",
    "studio version",
    "original mix",
    "original version",
    "original recording",
]
# The last two name an album version too, but an earlier rule (live, remaster) reads them first.
VERSIONS = [
    "live",
    "acoustic",
    "remastered",
    "radio edit",
    "demo",
    "live album version",
    "remastered album version",
]
TITLE_WORDS = ["i'm special"]


def _work(*performances: CreditedPerformance) -> WorkCredits:
    solo = CreditedPerformance(SOLO, frozenset({BON_JOVI}))
    return WorkCredits("work-home", SOLO, (solo, *performances))


DUET_WORK = _work(CreditedPerformance(DUET, frozenset({BON_JOVI, NETTLES})))
TIED_WORK = _work(
    CreditedPerformance(DUET, frozenset({BON_JOVI, NETTLES})),
    CreditedPerformance(DUET_TWO, frozenset({BON_JOVI, NETTLES})),
)


def _duet_line(version_text: str | None) -> LineCredit:
    return LineCredit(
        identity_id=LINE,
        match_id=MATCH,
        stored_performance_id=None,
        work_id="work-home",
        version_text=version_text,
        artists=frozenset({BON_JOVI, NETTLES}),
    )


def _answer(version_text: str | None, work: WorkCredits = DUET_WORK) -> ProposalAnswer | None:
    return propose(_duet_line(version_text), work, primary_of={})


# --- the original is not a version ----------------------------------------------------------------


@pytest.mark.parametrize("text", ORIGINALS)
def test_a_duet_line_naming_the_original_is_a_credit_proposal(text: str) -> None:
    """2b S10: "(Album Version)" and the like read as the original, so the line goes on the main
    list with the duet chosen, as an untagged-version line does."""
    assert _answer(text) == ProposalAnswer(
        MATCH, ProposalKind.CREDIT, PerformanceReason.CREDIT, DUET, (DUET,)
    )


@pytest.mark.parametrize("text", ORIGINALS)
def test_a_tie_naming_the_original_is_a_tie(text: str) -> None:
    """Two duet performances tie: the line is a tie, not a version line."""
    answer = _answer(text, TIED_WORK)

    assert answer is not None
    assert (answer.kind, answer.performance_id) == (ProposalKind.TIE, None)
    assert sorted(answer.candidates) == [DUET, DUET_TWO]


# --- what stays as it was -------------------------------------------------------------------------


@pytest.mark.parametrize("text", VERSIONS)
def test_a_duet_line_naming_a_version_is_still_a_version_line(text: str) -> None:
    assert _answer(text) == ProposalAnswer(
        MATCH, ProposalKind.VERSION_LINE, PerformanceReason.CREDIT, None, (DUET,)
    )


@pytest.mark.parametrize("text", [None, *TITLE_WORDS])
def test_a_line_with_no_version_or_title_words_is_a_credit_proposal(text: str | None) -> None:
    assert _answer(text) == ProposalAnswer(
        MATCH, ProposalKind.CREDIT, PerformanceReason.CREDIT, DUET, (DUET,)
    )


# --- one predicate --------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [*ORIGINALS, *VERSIONS, *TITLE_WORDS, "original", ""])
def test_credit_picks_reads_a_version_as_the_unmapped_page_does(text: str) -> None:
    """S8: the version-line test is the Unmapped page's predicate, text for text."""
    assert names_a_version(text) is reads_as_version(read_log_version(text))


def test_no_version_text_names_no_version() -> None:
    assert names_a_version(None) is False
