"""What a new automatic match plays inside its work (artist model phase 4.3 PR 2b; SPEC S3, E3,
D6, D18; design C47, C57, C65, M21, M28; AUD-R122).

Pure rules only. Song matching asks ``choose_performance`` (3a S6) once it has decided that a
line of a linked log name auto-matches a file, and stores its answer as it is:

- ``credit`` or ``shared_artist`` with one performance: stored on the match, so the line plays
  it at once, with no Apply (D18 ask 7: "Play it right away").
- ``default``: nothing is stored; the line follows the work's default performance (M28).
- ``no_performer``: no performance of the work shares an artist with the line, so the line goes
  to review as ``needs_review`` / ``NO_PERFORMANCE_BY_PERFORMER``, same-name files included
  (D6, M21: never another act's cover, E3).
- A tie, or a line whose title names a version (C57), stores nothing. Its default decides: when
  the default shares an artist with the line, the line takes the normal path; otherwise it goes
  to the same review (D18 ask 8: "Send to my review").
- The matched file has no work, or its work has no performances: the same review (D18 ask 9).
  A work with no default (in song matching, no master and no present file to pick, SPEC D19)
  stores nothing (M28).

A line whose name has no active link is not asked (E5), nor is any line before
``library.performances_built`` is set (D18 ask 9): the caller passes no work then.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from backend.domain.credit_picks import WorkCredits, names_a_version
from backend.domain.performances import PerformanceReason, choose_performance


class MatchPerformanceOutcome(StrEnum):
    """What the auto-match does with ``choose_performance``'s answer."""

    STORE = "store"  # the match stores ``performance_id``
    NORMAL = "normal"  # nothing is stored: the work's default plays
    REVIEW = "review"  # needs_review / NO_PERFORMANCE_BY_PERFORMER


@dataclass(frozen=True)
class MatchPerformance:
    outcome: MatchPerformanceOutcome
    performance_id: UUID | None = None
    # The answer that decided it (None when the file had no work or no performances).
    reason: PerformanceReason | None = None


_NORMAL = MatchPerformance(MatchPerformanceOutcome.NORMAL)


def _shares_an_artist(
    performance_id: UUID,
    work: WorkCredits,
    line: frozenset[str],
    primary_of: Mapping[str, str],
) -> bool:
    """Whether *performance_id*'s credit shares an artist with the line, as merge primaries."""
    for performance in work.performances:
        if performance.id == performance_id:
            return bool(frozenset(primary_of.get(a, a) for a in performance.artists) & line)
    return False


def performance_for_match(
    line_artists: frozenset[str],
    version_text: str | None,
    work: WorkCredits | None,
    primary_of: Mapping[str, str],
) -> MatchPerformance:
    """What an auto-matched line of a linked name stores, or that it goes to review.

    *line_artists* are the catalog artists of the log name's active links; *work* is the
    matched file's work with its performances and default, None when the file has no work.
    """
    if work is None or not work.performances:
        return MatchPerformance(MatchPerformanceOutcome.REVIEW)
    if work.default_performance_id is None:
        return _NORMAL
    choice = choose_performance(
        line_artists, work.performances, work.default_performance_id, primary_of=primary_of
    )
    if choice.reason == PerformanceReason.DEFAULT:
        return MatchPerformance(MatchPerformanceOutcome.NORMAL, reason=choice.reason)
    if choice.reason == PerformanceReason.NO_PERFORMER:
        return MatchPerformance(MatchPerformanceOutcome.REVIEW, reason=choice.reason)
    if choice.performance_id is None or names_a_version(version_text):
        line = frozenset(primary_of.get(a, a) for a in line_artists)
        if _shares_an_artist(work.default_performance_id, work, line, primary_of):
            return MatchPerformance(MatchPerformanceOutcome.NORMAL, reason=choice.reason)
        return MatchPerformance(MatchPerformanceOutcome.REVIEW, reason=choice.reason)
    return MatchPerformance(MatchPerformanceOutcome.STORE, choice.performance_id, choice.reason)
