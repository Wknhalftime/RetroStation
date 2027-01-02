from __future__ import annotations

import asyncio
import json
from typing import Annotated, Any, Literal
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, status
from psycopg import AsyncConnection
from pydantic import BaseModel, Field

from backend.config import get_settings
from backend.db.repositories.artist_merges import MERGE_ROOTS_CTE
from backend.dependencies import (
    get_artist_resolution_repos,
    get_current_token,
    get_db_connection,
    get_mb_client,
    get_song_decision_repos,
)
from backend.domain.artist_cascade import CascadeCounts
from backend.domain.enums import CascadeAction, LogNameLinkState, MatchStatus, ReasonCode
from backend.domain.matching import (
    NAME_HOLD_STATUSES,
    ListedLogNameError,
    LogNameNotFoundError,
    LogNameNotUnmatchableError,
    MusicBrainzUnavailableError,
    PlaceholderArtistError,
    RecheckNotQueuedError,
)
from backend.domain.system import MusicBrainzHoldError, StorageUnavailableError
from backend.services.artist_resolution_service import (
    ArtistResolutionRepos,
    cascade_preview,
    list_not_an_artist,
    match_by_hand,
    reject_by_hand,
    unlist_not_an_artist,
    unmatch,
)
from backend.services.identity_resolution_service import (
    IdentityNotFoundError,
    LibraryFileNotFoundError,
    SongDecisionRepos,
    SongNotRejectableError,
    SuggestionRequiredError,
    match_song_by_hand,
    recalculate_for_work_sync,
    reject_song_suggestion,
    unmatch_song,
)
from backend.services.matching_constants import (
    QUICK_REVIEW_MIN_SCORE,
    SONG_MIN_PRESENTATION_SCORE,
)
from backend.services.matching_reasons import suggestion_reason
from backend.services.mb_client import MusicBrainzClientProtocol
from backend.services.musicbrainz_search_service import search_artists_by_name
from backend.services.repository_factory import recalc_repos
from backend.tasks.identity_matching_tasks import identity_matching_task
from backend.tasks.matching_recheck_tasks import queue_recheck_all, recheck_linked_songs_task

logger = structlog.get_logger()

router = APIRouter()

DbConn = Annotated[AsyncConnection[Any], Depends(get_db_connection)]
Token = Annotated[str, Depends(get_current_token)]
MbClient = Annotated[MusicBrainzClientProtocol, Depends(get_mb_client)]
# The artist Resolve and Unmatch write on the request's one sync connection (C75).
ResolutionRepos = Annotated[ArtistResolutionRepos, Depends(get_artist_resolution_repos)]
# A song's Resolve, Reject and Unmatch write on the request's one sync connection (C75).
SongDecisions = Annotated[SongDecisionRepos, Depends(get_song_decision_repos)]

# Statuses that are eligible for the review queue
_QUEUE_STATUSES: list[str] = [MatchStatus.NEEDS_REVIEW.value, MatchStatus.PENDING.value]


_USER_UNMATCHED: str = ReasonCode.USER_UNMATCHED.value
_LIBRARY_FILE_REMOVED: str = ReasonCode.LIBRARY_FILE_REMOVED.value
# Held for review because its name is rejected (phase 4.3 R-1): likely with or without a score,
# as a held song whose file was deleted has none (Lance 2026-12-24: "Keep the hold").
_NAME_REJECTED: str = ReasonCode.NAME_REJECTED.value


def _sql_in_list(statuses: tuple[MatchStatus, ...]) -> str:
    """Quoted, comma-joined enum values for a trusted SQL ``IN (...)`` list."""
    return ", ".join(f"'{status.value}'" for status in statuses)


# Interpolated into _QUEUE_BUCKET_CTE (trusted enum values, never user input).
_MATCHED_ARTIST_STATUSES_SQL: str = _sql_in_list(
    (MatchStatus.AUTO_MATCHED, MatchStatus.MANUAL_MATCHED)
)
_REJECTED_SONG_STATUSES_SQL: str = _sql_in_list(
    (MatchStatus.AUTO_REJECTED, MatchStatus.MANUAL_REJECTED)
)
# A rejected name: the statuses under which its songs are held for review (phase 4.3 R-1).
_REJECTED_NAME_STATUSES_SQL: str = _sql_in_list(NAME_HOLD_STATUSES)
_MANUAL_MATCHED: str = MatchStatus.MANUAL_MATCHED.value
# A name whose suggestions make it likely (phase 1c S8): one still in review.
_REVIEW_ARTIST_STATUSES_SQL: str = _sql_in_list((MatchStatus.PENDING, MatchStatus.NEEDS_REVIEW))

# A name on the not-an-artist list (phase 1c S6, C7), by its exact cleaned name.
_LISTED_SQL = """EXISTS (SELECT 1 FROM log_name_placeholders ph
                 WHERE ph.normalized_name = ba.normalized_name)"""

_ACTIVE_LINK: str = LogNameLinkState.ACTIVE.value

# The queue's proposal mask, link part (phase 4.3 PR 2a, R7, SPEC S1, C31; AUD-R121): the
# match row's file ``lf`` is reached by an ACTIVE link of the song's own name ``ba``, through
# the link artist's merge group (M33: its root and every member). Reached by tag (the file's
# artist or album-artist MBID is a member's) or by credit (a performance of the file's work
# credits a member, by artist id, or by MBID on a credit with no artist id). Read at request
# time, so a demoted or unmerged link masks a standing proposal at once (D9); for a matched
# name the re-check the click queues then replaces it (AUD-R123). Whatever the song's, the
# name's or the file's status, uncapped. A blank MBID reaches nothing. Reads
# ``merge_roots`` (MERGE_ROOTS_CTE). No binds. The same rule as the candidate read's link part
# (PgSongCandidateRepository.candidates_for).
_LINK_REACHES_FILE_SQL = f"""EXISTS (
            SELECT 1
              FROM log_name_links lnl
              CROSS JOIN LATERAL (
                  SELECT COALESCE((SELECT mr.primary_id FROM merge_roots mr
                                    WHERE mr.artist_id = lnl.artist_id),
                                  lnl.artist_id) AS id
              ) grp_root
              CROSS JOIN LATERAL (
                  SELECT grp_root.id AS artist_id
                  UNION ALL
                  SELECT mr.artist_id FROM merge_roots mr WHERE mr.primary_id = grp_root.id
              ) grp_member
              JOIN artists grp ON grp.id = grp_member.artist_id
             WHERE lnl.broadcast_artist_id = ba.id
               AND lnl.state = '{_ACTIVE_LINK}'
               AND ((TRIM(grp.mbid) <> ''
                     AND (grp.mbid = lf.artist_mbid OR grp.mbid = lf.album_artist_mbid))
                    OR EXISTS (
                        SELECT 1
                          FROM performances perf
                          JOIN performance_credits pc ON pc.performance_id = perf.id
                         WHERE perf.work_id = lf.work_id
                           AND (pc.artist_id = grp.id
                                OR (pc.artist_id IS NULL
                                    AND TRIM(grp.mbid) <> '' AND pc.mbid = grp.mbid)))))"""

# The names the review queue shows. Surface artists in four cases:
#   1) The artist itself is review-relevant (PENDING / NEEDS_REVIEW), or
#   2) The artist is resolved (e.g. AUTO_MATCHED) but at least one child
#      track_identity is review-relevant. Without (2), a curator has no
#      way to reach a NEEDS_REVIEW child whose parent the matcher already
#      resolved (the Saliva/"Your Disease" visibility bug, fix #45), or
#   3) The artist is matched and has a song the matcher or the curator
#      rejected -- nothing to review, so never likely: it stays reachable
#      behind 'Show N artists with no likely match' (spec 2026-10-13 R7,
#      AUD-R029), or
#   4) The artist is rejected and has a song the curator matched by hand
#      (manual_matched only; the undo gap, AUD-R120, Lance 2026-12-26: "Yes,
#      in the fold"). Approving the last song held under a rejected name
#      (phase 4.3 R-1) would otherwise take the name, and the Unmatch its
#      TitlePanel offers for that song, out of the queue. Never likely, as in
#      (3): a name listed only for this is not in review and has no song in
#      review, so nothing below makes it likely and it waits behind the same
#      toggle. A song the matcher
#      matched lists no rejected name: its panel would have nothing to undo.
# Never a name on the not-an-artist list, which the list hides (phase 1c S6).
# The identity_best CTE below independently filters identities to
# _QUEUE_STATUSES, so a resolved parent pulled in only by (2), (3) or (4)
# still produces the correct triage bucket (its resolved siblings do not
# inflate the headline). Binds: _QUEUE_STATUSES twice.
_REVIEW_NAMES_SQL = f"""(ba.match_status = ANY(%s)
        OR EXISTS (
            SELECT 1 FROM track_identities ti
            WHERE ti.broadcast_artist_id = ba.id
              AND ti.match_status = ANY(%s)
        )
        OR (ba.match_status IN ({_MATCHED_ARTIST_STATUSES_SQL})
            AND EXISTS (
                SELECT 1 FROM track_identities ti
                WHERE ti.broadcast_artist_id = ba.id
                  AND ti.match_status IN ({_REJECTED_SONG_STATUSES_SQL})
            ))
        OR (ba.match_status IN ({_REJECTED_NAME_STATUSES_SQL})
            AND EXISTS (
                SELECT 1 FROM track_identities ti
                WHERE ti.broadcast_artist_id = ba.id
                  AND ti.match_status = '{_MANUAL_MATCHED}'
            )))
      AND NOT {_LISTED_SQL}"""

# The names the placeholder view shows (phase 1c S9): every listed name, whatever its status
# and songs, so one can be taken off the list later. No binds.
_PLACEHOLDER_NAMES_SQL = _LISTED_SQL


def _queue_bucket_cte(names_sql: str) -> str:
    """The CTE chain for the /queue endpoint, over the names *names_sql* selects (the review
    queue's or the placeholder view's). Materialises the artist-level triage bucket in SQL
    so the bucket filter, LIMIT/OFFSET pagination, and the `total` count all reference the
    same filtered set. Thresholds come from matching_constants (single source of truth); the
    f-string interpolates trusted module-level ints and enum values, never user input."""
    return f"""
artist_base AS (
    -- The search predicate sits here (vs. the page query) so pagination,
    -- the `total` window count, and the empty-page count fallback all see
    -- the same filtered artist set. Special LIKE chars in the user's term
    -- (percent, underscore, and the bang we use as the escape marker) are
    -- pre-escaped by _normalize_search; the ESCAPE '!' clause then makes
    -- them match literally.
    -- has_suggestion: a name in review holds a suggested link (phase 1c S4, S8), which
    -- makes it likely below, so the default view shows it. A matched name's leftover
    -- suggestions do not (R7 keeps such a name unlikely).
    SELECT id, original_name, normalized_name, match_status,
           reason_code, reason_detail, created_at,
           ba.match_status IN ({_REVIEW_ARTIST_STATUSES_SQL})
           AND EXISTS (SELECT 1 FROM log_name_links l
                       WHERE l.broadcast_artist_id = ba.id AND l.state = 'suggested')
               AS has_suggestion
    FROM broadcast_artists ba
    WHERE {names_sql}
      AND (%s::text IS NULL OR ba.original_name ILIKE '%%' || %s || '%%' ESCAPE '!')
),
identity_best AS (
    -- Mirrors _artist_bucket_from_identities: only review-relevant identities
    -- contribute to the artist bucket so resolved children (AUTO_MATCHED,
    -- MANUAL_*, *_REJECTED) cannot inflate the headline.
    SELECT DISTINCT ON (ti.id)
           ti.id AS identity_id,
           ti.broadcast_artist_id,
           ti.reason_code,
           m.confidence_score
    FROM track_identities ti
    LEFT JOIN matches m ON m.identity_id = ti.id
    WHERE ti.broadcast_artist_id IN (SELECT id FROM artist_base)
      AND ti.match_status = ANY(%s)
    ORDER BY ti.id,
             m.confidence_score DESC NULLS LAST,
             m.created_at       DESC NULLS LAST,
             m.id               DESC NULLS LAST
),
artist_bucket AS (
    SELECT a.id,
           CASE
               WHEN bool_or(ib.confidence_score >= {QUICK_REVIEW_MIN_SCORE})
                   THEN 'quick_review'
               WHEN bool_or(ib.confidence_score >= {SONG_MIN_PRESENTATION_SCORE}
                            AND ib.confidence_score < {QUICK_REVIEW_MIN_SCORE})
                   THEN 'needs_attention'
               ELSE 'blocked'
           END AS bucket,
           -- Likely = worth a curator's time by default: a review item with a
           -- guess at the presentation floor, one released by deleting its missing
           -- library file (no score, spec C2), one held for review because its name is
           -- rejected (phase 4.3 R-1; with no score once its file is deleted), an artist
           -- the curator unmatched, or a name with a suggested link to confirm (phase 1c
           -- S8: a change may widen the curator's review, never hide it).
           -- A song the curator rejected is manual_rejected and out of the main list
           -- (its artist stays reachable behind the no-likely-match toggle, R7)
           -- until a re-check (AUD-R029, spec 2026-10-13 R4).
           COALESCE(bool_or(ib.confidence_score >= {SONG_MIN_PRESENTATION_SCORE}
                            OR ib.reason_code IN ('{_LIBRARY_FILE_REMOVED}',
                                                  '{_NAME_REJECTED}')), FALSE)
               OR COALESCE(bool_or(a.reason_code = '{_USER_UNMATCHED}'), FALSE)
               OR COALESCE(bool_or(a.has_suggestion), FALSE)
               AS likely
    FROM artist_base a
    LEFT JOIN identity_best ib ON ib.broadcast_artist_id = a.id
    GROUP BY a.id
)
"""


_QUEUE_BUCKET_CTE = _queue_bucket_cte(_REVIEW_NAMES_SQL)
_PLACEHOLDER_BUCKET_CTE = _queue_bucket_cte(_PLACEHOLDER_NAMES_SQL)


# The page's suggested links of each name (phase 1c S8), best first: strength, then the
# oldest. The tier is the evidence's own, or the copied row's for a demoted link (C50). A
# stub enrichment has not named yet (its name is its MBID) shows the MusicBrainz hit's
# name, which the suggestion's evidence keeps.
_CANDIDATES_SQL = """(
    SELECT COALESCE(json_agg(json_build_object(
               'artist_id', ar.id, 'mbid', ar.mbid,
               'name', CASE WHEN ar.name = ar.mbid
                            THEN COALESCE(l.evidence ->> 'target_name', ar.name)
                            ELSE ar.name END,
               'disambiguation', CASE WHEN ar.name = ar.mbid
                                      THEN l.evidence ->> 'target_disambiguation'
                                      ELSE ar.disambiguation END,
               'score', l.strength,
               'origin', l.origin,
               'tier', COALESCE(l.evidence ->> 'tier', l.evidence -> 'legacy' ->> 'tier'))
           ORDER BY l.strength DESC, l.created_at, l.id), '[]'::json)
      FROM log_name_links l
      JOIN artists ar ON ar.id = l.artist_id
     WHERE l.broadcast_artist_id = filtered.id AND l.state = 'suggested')"""


def _suggested_links(raw: object) -> list[SuggestedLink]:
    """The page query's ``candidates`` as typed suggested links, with their reason."""
    rows = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(rows, list):
        return []
    return [
        SuggestedLink(
            artist_id=row["artist_id"],
            mbid=row["mbid"],
            name=row["name"],
            disambiguation=row["disambiguation"],
            score=row["score"],
            reason=suggestion_reason(row["origin"], row["tier"], row["score"]),
        )
        for row in rows
    ]


TriageBucket = Literal["quick_review", "needs_attention", "blocked"]


# Sort modes for the queue endpoint. Mapped to a static ORDER BY clause —
# values are inlined into the page-query f-string, so any new mode added here
# must be a trusted SQL fragment, never user input.
QueueSort = Literal["created_at", "name"]

_SORT_CLAUSES: dict[str, str] = {
    "created_at": "ORDER BY created_at, id",
    "name": "ORDER BY LOWER(original_name), id",
}


# Pre-escape characters that ILIKE treats as metacharacters so a user's literal
# `%`, `_`, or `!` matches itself rather than acting as a wildcard / escape
# trigger. Pairs with `ESCAPE '!'` in the artist_base predicate. `!` is chosen
# over `\` to sidestep PostgreSQL's standard_conforming_strings ambiguity for
# backslash literals — `'!' ` is the same single character regardless of mode.
def _normalize_search(raw: str | None) -> str | None:
    if raw is None:
        return None
    trimmed = raw.strip()
    if not trimmed:
        return None
    return trimmed.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def _compute_triage_bucket(score: float | None) -> TriageBucket:
    """Single canonical song triage implementation. Import and test directly — never
    reimplement.

    score < SONG_MIN_PRESENTATION_SCORE is "blocked": nothing useful to show. The matcher
    auto-rejects such songs (AUD-R022 D6), so a blocked review song has no score (orphan,
    missing match record, unmatched, file removed, deferred) or an old row from before the
    floor. Songs have no mid-band auto-match (D12): every 56-64 song is "needs_attention",
    whatever its lead over the runner-up.
    """
    if score is None or score < SONG_MIN_PRESENTATION_SCORE:
        return "blocked"
    if score >= QUICK_REVIEW_MIN_SCORE:
        return "quick_review"
    return "needs_attention"


def _artist_bucket_from_identities(
    identities: list[QueueIdentity],
) -> TriageBucket:
    """Reduce identity-level triage to an artist-level headline.

    Only identities whose own ``match_status`` is still review-relevant
    (PENDING / NEEDS_REVIEW) contribute to the bucket — resolved children
    (AUTO_MATCHED, MANUAL_*, AUTO_REJECTED) are out of review — decided, or parked
    until the next re-check — and must not inflate the headline. Within the
    review-relevant subset, the reduction surfaces the most actionable child:
    quick_review > needs_attention > blocked. If there are no review-relevant
    children, the artist is "blocked".
    """
    review_relevant = [i for i in identities if i.match_status in _QUEUE_STATUSES]
    if not review_relevant:
        return "blocked"
    buckets = {i.triage_bucket for i in review_relevant}
    if "quick_review" in buckets:
        return "quick_review"
    if "needs_attention" in buckets:
        return "needs_attention"
    return "blocked"


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class ProposedMatch(BaseModel):
    """Best-scoring library_file candidate the matcher chose for an identity.

    Surfaced on `needs_review` cards so a curator can approve in one click
    without re-searching for the file the matcher already picked.

    `candidate_match_tier` is the tier on the matches row (i.e. how the
    matcher arrived at this file) and is intentionally distinct from
    QueueIdentity.match_tier (the curator-facing identity tier).
    """

    library_file_id: UUID
    file_path: str
    track_title: str | None = None
    release_title: str | None = None
    recording_mbid: str | None = None
    candidate_match_tier: str


class QueueIdentity(BaseModel):
    """Condensed identity row for the queue response."""

    id: UUID
    original_title: str
    normalized_title: str
    match_status: str
    match_tier: str | None
    confidence_score: float | None = None
    triage_bucket: TriageBucket
    reason_code: str | None = None
    reason_detail: str | None = None
    proposed_match: ProposedMatch | None = Field(
        default=None,
        description=(
            "Best-scoring library_file the matcher chose for this identity, "
            "or null. Reasons it can be null: (1) the matcher has not produced "
            "a candidate yet; (2) no library_file is currently linked to the "
            "persisted match row (orphan FK); (3) Resolution Center safety net "
            "— the persisted match would point at a different artist than the "
            "locked one and is being suppressed: its file is neither under the "
            "song's artist name nor reached by an active link of that name (by "
            "tag or credit, through merges; read at request time, phase 4.3 "
            "R7); (4) the best guess scores "
            "below SONG_MIN_PRESENTATION_SCORE (triage_bucket 'blocked'), where it "
            "is the artist's nearest title, not a proposal — confidence_score "
            "still carries the score. (3) and (4) are additive, not breaking; "
            "membership and `total` are unchanged. Note: proposed_match may "
            "remain null when a lower-ranked artist-valid match row exists; "
            "the queue picks the highest-scored row per identity and treats a "
            "wrong-artist row as no proposal."
        ),
    )


class SuggestedLink(BaseModel):
    """A suggested link of the log name (phase 1c S8): the catalog artist it names, the
    link's strength as its score, and why it is suggested. Accepting it is the manual
    resolve, by ``artist_id``."""

    artist_id: str
    mbid: str | None
    name: str
    disambiguation: str | None
    score: int
    reason: str


class QueueArtist(BaseModel):
    """Artist row for the review queue, including child identities. ``candidates`` are the
    name's suggested links, best first (strength, then the oldest)."""

    id: UUID
    original_name: str
    normalized_name: str
    match_status: str
    reason_code: str | None = None
    reason_detail: str | None = None
    triage_bucket: TriageBucket
    candidates: list[SuggestedLink]
    identities: list[QueueIdentity]


class MatchingQueue(BaseModel):
    """Paginated matching queue response."""

    items: list[QueueArtist]
    total: int
    unlikely_total: int = Field(
        default=0,
        description=(
            "Artists matching the search and bucket filters whose review "
            "items have no guess at SONG_MIN_PRESENTATION_SCORE or above, plus "
            "matched artists whose only non-matched songs are rejected (spec "
            "2026-10-13 R7, AUD-R029). Counted "
            "whether or not include_unlikely lets them into `items`, so the "
            "UI can say how many it is hiding."
        ),
    )


class ArtistResolution(BaseModel):
    """Request body for resolving an artist match."""

    match_status: str
    target_artist_id: str | None = None


class IdentityResolution(BaseModel):
    """Request body for resolving an identity match."""

    match_status: str
    library_file_id: UUID | None = None


class ResolveResult(BaseModel):
    """Minimal confirmation of a resolved row."""

    id: UUID
    match_status: str


class OffAirCount(BaseModel):
    """The lines on air a Reject or Unmatch takes off air, and their plays."""

    lines: int
    plays: int


class KeptCount(BaseModel):
    """The lines on air it keeps: matched by hand, and matched to a same-name file."""

    manual: int
    same_name: int


class CascadePreview(BaseModel):
    """What a whole-name Reject or Unmatch takes off air and keeps (phase 1b, S5, E2)."""

    off_air: OffAirCount
    kept: KeptCount

    @classmethod
    def of(cls, counts: CascadeCounts) -> CascadePreview:
        return cls(
            off_air=OffAirCount(lines=counts.off_air_lines, plays=counts.off_air_plays),
            kept=KeptCount(manual=counts.kept_manual, same_name=counts.kept_same_name),
        )


class ArtistResolveResult(ResolveResult):
    """A log name's Resolve or Unmatch; a Reject and an Unmatch add the counts of what they
    did (E2), a manual match none."""

    cascade: CascadePreview | None = None


class PlaceholderListing(BaseModel):
    """Whether the log name is on the not-an-artist list after the request (phase 1c S6)."""

    id: UUID
    listed: bool


async def _read_identities(
    conn: AsyncConnection[Any], artist_ids: list[UUID]
) -> dict[UUID, list[QueueIdentity]]:
    """Every song of each of the log names *artist_ids*, by title, as the queue shows it."""
    # The proposal mask for the Resolution Center (R7): a persisted match's
    # file joins only when it is the song's — same-name (its
    # library_files.normalized_artist_name is the broadcast_artists.normalized_name)
    # or reached by an ACTIVE link of the song's own name (_LINK_REACHES_FILE_SQL,
    # phase 4.3 PR 2a). Any other file fails the LEFT JOIN predicate. The identity
    # stays visible (LEFT JOIN ⇒ row survives), but ProposedMatch is built only
    # when library_files_joined_id is non-null, so the curator sees no proposal
    # rather than a wrong-artist proposal (fail closed). The predicate is an
    # EXISTS, never a join, so it cannot change which match row DISTINCT ON keeps.
    # SQL NULL note: `=` on a NULL on either side yields NULL, not TRUE — so
    # NULL normalized_artist_name on either side is also fail-closed by name
    # (same policy as _filter_to_artist in identity_matching_service).
    identities_cur = await conn.execute(
        f"""
        WITH RECURSIVE {MERGE_ROOTS_CTE}
        SELECT DISTINCT ON (ti.id)
               ti.id, ti.broadcast_artist_id, ti.original_title,
               ti.normalized_title, ti.match_status, ti.match_tier,
               ti.reason_code, ti.reason_detail,
               m.confidence_score,
               m.library_file_id,
               m.match_tier AS candidate_match_tier,
               lf.id        AS library_files_joined_id,
               lf.file_path,
               lf.track_title,
               lf.release_title,
               lf.recording_mbid
        FROM track_identities ti
        JOIN broadcast_artists ba   ON ba.id = ti.broadcast_artist_id
        LEFT JOIN matches       m   ON m.identity_id   = ti.id
        LEFT JOIN library_files lf  ON lf.id           = m.library_file_id
                                   AND (lf.normalized_artist_name = ba.normalized_name
                                        OR {_LINK_REACHES_FILE_SQL})
        WHERE ti.broadcast_artist_id = ANY(%s)
        ORDER BY ti.id,
                 m.confidence_score DESC NULLS LAST,
                 m.created_at       DESC NULLS LAST,
                 m.id               DESC NULLS LAST
        """,
        (artist_ids,),
    )
    identity_rows = await identities_cur.fetchall()

    identities_by_artist: dict[UUID, list[QueueIdentity]] = {}
    for irow in identity_rows:
        aid = irow["broadcast_artist_id"]
        cs: float | None = irow.get("confidence_score")
        triage_bucket = _compute_triage_bucket(cs)
        # Build proposed_match only when the LEFT JOIN to library_files actually
        # matched a row. Checking library_files_joined_id (rather than
        # m.library_file_id) correctly leaves proposed_match=None for orphan
        # FKs — preserves identity visibility in the queue. A blocked guess is
        # the artist's nearest title, not a proposal.
        lf_joined_id = irow.get("library_files_joined_id")
        proposed: ProposedMatch | None = (
            ProposedMatch(
                library_file_id=irow["library_file_id"],
                file_path=irow["file_path"],
                track_title=irow.get("track_title"),
                release_title=irow.get("release_title"),
                recording_mbid=irow.get("recording_mbid"),
                candidate_match_tier=irow["candidate_match_tier"],
            )
            if lf_joined_id is not None and triage_bucket != "blocked"
            else None
        )
        identities_by_artist.setdefault(aid, []).append(
            QueueIdentity(
                id=irow["id"],
                original_title=irow["original_title"],
                normalized_title=irow["normalized_title"],
                match_status=irow["match_status"],
                match_tier=irow.get("match_tier"),
                confidence_score=cs,
                triage_bucket=triage_bucket,
                reason_code=irow.get("reason_code"),
                reason_detail=irow.get("reason_detail"),
                proposed_match=proposed,
            )
        )

    # DISTINCT ON pins SQL ordering to ti.id; restore display-friendly order here.
    for child_list in identities_by_artist.values():
        child_list.sort(key=lambda i: i.original_title)
    return identities_by_artist


def _queue_artist(row: dict[str, Any], identities: list[QueueIdentity]) -> QueueArtist:
    """A page row and its songs as the queue's item."""
    candidates = _suggested_links(row.get("candidates"))
    artist_bucket = _artist_bucket_from_identities(identities)
    return QueueArtist(
        id=row["id"],
        original_name=row["original_name"],
        normalized_name=row["normalized_name"],
        match_status=row["match_status"],
        reason_code=row.get("reason_code"),
        reason_detail=row.get("reason_detail"),
        triage_bucket=artist_bucket,
        candidates=candidates,
        identities=identities,
    )


async def read_name(conn: AsyncConnection[Any], name_id: UUID) -> QueueArtist | None:
    """One log name as the queue shapes it, with all its songs, whether or not the queue lists
    it (phase 5 PR 1, SPEC S3); None for an unknown id. ``routers/names_by_artist.py`` answers a
    name's detail with it."""
    cur = await conn.execute(
        f"""WITH filtered AS (
                SELECT id, original_name, normalized_name, match_status, reason_code, reason_detail
                  FROM broadcast_artists WHERE id = %s
            )
            SELECT *, {_CANDIDATES_SQL} AS candidates FROM filtered""",
        (name_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    identities = await _read_identities(conn, [name_id])
    return _queue_artist(row, identities.get(name_id, []))


# ---------------------------------------------------------------------------
# GET /queue
# ---------------------------------------------------------------------------


@router.get("/queue", response_model=MatchingQueue)
async def get_matching_queue(
    conn: DbConn,
    _token: Token,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    bucket: TriageBucket | None = Query(default=None),  # noqa: B008
    search: str | None = Query(default=None, max_length=200),  # noqa: B008
    sort: QueueSort = Query(default="created_at"),  # noqa: B008
    include_unlikely: bool = Query(default=True),  # noqa: B008
    placeholders: bool = Query(default=False),  # noqa: B008
) -> MatchingQueue:
    """Return paginated artists that need curator review.

    triage_bucket is computed per-identity from confidence_score (sourced via
    LEFT JOIN on matches) and per-artist as the best-of-children reduction.

    The bucket filter (when supplied) is materialised in SQL via a CTE so that
    LIMIT/OFFSET pagination and `total` both reflect the filtered set.

    `search` is a case-insensitive substring match against
    broadcast_artists.original_name. It is applied inside artist_base (the
    same place as the queue-status filter) so pagination, the `total` window
    count, and the empty-page count fallback all reference the same filtered
    set. `sort=name` orders alphabetically by original_name; default is the
    historical created_at, id order.

    `include_unlikely=false` leaves out artists with no likely match (see
    `likely` in _queue_bucket_cte); `unlikely_total` counts them either way.

    A name on the not-an-artist list is never in the queue (phase 1c S6). `placeholders=true`
    is the placeholder view instead (S9): every listed name, whatever its status, likely or
    not, so the curator can take one off the list.

    Locked-artist invariant (the proposal mask, R7): a persisted match row's
    library_file shows only when it is the song's: its normalized_artist_name is
    the broadcast_artist's normalized_name, or an ACTIVE link of that name reaches
    it (by tag or credit, through the link artist's merge group; phase 4.3 PR 2a),
    read at request time, whatever the song's, name's or file's status. Any other
    file is suppressed by the LEFT JOIN predicate (fail closed). The identity
    still appears in the queue; only proposed_match is masked to null. See
    QueueIdentity.proposed_match for the full enumeration of null reasons.
    """
    search_term = _normalize_search(search)
    order_by = _SORT_CLAUSES[sort]
    # The artist_base binds: the review queue's names take _QUEUE_STATUSES twice, the
    # placeholder view's none; then the search term twice.
    cte = _PLACEHOLDER_BUCKET_CTE if placeholders else _QUEUE_BUCKET_CTE
    base_binds: tuple[object, ...] = (
        (search_term, search_term)
        if placeholders
        else (_QUEUE_STATUSES, _QUEUE_STATUSES, search_term, search_term)
    )
    # The placeholder view shows every listed name: likely or not, in any bucket.
    include_unlikely = include_unlikely or placeholders
    if placeholders:
        bucket = None
    page_cur = await conn.execute(
        f"""
        WITH {cte},
        filtered AS (
            SELECT a.id, a.original_name, a.normalized_name, a.match_status,
                   a.reason_code, a.reason_detail,
                   a.created_at, ab.bucket, ab.likely
            FROM artist_base a
            JOIN artist_bucket ab ON ab.id = a.id
            WHERE %s::text IS NULL OR ab.bucket = %s::text
        )
        SELECT *, COUNT(*) OVER () AS _total,
               (SELECT COUNT(*) FROM filtered WHERE NOT likely) AS _unlikely_total,
               {_CANDIDATES_SQL} AS candidates
        FROM filtered
        WHERE %s OR likely
        {order_by}
        LIMIT %s OFFSET %s
        """,
        # Bind order, top-to-bottom through the SQL:
        #   artist_base WHERE       — base_binds: _QUEUE_STATUSES (artist status) and
        #   artist_base EXISTS        _QUEUE_STATUSES (identity status), queue view only
        #   artist_base name guard  — search_term (NULL check)
        #   artist_base ILIKE       — search_term (pattern)
        #   identity_best WHERE     — _QUEUE_STATUSES (identity status, again)
        #   filtered WHERE NULL     — bucket
        #   filtered WHERE eq       — bucket
        #   page WHERE              — include_unlikely
        #   LIMIT / OFFSET          — limit / offset
        (
            *base_binds,
            _QUEUE_STATUSES,
            bucket,
            bucket,
            include_unlikely,
            limit,
            offset,
        ),
    )
    artist_rows = await page_cur.fetchall()

    if not artist_rows:
        # No rows on this page — issue a standalone count for accurate total.
        count_cur = await conn.execute(
            f"""
            WITH {cte}
            SELECT COUNT(*) FILTER (WHERE %s OR likely) AS total,
                   COUNT(*) FILTER (WHERE NOT likely)   AS unlikely_total
            FROM artist_bucket
            WHERE %s::text IS NULL OR bucket = %s::text
            """,
            # Same artist_base/identity_best bind order as the page query,
            # then include_unlikely for the total's FILTER and the two
            # `bucket` bindings for the count's WHERE.
            (
                *base_binds,
                _QUEUE_STATUSES,
                include_unlikely,
                bucket,
                bucket,
            ),
        )
        count_row = await count_cur.fetchone()
        return MatchingQueue(
            items=[],
            total=count_row["total"] if count_row else 0,
            unlikely_total=count_row["unlikely_total"] if count_row else 0,
        )

    total = artist_rows[0]["_total"]
    unlikely_total = artist_rows[0]["_unlikely_total"]
    artist_ids = [row["id"] for row in artist_rows]

    identities = await _read_identities(conn, artist_ids)
    items = [_queue_artist(row, identities.get(row["id"], [])) for row in artist_rows]

    return MatchingQueue(items=items, total=total, unlikely_total=unlikely_total)


# ---------------------------------------------------------------------------
# POST /artists/{artist_id}/resolve
# ---------------------------------------------------------------------------


@router.get("/artists/{artist_id}/cascade-preview", response_model=CascadePreview)
def preview_artist_cascade(
    _token: Token,
    artist_id: UUID,
    resolution: ResolutionRepos,
    action: Annotated[CascadeAction, Query()],
) -> CascadePreview:
    """What a Reject or an Unmatch of the log name would take off air, and what it would keep
    on air (phase 1b, S5): the panel's confirmation shows it before the action runs. Reads only.

    Raises:
        HTTPException: 404 if the artist does not exist; 422 if action is not reject or
            unmatch; 503 if the database connection is lost.
    """
    try:
        counts = cascade_preview(artist_id, action, resolution)
    except LogNameNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except StorageUnavailableError as lost:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "unavailable") from lost
    return CascadePreview.of(counts)


@router.post(
    "/artists/{artist_id}/resolve",
    response_model=ArtistResolveResult,
)
def resolve_artist(
    _token: Token,
    artist_id: UUID,
    body: ArtistResolution,
    resolution: ResolutionRepos,
) -> ArtistResolveResult:
    """Manually resolve an artist as matched or rejected.

    A sync route on the request's one connection (C75): the status, the cascade to the
    artist's songs and the manual link commit together.

    Args:
        artist_id: UUID of the broadcast artist (log entry) to resolve.
        body: Resolution decision.  For ``MANUAL_MATCHED``, ``target_artist_id``
            must be provided.  It accepts **either** a MusicBrainz MBID *or* a
            local catalog UUID (``artists.id``), the form the Resolution Center's
            library-search flow sends (``artist.mbid ?? artist.id``, trim-aware); an
            MBID no catalog artist holds gets a stub artist (phase 1a S9). Its format is
            not checked.
        resolution: The decision's repositories on the request's one connection, and its
            commit, made before song matching is queued.
        _token: Bearer token (auth check only).

    Returns:
        :class:`ArtistResolveResult` with updated id and match_status; a Reject adds the
        counts of what it took off air and kept (phase 1b, S2, E2).

    Raises:
        HTTPException: 404 if the artist does not exist.
        HTTPException: 409 if the artist is on the not-an-artist list (phase 1c S6).
        HTTPException: 422 if match_status is invalid, target_artist_id is
            missing for MANUAL_MATCHED, or it names a special-purpose artist (phase 1c S5).
        HTTPException: 503 if the database connection is lost.
    """
    # Validate match_status
    if body.match_status not in (MatchStatus.MANUAL_MATCHED, MatchStatus.MANUAL_REJECTED):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"match_status must be MANUAL_MATCHED or MANUAL_REJECTED, got {body.match_status!r}"
            ),
        )

    target = body.target_artist_id
    if body.match_status == MatchStatus.MANUAL_MATCHED and not target:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="target_artist_id is required for MANUAL_MATCHED",
        )

    new_status = MatchStatus(body.match_status)
    cascade: CascadePreview | None = None
    try:
        if new_status == MatchStatus.MANUAL_MATCHED and target:
            playlist_ids = match_by_hand(artist_id, target, resolution)
        else:
            cascade = CascadePreview.of(reject_by_hand(artist_id, resolution))
            playlist_ids = []
        if playlist_ids:
            # Commit BEFORE enqueueing. The Huey worker is a separate process with its own DB
            # connection; if the request transaction hasn't committed yet, the worker sees the
            # pre-cascade state (songs still NEEDS_REVIEW, stale matches rows present) and
            # skips them (get_pending_for_playlist filters strictly to match_status='pending').
            # The dependency's own commit after the route is then a no-op. Mirrors the
            # commit-before-enqueue ordering in artist_matching_task.
            resolution.commit()
    except LogNameNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ListedLogNameError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except PlaceholderArtistError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    except StorageUnavailableError as lost:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "unavailable") from lost
    # Enqueue is fire-and-forget across a transaction boundary the request has already
    # crossed. The cascade is committed and durable; failing the response would tell the
    # user their manual link failed when it actually succeeded. If the Huey backend is
    # unavailable, the worker's next regular run (or a manual /matching/run) picks up the
    # now-PENDING songs. The broad except is justified at this top-level handler boundary
    # because no specific exception type is reliably knowable across Huey backends (SQLite
    # today, possibly Redis later).
    if playlist_ids:
        # A run that read the name's links before this commit may still store results scored on
        # them, when the link leaves the name's status as it was (a second link on a matched
        # name). This job reopens those once the run has ended (phase 4.4 PR 1, AUD-R123). In
        # its own try, so a refusal skips no playlist below.
        try:
            recheck_linked_songs_task([str(artist_id)])
        except Exception as exc:  # noqa: BLE001 — top-level boundary; see comment above
            logger.warning("link_recheck_not_queued", artist_id=str(artist_id), error=repr(exc))
    for playlist_id in playlist_ids:
        try:
            identity_matching_task(str(playlist_id))
        except Exception as exc:  # noqa: BLE001 — top-level boundary; see comment above
            logger.warning(
                "identity_matching_enqueue_failed",
                artist_id=str(artist_id),
                playlist_id=str(playlist_id),
                error=repr(exc),
            )

    return ArtistResolveResult(id=artist_id, match_status=new_status.value, cascade=cascade)


# ---------------------------------------------------------------------------
# POST /identities/{identity_id}/resolve
# ---------------------------------------------------------------------------


@router.post(
    "/identities/{identity_id}/resolve",
    response_model=ResolveResult,
)
def resolve_identity(
    identity_id: UUID,
    body: IdentityResolution,
    repos: SongDecisions,
    _token: Token,
) -> ResolveResult:
    """Manually resolve a log_identity as matched or rejected.

    Per-song decisions intentionally do not cascade — manually linking one
    identity to a library file says nothing about sibling identities under the
    same broadcast_artist (each song is a distinct match decision). Compare
    with ``resolve_artist``, where MANUAL_MATCHED/MANUAL_REJECTED do cascade
    because the artist mapping is shared by all children.

    A sync route on the request's one connection (C75): the song's status and its
    matches commit together, before the master recalculation runs on its own.

    Raises:
        HTTPException: 404 if the identity does not exist.
        HTTPException: 422 if match_status is invalid, library_file_id is
            missing for MANUAL_MATCHED, or library_file_id does not exist.
        HTTPException: 409 if the song is already rejected.
        HTTPException: 422 if a song in review is rejected without library_file_id.
        HTTPException: 503 if the database connection is lost.
    """
    if body.match_status not in (MatchStatus.MANUAL_MATCHED, MatchStatus.MANUAL_REJECTED):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"match_status must be MANUAL_MATCHED or MANUAL_REJECTED, got {body.match_status!r}"
            ),
        )

    if body.match_status == MatchStatus.MANUAL_MATCHED and not body.library_file_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="library_file_id is required for MANUAL_MATCHED",
        )

    if MatchStatus(body.match_status) == MatchStatus.MANUAL_REJECTED:
        # Reject rules out this (song, work) pair (AUD-R022, D3/D5): the song is parked as
        # manual_rejected with the file recorded, and the next matching run re-checks it
        # without that file and its work (AUD-R029, spec 2026-10-13 R2, R6).
        try:
            reject_song_suggestion(repos, identity_id, body.library_file_id)
        except IdentityNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except SuggestionRequiredError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        except SongNotRejectableError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except StorageUnavailableError as lost:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "unavailable") from lost
        return ResolveResult(id=identity_id, match_status=MatchStatus.MANUAL_REJECTED.value)

    # library_file_id presence is enforced by the 422 guard above; assert for the
    # type-checker so match_song_by_hand's UUID parameter is satisfied without a cast.
    assert body.library_file_id is not None  # noqa: S101
    try:
        work_id = match_song_by_hand(repos, identity_id, body.library_file_id)
        # Commit the durable match-state writes BEFORE the cross-connection recalc step;
        # the dependency's own commit after the route is then a no-op.
        repos.commit()
    except IdentityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except LibraryFileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    except StorageUnavailableError as lost:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "unavailable") from lost

    if work_id is not None:
        try:
            # recalculate_for_work_sync's own try only swallows a DB error (transient; the
            # pick waits for a later match on this work). This outer try is the
            # backstop for everything else that can come out of that call: a non-DB bug in
            # the recalc itself. Both layers are intentional — do not collapse into one.
            # The match is already committed at this point; recalc is best-effort
            # regardless of which layer catches the failure.
            recalculate_for_work_sync(get_settings().database_url, work_id, recalc_repos)
        except Exception:  # noqa: BLE001
            logger.warning(
                "manual_resolve_recalc_failed",
                identity_id=str(identity_id),
                work_id=work_id,
                exc_info=True,
            )

    return ResolveResult(id=identity_id, match_status=MatchStatus.MANUAL_MATCHED.value)


# ---------------------------------------------------------------------------
# POST /artists/{artist_id}/unmatch
# ---------------------------------------------------------------------------


@router.post(
    "/artists/{artist_id}/unmatch",
    response_model=ArtistResolveResult,
)
def unmatch_artist(
    _token: Token,
    artist_id: UUID,
    resolution: ResolutionRepos,
) -> ArtistResolveResult:
    """Revert a finalized artist match back to NEEDS_REVIEW (reason USER_UNMATCHED).

    Safe since phase 1b (M24, AUD-R037): the manual lines and the lines matched to a
    same-name file keep their status and matches; every other line goes back to
    NEEDS_REVIEW with USER_UNMATCHED and its match rows are deleted. Every link of the name
    is remembered as rejected (C19). Answers with the counts of what it took off air and
    kept (E2). A sync route on the request's one connection (C75).

    Raises:
        HTTPException: 404 if the artist does not exist.
        HTTPException: 409 if the artist's current ``match_status`` is
            PENDING or NEEDS_REVIEW.
        HTTPException: 503 if the database connection is lost.
    """
    try:
        counts = unmatch(artist_id, resolution)
    except LogNameNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except StorageUnavailableError as lost:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "unavailable") from lost
    except LogNameNotUnmatchableError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Artist {artist_id} is in {exc.status!r}; only finalized matches can be unmatched"
            ),
        ) from exc

    return ArtistResolveResult(
        id=artist_id,
        match_status=MatchStatus.NEEDS_REVIEW.value,
        cascade=CascadePreview.of(counts),
    )


# ---------------------------------------------------------------------------
# POST / DELETE /artists/{artist_id}/not-an-artist
# ---------------------------------------------------------------------------


@router.post("/artists/{artist_id}/not-an-artist", response_model=PlaceholderListing)
def list_as_not_an_artist(
    _token: Token,
    artist_id: UUID,
    resolution: ResolutionRepos,
) -> PlaceholderListing:
    """Not an artist (phase 1c S6, C7): put the log name on the not-an-artist list and remove
    its active and suggested links; a pair the curator rejected stays rejected (C19). The
    name keeps its status and leaves the queue and the missing-matches report; its lines are
    untouched, and no run matches them. Pressing it twice lists the name once (E4). A sync
    route on the request's one connection (C75).

    Raises:
        HTTPException: 404 if the artist does not exist; 503 if the database connection is
            lost.
    """
    try:
        list_not_an_artist(artist_id, resolution)
    except LogNameNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except StorageUnavailableError as lost:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "unavailable") from lost
    return PlaceholderListing(id=artist_id, listed=True)


@router.delete("/artists/{artist_id}/not-an-artist", response_model=PlaceholderListing)
def take_off_the_not_an_artist_list(
    _token: Token,
    artist_id: UUID,
    resolution: ResolutionRepos,
) -> PlaceholderListing:
    """Take the log name off the not-an-artist list (phase 1c S6, E4): it is back in the
    queue, with the status its links give (a matched name with none goes to review with
    LINK_REMOVED). Harmless twice. A sync route on the request's one connection (C75).

    Raises:
        HTTPException: 404 if the artist does not exist; 503 if the database connection is
            lost.
    """
    try:
        unlist_not_an_artist(artist_id, resolution)
    except LogNameNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except StorageUnavailableError as lost:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "unavailable") from lost
    return PlaceholderListing(id=artist_id, listed=False)


# ---------------------------------------------------------------------------
# POST /identities/{identity_id}/unmatch
# ---------------------------------------------------------------------------


@router.post(
    "/identities/{identity_id}/unmatch",
    response_model=ResolveResult,
)
def unmatch_identity(
    identity_id: UUID,
    repos: SongDecisions,
    _token: Token,
) -> ResolveResult:
    """Take a matched song's match away and park it.

    Per-song unmatch — does not touch sibling identities or the parent
    artist. Mirrors the asymmetry in ``resolve_identity`` (no cascade).
    A matched song's file(s) are recorded as rejected (AUD-R022, D5).
    The song becomes manual_rejected until the next matching run (AUD-R029, spec 2026-10-13 R6).
    A sync route on the request's one connection (C75).

    Raises:
        HTTPException: 404 if the identity does not exist.
        HTTPException: 409 if the identity is not auto_matched or manual_matched.
        HTTPException: 503 if the database connection is lost.
    """
    try:
        unmatch_song(repos, identity_id)
    except IdentityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except SongNotRejectableError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except StorageUnavailableError as lost:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "unavailable") from lost
    return ResolveResult(id=identity_id, match_status=MatchStatus.MANUAL_REJECTED.value)


# ---------------------------------------------------------------------------
# POST /run
# ---------------------------------------------------------------------------


@router.post("/run", status_code=status.HTTP_202_ACCEPTED)
async def run_matching(_token: Token) -> dict[str, bool]:
    """Queue a re-check of every undecided artist and song (the Re-run Matching button).

    The worker's ``rematch_undecided_task("all")`` rewinds undecided items to pending and hands
    every playlist with pending work to artist matching (AUD-R022 D1, spec 2026-10-05 §4.2).
    Matches and rejected artists are never touched (D2); a song the curator rejected is
    re-checked (AUD-R029, spec 2026-10-13 R1). Any request body is ignored.

    Raises:
        HTTPException: 503 if the task queue refuses the job.
    """
    try:
        queue_recheck_all()
    except RecheckNotQueuedError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not queue the re-check; try again shortly.",
        ) from exc
    return {"queued": True}


# ---------------------------------------------------------------------------
# GET /mb-artists
# ---------------------------------------------------------------------------


@router.get("/mb-artists")
async def search_mb_artists(
    _token: Token,
    mb_client: MbClient,
    query: str = Query(min_length=1, max_length=100),
) -> dict[str, Any]:
    """Search MusicBrainz for artists matching query string.

    Proxies to MusicBrainzApiClient.search_artist() with local cache
    (read-through via PgMusicBrainzCacheRepository). Used by the frontend
    when no automated candidates exist (PR 5 — ArtistPanel "Search
    MusicBrainz" empty-state CTA).

    Wiring rationale: MusicBrainzApiClient is fully synchronous (httpx.Client
    + sync psycopg).  The endpoint injects it via a sync generator dependency
    (get_mb_client) that opens a dedicated sync psycopg connection — identical
    to the Huey task pattern (identity_matching_tasks.py).  The search call is
    dispatched to a thread pool via asyncio.to_thread so it does not block the
    event loop.  The dependency itself opens/closes the connection around the
    request lifetime.

    A lost database connection (the cache's ``StorageUnavailableError``) answers 503, and so
    does any MusicBrainz error (``MusicBrainzUnavailableError``, phase 4.1 S6; AUD-R090).
    MusicBrainz's hold (``MusicBrainzHoldError``, AUD-R105) answers 503 naming the time, which
    the panel shows.
    """
    try:
        items = await asyncio.to_thread(search_artists_by_name, mb_client, query)
    except MusicBrainzHoldError as held:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(held)
        ) from held
    except StorageUnavailableError as lost:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="unavailable"
        ) from lost
    except MusicBrainzUnavailableError as down:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="unavailable"
        ) from down
    return {"items": items}
