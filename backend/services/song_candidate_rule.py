"""The one song-candidate rule's decision between same-name and link-only files (artist model
phase 4.3 PR 2a, SPEC S1, S2, E1, D4, D15(b); C20; AUD-R121).

Tier 1 scores its candidates as today (``identity_matching_service``, which owns the scoring);
this module only decides between them. Words: a file is same-name when its normalized artist
name is the log name's, otherwise link-only. Two files are of one work when both have the same
non-empty ``work_id``; a file with no work is its own work.

1. A tie (D4, E1) goes to review (needs_review / AMBIGUOUS_GAP) when the best score is shared
   by a link-only file and a same-name file of another work, or by files of different works
   whose link groups are non-empty and disjoint (two linked acts), within one step or across
   steps, same-name files included (the coordinator's L3, 2026-12-27). The floor comes first:
   a tie under 56 stays hidden, as today. The shown file is the first linked group's (Tier 1's
   link order), within it a same-name file first, then the MBID-tagged file, then the file id
   (the coordinator's ruling on ask 1, 2026-12-27).
2. A link-only winner needs a strictly higher score than every same-name file.
3. The lead of an 80-94 auto-match is counted on the winner's own side; a link-only winner must
   also lead every same-name file of another work by 10 (the builder's cautious reading of D4).
4. Copies of one work are one song: a link-only copy of a work with a same-name copy is dropped
   (the work is that copy, on its own score), and of a work's link-only copies only the best
   is kept. A dropped copy can't win and isn't shown, but it still counts against a link-only
   winner of another work: as a tie at 95 or more when two linked acts share the score, else
   for the lead (the coordinator's L2, 2026-12-27). Against a same-name winner it counts for
   nothing.
5. D15(b) (Lance, 2026-12-27: "Ask me first (Recommended)"): a line with a rejected file on
   record never auto-matches a link-only winner; it goes to review (REJECTED_FILE_ON_RECORD),
   the file, score and tier kept.
6. Same-name against same-name (one link, or none) stays exactly as today.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from backend.domain.enums import MatchStatus, MatchTier, ReasonCode
from backend.domain.library import LibraryFile
from backend.domain.matching import LinkedGroup
from backend.services.matching_constants import (
    MB_AUTO_LINK_SCORE,
    MB_SCORE_GAP,
    SONG_MIN_PRESENTATION_SCORE,
)
from backend.services.matching_reasons import (
    format_ambiguous_gap,
    format_rejected_file_on_record,
)

if TYPE_CHECKING:
    from backend.services.identity_matching_service import IdentityMatchResult


@dataclass(frozen=True)
class Scored:
    """One candidate as its step scored it: the score ``_score_candidates`` ranks it by, the
    step's tier, the root ids of the links that reach it (empty: by name only), and whether it
    is same-name (under the log name's spelling)."""

    score: float
    file: LibraryFile
    tier: MatchTier
    groups: frozenset[str]
    same_name: bool


@dataclass(frozen=True)
class Sides:
    """What Tier 1 found on each side, for ``decide``.

    ``same`` is today's result over the same-name files (Steps A, B and C, ``_better_of``);
    ``same_scored`` every same-name candidate scored. ``link`` is the result over the link-only
    files kept by ``one_copy_per_work`` (``link_scored``), their lead counted among themselves.
    ``strong`` is the scorer's strong-match threshold; ``rejected`` whether the line has a
    rejected file on record.
    """

    same: IdentityMatchResult | None
    same_scored: Sequence[Scored]
    link: IdentityMatchResult | None
    link_scored: Sequence[Scored]
    groups: Sequence[LinkedGroup]
    strong: float
    rejected: bool


def _work(file: LibraryFile) -> str:
    return file.work_id or f"file:{file.id}"


def _tagged(file: LibraryFile) -> bool:
    return file.audio.artist_mbid is not None or file.audio.album_artist_mbid is not None


def _group_rank(scored: Scored, groups: Sequence[LinkedGroup]) -> int:
    return next((n for n, g in enumerate(groups) if g.root_id in scored.groups), len(groups))


def shown(tied: Sequence[Scored], groups: Sequence[LinkedGroup]) -> Scored:
    """A tie's shown file: the first linked group's; within it a same-name file before a
    link-only one (a link's MBID tags files under other spellings too); then the MBID-tagged
    one, then by id."""
    return min(
        tied,
        key=lambda s: (
            _group_rank(s, groups),
            not s.same_name,
            not _tagged(s.file),
            str(s.file.id),
        ),
    )


def _two_acts(tied: Sequence[Scored]) -> bool:
    """Files of different works reached through non-empty, disjoint link groups (E1)."""
    linked = [s for s in tied if s.groups]
    return any(
        _work(a.file) != _work(b.file) and a.groups.isdisjoint(b.groups)
        for n, a in enumerate(linked)
        for b in linked[n + 1 :]
    )


def tie(
    base: IdentityMatchResult, tied: Sequence[Scored], groups: Sequence[LinkedGroup]
) -> IdentityMatchResult:
    """``base`` as a tie in review, showing the tie's file at the tier of its step."""
    pick = shown(tied, groups)
    return replace(
        base,
        status=MatchStatus.NEEDS_REVIEW,
        tier=pick.tier,
        confidence_score=pick.score,
        library_file_id=pick.file.id,
        work_id=pick.file.work_id or "",
        reason_code=ReasonCode.AMBIGUOUS_GAP,
        reason_detail=format_ambiguous_gap(0.0, MB_SCORE_GAP),
    )


def with_two_acts(
    result: IdentityMatchResult, scored: Sequence[Scored], groups: Sequence[LinkedGroup]
) -> IdentityMatchResult:
    """One step's result, a tie in review when two linked acts share its best score (rule 1);
    a result under the floor is kept, hidden, as today."""
    top = result.confidence_score
    tied = [s for s in scored if s.score == top]
    if top < SONG_MIN_PRESENTATION_SCORE or not _two_acts(tied):
        return result
    return tie(result, tied, groups)


def one_copy_per_work(link_only: Sequence[Scored], same_name: Sequence[Scored]) -> list[Scored]:
    """Rule 4: the link-only candidates that stand for a work, in their ranked order."""
    same_works = {s.file.work_id for s in same_name if s.file.work_id}
    kept: list[Scored] = []
    seen: set[str] = set()
    for scored in link_only:
        work = _work(scored.file)
        if work in same_works or work in seen:
            continue
        seen.add(work)
        kept.append(scored)
    return kept


def with_dropped_copies(
    result: IdentityMatchResult,
    kept: Sequence[Scored],
    link_only: Sequence[Scored],
    groups: Sequence[LinkedGroup],
) -> IdentityMatchResult:
    """The link-only side's auto-match, checked against the copies rule 4 dropped (L2).

    A dropped copy of another work than the winner's that scores higher, or within 10 of an
    80-94 winner, sends it to review (AMBIGUOUS_GAP; a higher copy shows as no lead, 0 points);
    at 95 or more, a dropped copy at the same score makes a tie when any two linked acts share
    that score (rule 1). The shown file stays a kept one.
    """
    if result.status != MatchStatus.AUTO_MATCHED:
        return result
    winner = next(s for s in kept if s.file.id == result.library_file_id)
    kept_ids = {s.file.id for s in kept}
    rivals = [
        s for s in link_only if s.file.id not in kept_ids and _work(s.file) != _work(winner.file)
    ]
    if not rivals:
        return result
    top = result.confidence_score
    best = max(s.score for s in rivals)
    if top >= MB_AUTO_LINK_SCORE and best <= top:
        tied = [s for s in (*kept, *rivals) if s.score == top]
        if best < top or not _two_acts(tied):
            return result
        return tie(result, [s for s in kept if s.score == top], groups)
    gap = top - best
    if gap >= MB_SCORE_GAP:
        return result
    return replace(
        result,
        status=MatchStatus.NEEDS_REVIEW,
        reason_code=ReasonCode.AMBIGUOUS_GAP,
        reason_detail=format_ambiguous_gap(max(gap, 0.0), MB_SCORE_GAP),
    )


def decide(sides: Sides) -> IdentityMatchResult | None:
    """The song's Tier 1 result from both sides (rules 1-5); today's when no link-only file is
    in play."""
    same, link = sides.same, sides.link
    if link is None:
        return same
    if same is None or link.confidence_score > same.confidence_score:
        return _rejected_file_on_record(_link_lead(link, same, sides.strong), sides.rejected)
    if link.confidence_score < same.confidence_score:
        return same
    top = same.confidence_score
    if top < SONG_MIN_PRESENTATION_SCORE:
        return same
    tied = [s for s in (*sides.same_scored, *sides.link_scored) if s.score == top]
    return tie(same, tied, sides.groups)


def _link_lead(
    link: IdentityMatchResult, same: IdentityMatchResult | None, strong: float
) -> IdentityMatchResult:
    """Rule 3: a link-only winner at strong to 94 within 10 of a same-name file goes to review."""
    top = link.confidence_score
    if same is None or not strong <= top < MB_AUTO_LINK_SCORE:
        return link
    gap = top - same.confidence_score
    if gap >= MB_SCORE_GAP or link.reason_code == ReasonCode.AMBIGUOUS_GAP:
        return link
    return replace(
        link,
        status=MatchStatus.NEEDS_REVIEW,
        reason_code=ReasonCode.AMBIGUOUS_GAP,
        reason_detail=format_ambiguous_gap(gap, MB_SCORE_GAP),
    )


def _rejected_file_on_record(result: IdentityMatchResult, rejected: bool) -> IdentityMatchResult:
    """Rule 5 (D15(b)): a link-only auto-match goes to review when a file is on record."""
    if not rejected or result.status != MatchStatus.AUTO_MATCHED:
        return result
    return replace(
        result,
        status=MatchStatus.NEEDS_REVIEW,
        reason_code=ReasonCode.REJECTED_FILE_ON_RECORD,
        reason_detail=format_rejected_file_on_record(result.confidence_score),
    )
