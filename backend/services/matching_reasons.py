"""UI formatters for why a match is in NEEDS_REVIEW state.

`ReasonCode` lives in `backend.domain.enums` (domain → services would be a
layering violation). It is re-exported here so existing imports keep working;
new code should import it from `backend.domain.enums` directly.

`reason_detail` strings are for curators only. They may include dynamic values
(score, gap). Keep them in this module so strategies never inline f-strings.
"""

from __future__ import annotations

import math

from backend.domain.enums import LogNameLinkOrigin, MatchTier, ReasonCode

__all__ = [
    "ReasonCode",
    "format_ambiguous_gap",
    "format_deferred_retry",
    "format_low_confidence",
    "format_mb_unavailable",
    "format_title_scores_disagree",
    "suggestion_reason",
]


def _round_half_up(value: float) -> int:
    # f"{x:.0f}" uses banker's rounding (72.5 -> 72). Curator-facing percentages
    # should round half away from zero. Scores/gaps are non-negative so
    # floor(x + 0.5) is sufficient.
    return math.floor(value + 0.5)


def format_low_confidence(score: float) -> str:
    return f"Score {_round_half_up(score)}% \u2014 below confidence threshold"


def format_ambiguous_gap(gap: float, threshold: float) -> str:
    return (
        f"Top candidates within {_round_half_up(gap)} points "
        f"(gap < {_round_half_up(threshold)} required)"
    )


def suggestion_reason(origin: str, tier: str | None, score: int) -> str:
    # Why the Resolution Center shows a suggested link (phase 1c S8), from the link's origin
    # and the tier of its evidence: a fuzzy link migration 0045 demoted (M22), or the
    # matcher's answer under 95 (C35).
    if origin == LogNameLinkOrigin.LEGACY:
        return "Was linked automatically by a close name; now a suggestion to confirm"
    if tier == MatchTier.MUSICBRAINZ_API:
        return "Found by a MusicBrainz search for the name"
    if tier == MatchTier.NORMALIZATION and score >= 100:
        return "Same name as this artist, and as others: pick the right one"
    if tier == MatchTier.NORMALIZATION:
        return "Close name in the catalog"
    return "Suggested automatically"


def format_deferred_retry() -> str:
    # The detail of a DEFERRED_RETRY line. Only the retired artist stage's cascade deferred
    # lines (phase 4.3, AUD-R116), so only rows an older run wrote carry it; the artist
    # task's reset rewinds them at the playlist's next run.
    return "Unresolved across all matching tiers — deferred for retry on next playlist"


def format_mb_unavailable() -> str:
    # Song matching's Step B could not reach MusicBrainz (AUD-R028, D16). Every re-check rewinds
    # a deferred song, whatever its artist.
    return "MusicBrainz unavailable — deferred for retry at the next re-check"


def format_title_scores_disagree(today_score: float, v11_score: float) -> str:
    # Trial mode (AUD-R100): the card shows V11.1's pick; a song V11.1 alone hides is hidden
    # with this detail (AUD-R101).
    return (
        f"Title scorers disagree — today's {_round_half_up(today_score)}%, "
        f"V11.1 {_round_half_up(v11_score)}%"
    )


def format_name_rejected(score: float) -> str:
    # Tier 2 would auto-match the song, but its log name is auto_rejected or manual_rejected
    # (phase 4.3 R-1, "Hold for review", "Do the recommended"): the curator decides it.
    return f"Score {_round_half_up(score)}% — artist name rejected, held for your review"


def format_name_rejected_file_removed() -> str:
    # A held song's missing file was deleted, from Missing Files or by the after-scan purge
    # (phase 4.3 R-1; Lance 2026-12-24: "Keep the hold"): it has no score now, and stays held
    # for the curator.
    return "File removed — artist name rejected, held for your review"


def format_rejected_file_on_record(score: float) -> str:
    # A line with a rejected file on record never auto-matches a file reached only through a
    # link (phase 4.3 PR 2a, D15(b); Lance 2026-12-27: "Ask me first"): the curator decides it.
    return f"Score {_round_half_up(score)}% — a file was rejected for this song, check this one"


def format_no_performance_by_performer(score: float) -> str:
    # The line's act has no performance of the matched work that plays by itself (phase 4.3 PR
    # 2b, SPEC S3, E3, D6, D18; M21: never another act's cover): the curator decides it.
    return f"Score {_round_half_up(score)}% — no recording by this artist, check the performer"


def format_link_rejected(artist_name: str) -> str:
    # The matcher's match is held back (phase 1b S4, C19): the curator rejected this link, so
    # the name waits in review for them instead of being matched again.
    return f"Matched {artist_name}, a link you rejected — waiting for your decision"


def format_placeholder_refused(artist_name: str) -> str:
    # The matcher's answer is a MusicBrainz special-purpose artist (phase 1c S5, E3; C7), which
    # is never linked: the name waits in review for a real artist.
    return f"Matched {artist_name}, a placeholder, not a performer — not linked"


def format_listed_name() -> str:
    # The name is on the not-an-artist list (phase 1c S6, E3; C7): the matcher never matches it.
    return "On the not-an-artist list — never matched"
