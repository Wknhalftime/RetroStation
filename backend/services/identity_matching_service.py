from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Protocol, Self, TypeVar, cast
from uuid import UUID, uuid4

import structlog

from backend.domain.broadcast import BroadcastArtist, BroadcastTrackIdentity
from backend.domain.catalog import Artist
from backend.domain.enums import FileStatus, MatchStatus, MatchTier, ReasonCode
from backend.domain.library import PERFORMANCES_BUILT_SETTING, LibraryFile
from backend.domain.match_performance import MatchPerformanceOutcome, performance_for_match
from backend.domain.matching import (
    NAME_HOLD_STATUSES,
    NO_EXCLUSIONS,
    CandidateExclusions,
    LogNameLink,
    Match,
    MusicBrainzUnavailableError,
)
from backend.domain.version_pages import title_version_text
from backend.repositories.artist_catalog import ArtistCatalogRepository
from backend.repositories.broadcast_artists import BroadcastArtistRepository
from backend.repositories.broadcast_track_identities import BroadcastTrackIdentityRepository
from backend.repositories.library_files import LibraryFileRepository
from backend.repositories.log_name_links import LogNameLinkRepository
from backend.repositories.log_name_placeholders import LogNamePlaceholderRepository
from backend.repositories.matches import MatchRepository
from backend.repositories.performances import PerformanceRepository
from backend.repositories.recording_search_reach import RecordingSearchReachRepository
from backend.repositories.song_candidates import SongCandidateRepository
from backend.repositories.song_performances import SongPerformanceRepository
from backend.services import master_selection_service, song_candidate_rule
from backend.services.log_name_link_service import LogNameLinkService
from backend.services.matching_constants import (
    MB_AUTO_LINK_SCORE,
    MB_SCORE_GAP,
    SONG_MIN_PRESENTATION_SCORE,
    SONG_NAME_LOOKUP_LIMIT,
    V11_STRONG_MATCH_SCORE,
)
from backend.services.matching_progress import NO_PROGRESS, MatchingProgress, ticking
from backend.services.matching_reasons import (
    format_ambiguous_gap,
    format_low_confidence,
    format_mb_unavailable,
    format_name_rejected,
    format_no_performance_by_performer,
    format_title_scores_disagree,
)
from backend.services.mb_client import MusicBrainzClientProtocol
from backend.services.performance_service import give_preferred_copy
from backend.services.recording_search import RecordingSearch
from backend.services.song_candidate_rule import Scored, Sides
from backend.services.song_link_reach import LinkReach, composed_reach, reach_from_port
from backend.services.song_match_service import SongMatchService
from backend.services.title_scoring import (
    TitleScore,
    _candidate_scores,
    broadcast_title_core_variants,
    broadcast_title_variants,
    normalize_title_for_scoring,
    v11_file_title,
)

logger = structlog.get_logger()


@dataclass(frozen=True)
class IdentityMatchResult:
    """Immutable result returned by an IdentityMatchingStrategy.

    Strategies produce values; the service function owns all persistence.
    library_file_id is None ONLY when no candidate exists at all
    (reason_code in {NO_LOCAL_FILES, MISSING_MATCH_RECORD, NO_CANDIDATES}) or the song is
    deferred because MusicBrainz was unavailable (MB_UNAVAILABLE, AUD-R028 D16); the
    _score_candidates helper always populates it with best_file.id, even for a
    result floored to AUTO_REJECTED (AUD-R022 D6) — the service writes no match row
    for an AUTO_REJECTED result. triage_bucket is NOT on this dataclass — the router
    computes it from confidence_score.
    """

    status: MatchStatus
    tier: MatchTier
    confidence_score: float
    library_file_id: UUID | None
    work_id: str | None = None
    reason_code: ReasonCode | None = None
    reason_detail: str | None = None
    # The performance an AUTO_MATCHED result's match stores for the line's credit (phase 4.3
    # PR 2b, SPEC S3, D18 ask 7; AUD-R122). None: the line follows its work's default (M28).
    performance_id: UUID | None = None


# The result for a song whose Step B could not reach MusicBrainz (AUD-R028, D16): deferred
# whole, with no file, so nothing is decided on partial evidence and the 56% floor never
# applies. Every re-check rewinds it (rewind_mb_unavailable).
_MB_DEFERRAL = IdentityMatchResult(
    status=MatchStatus.NEEDS_REVIEW,
    tier=MatchTier.UNCLASSIFIED,
    confidence_score=0.0,
    library_file_id=None,
    reason_code=ReasonCode.MB_UNAVAILABLE,
    reason_detail=format_mb_unavailable(),
)


class IdentityMatchingStrategy(Protocol):
    """One resolution tier for a BroadcastTrackIdentity.

    apply() takes both (identity, artist) so strategies do not refetch the
    artist.
    """

    def apply(
        self,
        identity: BroadcastTrackIdentity,
        artist: BroadcastArtist,
    ) -> IdentityMatchResult | None: ...


def _filter_to_artist(
    candidates: list[LibraryFile],
    artist_normalized_name: str,
) -> list[LibraryFile]:
    # Fail closed: a candidate with audio.normalized_artist_name=None is
    # dropped, never accepted as a wildcard match. Do not relax this rule —
    # null-as-wildcard would silently re-open the cross-artist hole the
    # Resolution Center invariant exists to close.
    return [f for f in candidates if f.audio.normalized_artist_name == artist_normalized_name]


ExclusionsByIdentity = Mapping[UUID, CandidateExclusions]

_T = TypeVar("_T")


class _ArtistMemo:
    """Reads that every song of one artist repeats, made once per artist (profile 2026-10-18).

    The artist's match row, its catalog artist and its files by MBID and by name do not
    change from one of its songs to the next. match_identities_for_playlist walks a stage's
    songs artist by artist (group_by_artist) and the memo keeps only the current artist's
    reads, so a stage holds one artist's files at a time. Each stage builds its own
    strategies, so the next stage reads afresh.
    """

    def __init__(self) -> None:
        self._artist_id: UUID | None = None
        self._reads: dict[str, object] = {}

    def read(self, artist: BroadcastArtist, name: str, fetch: Callable[[], _T]) -> _T:
        if artist.id != self._artist_id:
            self._artist_id, self._reads = artist.id, {}
        if name not in self._reads:
            self._reads[name] = fetch()
        return cast(_T, self._reads[name])


def group_by_artist(
    identities: list[BroadcastTrackIdentity],
) -> list[BroadcastTrackIdentity]:
    """The songs with each artist's together, artists in order of first appearance."""
    first_seen: dict[UUID, int] = {}
    for identity in identities:
        first_seen.setdefault(identity.broadcast_artist_id, len(first_seen))
    return sorted(identities, key=lambda identity: first_seen[identity.broadcast_artist_id])


def lines_to_match(
    identities: list[BroadcastTrackIdentity],
    artists_by_id: Mapping[UUID, BroadcastArtist],
    placeholders: LogNamePlaceholderRepository | None,
) -> list[BroadcastTrackIdentity]:
    """The songs song matching decides: all but those of a name on the not-an-artist list.

    No run song-matches a line of a listed name (C7, phase 1c; Lance, 2026-11-03): a file named
    like a station placeholder could otherwise put a spot line on the stream. Such a line keeps
    its state. The task and the gate's dry run both ask this, so a dry run decides what the
    task would. None: nothing is listed.
    """
    if placeholders is None or not identities:
        return identities
    listed = placeholders.listed({artist.normalized_name for artist in artists_by_id.values()})
    if not listed:
        return identities
    skipped = {artist.id for artist in artists_by_id.values() if artist.normalized_name in listed}
    return [identity for identity in identities if identity.broadcast_artist_id not in skipped]


def _eligible(
    candidates: list[LibraryFile],
    artist_normalized_name: str,
    exclusions: CandidateExclusions,
) -> list[LibraryFile]:
    """The one candidate gate: same artist, and not a rejected file or work (AUD-R022)."""
    return [
        f for f in _filter_to_artist(candidates, artist_normalized_name) if exclusions.allows(f)
    ]


def _exclusions_for(
    exclusions_by_identity: ExclusionsByIdentity, identity: BroadcastTrackIdentity
) -> CandidateExclusions:
    return exclusions_by_identity.get(identity.id, NO_EXCLUSIONS)


def load_exclusions(
    identities: list[BroadcastTrackIdentity], library_file_repo: LibraryFileRepository
) -> dict[UUID, CandidateExclusions]:
    """One batch lookup for every pending song's rejections, by the files' CURRENT works.

    Purged files are simply absent: their ids still exclude themselves; they add no work.
    """
    rejected = {fid for identity in identities for fid in identity.rejected_file_ids}
    if not rejected:
        return {}
    files = {f.id: f for f in library_file_repo.get_by_ids(sorted(rejected, key=str))}
    exclusions: dict[UUID, CandidateExclusions] = {}
    for identity in identities:
        if not identity.rejected_file_ids:
            continue
        works = frozenset(
            work_id
            for fid in identity.rejected_file_ids
            if (f := files.get(fid)) is not None and (work_id := f.work_id)
        )
        exclusions[identity.id] = CandidateExclusions(
            file_ids=frozenset(identity.rejected_file_ids), work_ids=works
        )
    return exclusions


def _name_lookup_candidates(
    library_file_repo: LibraryFileRepository,
    memo: _ArtistMemo,
    artist: BroadcastArtist,
    exclusions: CandidateExclusions,
) -> list[LibraryFile]:
    """Every eligible file of the artist by normalized name, tagged or not.

    The repo enforces equality on normalized_artist_name; _eligible is defense-in-depth so
    a future query loosening can't quietly reintroduce cross-artist proposals. The lookup
    limit is a bound, not a sample (SONG_NAME_LOOKUP_LIMIT): "first 100 by id" silently
    dropped candidates.
    """
    files = memo.read(
        artist,
        "files_by_name",
        lambda: library_file_repo.get_by_normalized_artist_name(
            artist.normalized_name, limit=SONG_NAME_LOOKUP_LIMIT
        ),
    )
    return _eligible(files, artist.normalized_name, exclusions)


def _better_of(
    mbid_result: IdentityMatchResult | None, name_result: IdentityMatchResult | None
) -> IdentityMatchResult | None:
    """The higher raw score of Tier 1's MBID result and its name result (AUD-R022 D13).

    Each result's status was set by _score_candidates over its own candidates, so the
    floor applies inside each; only the raw best scores are compared here. A tie keeps
    the MBID result: an artist-MBID link is the stronger signal.
    """
    if name_result is None:
        return mbid_result
    if mbid_result is None or name_result.confidence_score > mbid_result.confidence_score:
        return name_result
    return mbid_result


def _score_candidates(
    original_title: str,
    candidates: list[LibraryFile],
    tier: MatchTier,
    strong_match_threshold: int,
    title_score: TitleScore | None = None,
) -> IdentityMatchResult:
    """Score candidates against the broadcast title; return best-match result.

    original_title is the identity's raw broadcast title; it is scored as
    its broadcast_title_variants (guest credits stripped) and, when that is
    a strong match, also as its broadcast_title_core_variants (bracketed
    groups stripped), against the candidate's library_title_variants (the
    stored normalized title, and without its bracketed groups). See
    _candidate_scores for the rule and the tie-break. Both sides are
    canonical-normalized; normalize_title_for_scoring is layered on top for
    bare "feat." clauses. Single-candidate case: gap = 100 (no competition).
    A song auto-matches only at MB_AUTO_LINK_SCORE, or at strong_match_threshold
    with an MB_SCORE_GAP lead: there is no song mid-band (D12). A score under
    SONG_MIN_PRESENTATION_SCORE that does not auto-match is AUTO_REJECTED /
    LOW_CONFIDENCE (AUD-R022 D6).
    library_file_id is ALWAYS populated with best_file.id — never None.
    work_id is the file's own work_id (real works(id) reference) and is "" when
    the linked work is unknown — it is NOT recording_id as a stand-in (that
    would fail the matches.work_id FK to works(id) added in migration 0024).
    Migration 0011 backfills library_files.work_id from recordings.work_id at
    scan time, so any recording-with-a-work has lib_file.work_id populated.
    As of migration 0024 work_id is persisted on the matches row by the
    service's match_repo.create() call — "" is normalized to NULL at the
    persistence boundary in PgMatchRepository. Ties on score break by
    library_file id for determinism across runs. Caller must ensure
    candidates is non-empty.

    With ``title_score`` (V11.1 in trial mode, AUD-R100) the candidates are scored by it, on
    the raw broadcast title and the file's v11_file_title, and V11_STRONG_MATCH_SCORE stands in
    for strong_match_threshold; today's full-form score and the file id still break ties, and
    the rest of the policy is the same.
    """
    if not candidates:
        # `assert` is stripped under `python -O`; use a real guard so an
        # upstream bug surfaces as a ValueError, not a later IndexError.
        raise ValueError("_score_candidates requires at least one candidate")
    scored = _ranked(original_title, candidates, strong_match_threshold, title_score)
    strong = _strong_score(strong_match_threshold, title_score)
    return _result_of(scored, tier, strong)


def _strong_score(strong_match_threshold: int, title_score: TitleScore | None) -> int:
    """The strong-match score of the scorer: today's threshold, or V11.1's (AUD-R100)."""
    return strong_match_threshold if title_score is None else V11_STRONG_MATCH_SCORE


def _ranked(
    original_title: str,
    candidates: list[LibraryFile],
    strong_match_threshold: int,
    title_score: TitleScore | None = None,
) -> list[tuple[float, LibraryFile]]:
    """Each candidate with its best score, ranked as _score_candidates ranks them."""
    full_bcs = [normalize_title_for_scoring(t) for t in broadcast_title_variants(original_title)]
    core_bcs = [
        normalize_title_for_scoring(t) for t in broadcast_title_core_variants(original_title)
    ]

    def ranking(f: LibraryFile) -> tuple[float, float]:
        best, exact = _candidate_scores(full_bcs, core_bcs, f, strong_match_threshold)
        if title_score is not None:
            best = title_score(original_title, v11_file_title(f))
        return best, exact

    # Sort by best score DESC, then full-form score DESC, then library_file
    # id ASC so ties are resolved deterministically. Without the id
    # tie-breaker, input order (often non-deterministic from SQL) would
    # decide the match.
    ranked = sorted(
        ((*ranking(f), f) for f in candidates),
        key=lambda x: (-x[0], -x[1], str(x[2].id)),
    )
    return [(best, f) for best, _exact, f in ranked]


def _result_of(
    scored: list[tuple[float, LibraryFile]], tier: MatchTier, strong: int
) -> IdentityMatchResult:
    """The policy of _score_candidates over its ranked candidates (non-empty)."""
    top_score, best = scored[0]
    has_competitor = len(scored) > 1
    gap: float = (top_score - scored[1][0]) if has_competitor else 100.0

    rc: ReasonCode | None
    rd: str | None
    # The gap-dependent auto-match clause requires `has_competitor`: when there
    # is no real second candidate, gap is synthesized to 100 and a lone result
    # at score 85 would otherwise auto-match via the strong_match_threshold+gap
    # path. The MB_AUTO_LINK_SCORE (>= 95) path is unguarded because at that
    # confidence a token match is effectively a literal identity and a lone
    # result is still trustworthy. Songs have no mid-band auto-match (D12):
    # 56-64 always goes to review, whatever the lead.
    auto_match = top_score >= MB_AUTO_LINK_SCORE or (
        has_competitor and top_score >= strong and gap >= MB_SCORE_GAP
    )
    if auto_match:
        status, rc, rd = MatchStatus.AUTO_MATCHED, None, None
    elif top_score < SONG_MIN_PRESENTATION_SCORE:
        # The song floor (AUD-R022 D6): not worth the curator's time. The raw score is
        # compared, so 55.99 is floored although its detail text rounds to "56%".
        status = MatchStatus.AUTO_REJECTED
        rc = ReasonCode.LOW_CONFIDENCE
        rd = format_low_confidence(top_score)
    elif has_competitor and top_score >= strong:
        # AMBIGUOUS_GAP only applies when a real peer is close on score.
        # Lone candidates (synthetic gap=100) fall through to LOW_CONFIDENCE
        # so the "within 100 points" message never renders.
        status = MatchStatus.NEEDS_REVIEW
        rc = ReasonCode.AMBIGUOUS_GAP
        rd = format_ambiguous_gap(gap, MB_SCORE_GAP)
    else:
        status = MatchStatus.NEEDS_REVIEW
        rc = ReasonCode.LOW_CONFIDENCE
        rd = format_low_confidence(top_score)

    return IdentityMatchResult(
        status=status,
        tier=tier,
        confidence_score=top_score,
        library_file_id=best.id,
        # Only the file's real work_id — never recording_id as a stand-in.
        # matches.work_id is FK to works(id); recording_ids live in
        # recordings(id) and would fail the FK on persist. Migration 0011
        # already backfilled library_files.work_id from recordings.work_id,
        # so any recording-with-a-work has lib_file.work_id populated; a
        # NULL here means the work is genuinely unknown.
        work_id=best.work_id or "",
        reason_code=rc,
        reason_detail=rd,
    )


def _missing_link(detail: str) -> IdentityMatchResult:
    """A resolved log name Tier 1 cannot use: a data fault the curator should see."""
    return IdentityMatchResult(
        status=MatchStatus.NEEDS_REVIEW,
        tier=MatchTier.MUSICBRAINZ_ID_SEARCH,
        confidence_score=0.0,
        library_file_id=None,
        reason_code=ReasonCode.MISSING_MATCH_RECORD,
        reason_detail=detail,
    )


# A matched name with no eligible candidate at all: auto_rejected (AUD-R022 D6).
_NO_LOCAL_FILES = IdentityMatchResult(
    status=MatchStatus.AUTO_REJECTED,
    tier=MatchTier.MUSICBRAINZ_ID_SEARCH,
    confidence_score=0.0,
    library_file_id=None,
    reason_code=ReasonCode.NO_LOCAL_FILES,
    reason_detail="Artist MBID confirmed but no matching local recording found",
)


@dataclass(frozen=True)
class _Line:
    """One song Tier 1 decides: the line, its matched name, what the name's active links reach,
    and the line's rejections."""

    identity: BroadcastTrackIdentity
    artist: BroadcastArtist
    reach: LinkReach
    exclusions: CandidateExclusions

    def same_name(self, file: LibraryFile) -> bool:
        """Whether the file is under the name's spelling (C16), never a capped-lookup test."""
        return file.audio.normalized_artist_name == self.artist.normalized_name


def _active_links(links: LogNameLinkService | None, broadcast_artist_id: UUID) -> list[LogNameLink]:
    """The name's ACTIVE links in Tier 1's order (manual first, then the strongest, then the
    oldest; SPEC 1a S7), from one read of the links per stage (the caller memoizes it).

    The first is the link whose faults Tier 1 reports; the composed rule (no candidate port)
    makes each of them its own group, as the candidate port's ``linked_groups`` does.
    """
    if links is None:
        return []
    return links.tier1_links(broadcast_artist_id)


def _strictly_better(
    challenger: IdentityMatchResult | None, held: IdentityMatchResult | None
) -> IdentityMatchResult | None:
    """Step B displaces Step A only with a strictly higher score (a tie keeps Step A)."""
    if challenger is not None and (
        held is None or challenger.confidence_score > held.confidence_score
    ):
        return challenger
    return held


def _settled(result: IdentityMatchResult | None, rivals: list[Scored]) -> bool:
    """A same-name auto-match no rival reaches in score: decided, as today. The rivals are
    the link-only files and the same-name files reached only through a no-MBID link."""
    return (
        result is not None
        and result.status == MatchStatus.AUTO_MATCHED
        and all(s.score < result.confidence_score for s in rivals)
    )


def _present(file: LibraryFile) -> bool:
    return file.file_status == FileStatus.PRESENT


def _first_per_file(scored: list[Scored]) -> list[Scored]:
    """Each file once, as the earliest step scored it (A, then B, then C)."""
    seen: set[UUID] = set()
    kept: list[Scored] = []
    for entry in scored:
        if entry.file.id not in seen:
            seen.add(entry.file.id)
            kept.append(entry)
    return kept


class ResolvedArtistMbidStrategy:
    """Tier 1 — the matched name's candidates by the one song-candidate rule (phase 4.3 PR 2a,
    SPEC S1, S7; AUD-R121).

    The name's active links (phase 1a S7: manual first, then the strongest, then the oldest)
    reach files through their artists' merge groups, by tag or by credit (the candidate port;
    without it, each link's current artist-MBID tag only). The first link's faults are data
    faults, as before (MISSING_MATCH_RECORD).

    Step A: the link-reached files through a group with an MBID (no API call).
    Step B: MB recording searches, one per linked MBID in link order (root first), through the
            run's one RecordingSearch, when the reach check (AUD-R031) is True for any of them;
            the hits' same-name files are pooled and scored together. The first transient
            failure defers the whole song (AUD-R028, D16). Skipped when a link-only Step A
            best is at the strong threshold or more by today's scorer, in both trial chains:
            that song is decided locally.
    Step C: name-based fuzzy match over every same-name file, tagged or not (AUD-R022 D13),
            plus the files reached only through a link with no MBID; the higher score wins and
            a tie keeps A/B among same-name files, unless two linked acts share the best score
            (L3, E1 across steps), which goes to review.

    The same-name side is decided as today; ``song_candidate_rule.decide`` settles it against
    the link-only files (ties, the lead, copies of one work, a rejected file on record).

    Gate: artist.match_status in {AUTO_MATCHED, MANUAL_MATCHED}. Once inside
    the gate, apply() ALWAYS returns a non-None result. Returning None for a
    resolved artist would strand the identity because Tier 2 also gates on
    unresolved artists.
    """

    def __init__(
        self,
        library_file_repo: LibraryFileRepository,
        link_repo: LogNameLinkRepository | None,
        mb_client: MusicBrainzClientProtocol,
        catalog_repo: ArtistCatalogRepository,
        strong_match_threshold: int = 80,
        *,
        exclusions_by_identity: ExclusionsByIdentity | None = None,
        recording_search: RecordingSearch | None = None,
        recording_search_reach: RecordingSearchReachRepository | None = None,
        song_candidates: SongCandidateRepository | None = None,
    ) -> None:
        self._library_file_repo = library_file_repo
        # The one song-candidate rule's reads (phase 4.3 PR 2a, SPEC S1). None: composed from
        # the ports here (each active link's artist-MBID tag; no credits, no merges).
        self._song_candidates = song_candidates
        # None: no links, so every resolved name is a data fault (MISSING_MATCH_RECORD).
        self._links = None if link_repo is None else LogNameLinkService(link_repo, catalog_repo)
        # Step B's search. build_identity_engine passes one per run, so the
        # MusicBrainz cut-off counts across the run's songs (AUD-R028, D16).
        self._recording_search = recording_search or RecordingSearch(mb_client)
        # Step B's pre-check; None searches for every song that reaches Step B.
        self._recording_search_reach = recording_search_reach
        self._reach_by_artist: dict[tuple[str, str], bool] = {}
        self._catalog_repo = catalog_repo
        self._strong_match_threshold = strong_match_threshold
        self._exclusions_by_identity = exclusions_by_identity or {}
        self._memo = _ArtistMemo()
        # None: today's title scorer. A twin from scored_by holds V11.1 (trial mode).
        self._title_score: TitleScore | None = None

    def scored_by(self, title_score: TitleScore) -> Self:
        """This strategy with every title scored by ``title_score`` (trial mode, AUD-R100).

        The twin shares this one's reads: its artist memo, Step B's pre-check answers and its
        RecordingSearch, so trial mode reads each artist once and searches once per song.
        """
        twin = copy.copy(self)
        twin._title_score = title_score
        return twin

    def apply(
        self,
        identity: BroadcastTrackIdentity,
        artist: BroadcastArtist,
    ) -> IdentityMatchResult | None:
        if artist.match_status not in {
            MatchStatus.AUTO_MATCHED,
            MatchStatus.MANUAL_MATCHED,
        }:
            return None

        fault = self._link_fault(artist)
        if fault is not None:
            return fault
        line = _Line(
            identity=identity,
            artist=artist,
            reach=self._memo.read(artist, "reach", lambda: self._link_reach(artist)),
            exclusions=_exclusions_for(self._exclusions_by_identity, identity),
        )
        result = self._decide(line)
        # No candidate at all: auto_rejected (AUD-R022 D6). MISSING_MATCH_RECORD stays
        # NEEDS_REVIEW: it is a data fault the curator should see.
        return _NO_LOCAL_FILES if result is None else result

    def _links_of(self, artist: BroadcastArtist) -> list[LogNameLink]:
        return self._memo.read(artist, "links", lambda: _active_links(self._links, artist.id))

    def _catalog_artist(self, artist: BroadcastArtist, artist_id: str) -> Artist | None:
        return self._memo.read(
            artist, f"catalog:{artist_id}", lambda: self._catalog_repo.get_by_id(artist_id)
        )

    def _link_fault(self, artist: BroadcastArtist) -> IdentityMatchResult | None:
        """The data faults of the name's first link (MISSING_MATCH_RECORD); None: none."""
        links = self._links_of(artist)
        if not links:
            # No active link. The detail keeps its pre-1a wording, which the locked snapshot pins.
            return _missing_link(
                "Artist is resolved but no match record found — data inconsistency"
            )
        catalog_artist = self._catalog_artist(artist, links[0].artist_id)
        if catalog_artist is None:
            return _missing_link("Artist link points at no catalog artist")
        if catalog_artist.mbid is not None and not catalog_artist.mbid.strip():
            # A blank MBID would poison both the local lookup and the MusicBrainz query.
            return _missing_link("Artist match row has no valid target_id")
        return None

    def _link_reach(self, artist: BroadcastArtist) -> LinkReach:
        """What the name's active links reach: the candidate port's one read, or composed."""
        if self._song_candidates is not None:
            return reach_from_port(self._song_candidates, artist)
        return composed_reach(
            self._links_of(artist),
            lambda artist_id: self._current_mbid(artist, artist_id),
            lambda mbid: self._files_by_mbid(artist, mbid),
        )

    def _current_mbid(self, artist: BroadcastArtist, artist_id: str) -> str | None:
        """The linked catalog artist's current MBID (never the link's copy); None: none."""
        catalog_artist = self._catalog_artist(artist, artist_id)
        mbid = None if catalog_artist is None else catalog_artist.mbid
        return mbid if mbid is not None and mbid.strip() else None

    def _files_by_mbid(self, artist: BroadcastArtist, mbid: str) -> list[LibraryFile]:
        return self._memo.read(
            artist,
            f"files_by_mbid:{mbid}",
            lambda: self._library_file_repo.get_by_artist_mbid(mbid),
        )

    def _decide(self, line: _Line) -> IdentityMatchResult | None:
        """Steps A, B and C, in that order, then the rule between the two sides (rules 1-5).

        The same-name side runs as today: an auto-match that no link-only file, and no
        same-name file reached only through a link with no MBID, reaches in score returns at
        once, so it reads nothing by name and searches nothing more. A link-only file that is
        not present is no candidate at all (the coordinator's L1, 2026-12-27): only a
        same-name file keeps today's "any status" reach."""
        reached = [
            c.file
            for c in line.reach.reached.values()
            if line.exclusions.allows(c.file) and (line.same_name(c.file) or _present(c.file))
        ]
        step_a = [f for f in reached if line.same_name(f) and line.reach.via_an_mbid(f.id)]
        a_result, a_scored = self._step(line, step_a, MatchTier.MUSICBRAINZ_ID_EXACT)
        link_only = self._link_only(line, [f for f in reached if not line.same_name(f)])
        # L3: a same-name file reached only by a no-MBID link (Step C) can tie a Step A one.
        rivals = [
            *link_only,
            *self._scored(
                line,
                [f for f in reached if line.same_name(f) and not line.reach.via_an_mbid(f.id)],
                MatchTier.LOCAL_FILE_FUZZY,
            ),
        ]
        if _settled(a_result, rivals):
            return a_result
        b_scored: list[Scored] = []
        mbid_result = a_result
        if not self._decided_locally(line, link_only):
            b_result, b_scored = self._step_b(line)
            mbid_result = _strictly_better(b_result, a_result)
            if _settled(mbid_result, rivals):
                return mbid_result
        same_names = self._same_name_files(line)
        c_result, c_scored = self._step(line, same_names, MatchTier.LOCAL_FILE_FUZZY)
        same_scored = _first_per_file([*a_scored, *b_scored, *c_scored])
        kept = song_candidate_rule.one_copy_per_work(link_only, same_scored)
        same = _better_of(mbid_result, c_result)
        sides = Sides(
            # L3 (E1 across steps): two linked acts that share the same-name side's best score.
            same=None
            if same is None
            else song_candidate_rule.with_two_acts(same, same_scored, line.reach.groups),
            same_scored=same_scored,
            link=self._link_side(line, kept, link_only),
            link_scored=kept,
            groups=line.reach.groups,
            strong=self._strong(),
            rejected=bool(line.identity.rejected_file_ids),
        )
        return song_candidate_rule.decide(sides)

    def _strong(self) -> int:
        return _strong_score(self._strong_match_threshold, self._title_score)

    def _scored(self, line: _Line, files: list[LibraryFile], tier: MatchTier) -> list[Scored]:
        """The files ranked as _score_candidates ranks them, each with its score and groups."""
        ranked = _ranked(
            line.identity.original_title, files, self._strong_match_threshold, self._title_score
        )
        return [
            Scored(score, f, tier, line.reach.groups_of(f.id), line.same_name(f))
            for score, f in ranked
        ]

    def _step(
        self, line: _Line, files: list[LibraryFile], tier: MatchTier
    ) -> tuple[IdentityMatchResult | None, list[Scored]]:
        """One step's result over its same-name files, as today, a tie when two linked acts
        share its best score (E1); None when the step has no candidate."""
        scored = self._scored(line, files, tier)
        if not scored:
            return None, []
        result = _result_of([(s.score, s.file) for s in scored], tier, self._strong())
        return song_candidate_rule.with_two_acts(result, scored, line.reach.groups), scored

    def _link_only(self, line: _Line, files: list[LibraryFile]) -> list[Scored]:
        """The link-only files scored, each at its step's tier (A through an MBID, else C)."""
        scored = self._scored(line, files, MatchTier.MUSICBRAINZ_ID_EXACT)
        return [replace(s, tier=line.reach.link_tier(s.file.id)) for s in scored]

    def _link_side(
        self, line: _Line, kept: list[Scored], link_only: list[Scored]
    ) -> IdentityMatchResult | None:
        """The link-only files' own result, their lead counted among themselves (ask 3), and
        against the copies rule 4 dropped (the coordinator's L2)."""
        if not kept:
            return None
        result = _result_of([(s.score, s.file) for s in kept], kept[0].tier, self._strong())
        result = song_candidate_rule.with_two_acts(result, kept, line.reach.groups)
        return song_candidate_rule.with_dropped_copies(result, kept, link_only, line.reach.groups)

    def _decided_locally(self, line: _Line, link_only: list[Scored]) -> bool:
        """A link-only Step A best at the strong threshold or more is decided by Steps A and C
        with no MusicBrainz call, so it is never deferred (S1), whatever Step A's same-name
        result: Steps A and C and the rule decide it (a strictly higher same-name file still
        wins). Today's scorer and threshold decide it in both trial chains, so a song is never
        deferred because one chain searched."""
        step_a = [s.file for s in link_only if s.tier == MatchTier.MUSICBRAINZ_ID_EXACT]
        if not step_a:
            return False
        today = _ranked(line.identity.original_title, step_a, self._strong_match_threshold)
        return today[0][0] >= self._strong_match_threshold

    def _same_name_files(self, line: _Line) -> list[LibraryFile]:
        """Step C's same-name part: the port's, or every file by name (SONG_NAME_LOOKUP_LIMIT).

        From the port, as today's Step C: the present files, plus the files reached only
        through a link with no MBID, which have no other step (L1 keeps them at any status). A
        file that is not present but is reached through an MBID is a Step A candidate only, as
        today (rule 6)."""
        if line.reach.same_name is not None:
            names = [
                f for f in line.reach.same_name if _present(f) or not line.reach.via_an_mbid(f.id)
            ]
            return _eligible(names, line.artist.normalized_name, line.exclusions)
        return _name_lookup_candidates(
            self._library_file_repo, self._memo, line.artist, line.exclusions
        )

    def _step_b(self, line: _Line) -> tuple[IdentityMatchResult | None, list[Scored]]:
        """Step B over every linked MBID, when the reach check says any could add a file.

        Raises MusicBrainzUnavailableError when MusicBrainz cannot answer (a transient
        failure, or the run's cut-off): apply() then raises too, so the song is deferred whole
        and no later MBID is searched (AUD-R028, D16). A song whose name has no file the
        search could add makes no call, so an outage never defers it (AUD-R031).
        """
        mbids = line.reach.mbids()
        if not any(self._search_could_add_a_file(mbid, line.artist) for mbid in mbids):
            return None, []
        hits = self._recording_hits(line.identity, mbids)
        # A local file can be tagged with someone else's recording_mbid (cover versions,
        # mistags, MB recording merges): only the name's own files are kept, never one a
        # recording MBID alone admits. Every link-reached file is Step A's or Step C's already.
        eligible = _eligible(hits, line.artist.normalized_name, line.exclusions)
        return self._step(line, eligible, MatchTier.MUSICBRAINZ_ID_SEARCH)

    def _recording_hits(
        self, identity: BroadcastTrackIdentity, mbids: list[str]
    ) -> list[LibraryFile]:
        """Every local file of every recording each MBID's search finds, each file once."""
        title = broadcast_title_variants(identity.original_title)[0]
        seen: set[UUID] = set()
        files: list[LibraryFile] = []
        for mbid in mbids:
            for recording in self._recording_search.search(mbid, title):
                rec_id = recording.get("id")
                if rec_id is None:
                    continue
                for lib_file in self._library_file_repo.get_by_recording_mbid(rec_id):
                    if lib_file.id not in seen:
                        seen.add(lib_file.id)
                        files.append(lib_file)
        return files

    def _search_could_add_a_file(self, mbid: str, artist: BroadcastArtist) -> bool:
        """Whether the artist has a file Step B could add to Step A's, asked once per run.

        Step B keeps only present files with the artist's normalized name that carry a
        recording_mbid. A file tagged with the artist MBID is already Step A's candidate, and
        its score does not depend on the other candidates, so finding it again never beats
        Step A (profile 2026-10-18: 11,778 searches, 0 songs won).
        """
        if self._recording_search_reach is None:
            return True
        key = (artist.normalized_name, mbid)
        if key not in self._reach_by_artist:
            self._reach_by_artist[key] = self._recording_search_reach.has_file_beyond_artist_mbid(
                artist.normalized_name, mbid
            )
        return self._reach_by_artist[key]


class BroadcastToLocalStrategy:
    """Tier 2 — fuzzy fallback when artist MBID is not yet confirmed.

    Never fires for resolved artists — Tier 1 always returns a concrete result
    for resolved artists, so the engine never reaches Tier 2 in that case.
    The gate below is a defensive guard. Its result for a song of a rejected name
    is held for review after the run combines its chains (``SongEngines.resolve``, R-1).
    """

    def __init__(
        self,
        library_file_repo: LibraryFileRepository,
        strong_match_threshold: int = 80,
        *,
        exclusions_by_identity: ExclusionsByIdentity | None = None,
    ) -> None:
        self._library_file_repo = library_file_repo
        self._strong_match_threshold = strong_match_threshold
        self._exclusions_by_identity = exclusions_by_identity or {}
        self._memo = _ArtistMemo()
        # None: today's title scorer. A twin from scored_by holds V11.1 (trial mode).
        self._title_score: TitleScore | None = None

    def scored_by(self, title_score: TitleScore) -> Self:
        """This strategy with every title scored by ``title_score`` (trial mode, AUD-R100).

        The twin shares this one's artist memo, so trial mode reads each artist once.
        """
        twin = copy.copy(self)
        twin._title_score = title_score
        return twin

    def apply(
        self,
        identity: BroadcastTrackIdentity,
        artist: BroadcastArtist,
    ) -> IdentityMatchResult | None:
        if artist.match_status in {
            MatchStatus.AUTO_MATCHED,
            MatchStatus.MANUAL_MATCHED,
        }:
            return None

        candidate_files = _name_lookup_candidates(
            self._library_file_repo,
            self._memo,
            artist,
            _exclusions_for(self._exclusions_by_identity, identity),
        )
        if not candidate_files:
            # No candidate at all: auto_rejected (AUD-R022 D6).
            return IdentityMatchResult(
                status=MatchStatus.AUTO_REJECTED,
                tier=MatchTier.LOCAL_FILE_FUZZY,
                confidence_score=0.0,
                library_file_id=None,
                reason_code=ReasonCode.NO_CANDIDATES,
                reason_detail=(f"No library files found for artist '{artist.original_name}'"),
            )
        return _score_candidates(
            identity.original_title,
            candidate_files,
            tier=MatchTier.LOCAL_FILE_FUZZY,
            strong_match_threshold=self._strong_match_threshold,
            title_score=self._title_score,
        )


def hold_name_rejected(
    result: IdentityMatchResult, name_status: MatchStatus
) -> IdentityMatchResult:
    """A song's run result, never an auto-match while its log name is rejected.

    Phase 4.3 R-1 (Lance, 2026-12-24: "Hold for review", then "Do the recommended"): the old
    artist stage's cascade rejected an auto_rejected name's pending songs in bulk. With it
    retired, song matching decides a rejected name's songs by name and title (Tier 2: Tier 1
    reads only a matched name), and a song the run would auto-match goes to review instead,
    with its file, tier and score, whether the name is auto_rejected or manual_rejected
    (``NAME_HOLD_STATUSES``). Every other result is kept as it is. It is applied once, to the
    combined result (``SongEngines.resolve``), so in trial mode both scorers are compared as
    before (AUD-R100, AUD-R101) and the hold changes only what both would auto-match. The
    title-scoring dry run applies it the same way. A re-check keeps a held song in review
    until its name is matched (``rewind_undecided``).
    """
    if name_status not in NAME_HOLD_STATUSES or result.status != MatchStatus.AUTO_MATCHED:
        return result
    return replace(
        result,
        status=MatchStatus.NEEDS_REVIEW,
        reason_code=ReasonCode.NAME_REJECTED,
        reason_detail=format_name_rejected(result.confidence_score),
    )


@dataclass(frozen=True)
class SongPerformances:
    """What a new automatic match's performance is read and stored through (phase 4.3 PR 2b,
    SPEC S3): the reads, and the performances port that gives a stored performance its
    preferred copy (3a S5)."""

    reads: SongPerformanceRepository
    performances: PerformanceRepository


class MatchPerformanceStep:
    """S3 for one run (phase 4.3 PR 2b; SPEC S3, E3, D6, D18; AUD-R122).

    An AUTO_MATCHED result of a name with an active link asks ``performance_for_match`` about
    its file's work: a ``credit`` or ``shared_artist`` answer is kept on the result for the
    run to store, and a line whose act has no performance that plays by itself goes to review
    as NO_PERFORMANCE_BY_PERFORMER, its file, tier and score kept. Every other result, a name
    with no active link (E5), and every result before ``library.performances_built`` is set
    (D18 ask 9), comes back unchanged; the first line a run skips for the flag is logged once,
    at INFO, as ``match_performances_waiting`` (ask 9(c)). The line's artists are its active
    links' artists, as Credit picks reads them; the built flag and each name's links are read
    once per run.

    The work's default is its main copy's performance as matching will leave it (SPEC D19,
    "Keep the main copy"): ``master_selection_service.main_copy_file_id`` over the work's own
    files, the rule (``matching_pick``) the run's write after its commit uses, so the pick is
    decided before S3 answers and the matching dry run gives the same answer without storing
    it. Each work's default is worked out once per run. A file whose work comes only through
    its recording keeps the work's stored default: the run stores no pick for that work.
    """

    def __init__(self, ports: SongPerformances, links: LogNameLinkService) -> None:
        self._reads = ports.reads
        self._links = links
        self._built: bool | None = None
        self._artists: dict[UUID, frozenset[str]] = {}
        self._defaults: dict[str, UUID | None] = {}

    def settle(
        self, result: IdentityMatchResult, identity: BroadcastTrackIdentity, artist: BroadcastArtist
    ) -> IdentityMatchResult:
        if result.status != MatchStatus.AUTO_MATCHED or result.library_file_id is None:
            return result
        line_artists = self._line_artists(artist)
        if not line_artists or not self._performances_built():
            return result
        work = self._reads.work_of_file(result.library_file_id)
        if work is not None and work.work_id == result.work_id:
            # The work the run stores its main-copy pick for (the file's own); a work reached
            # only through the file's recording keeps its stored default, as nothing stores a
            # pick for it.
            work = replace(work, default_performance_id=self._main_copy_default(work.work_id))
        credited = {a for p in (work.performances if work else ()) for a in p.artists}
        primary_of = self._reads.primaries(line_artists | credited)
        answer = performance_for_match(
            line_artists, title_version_text(identity.original_title), work, primary_of
        )
        if answer.outcome == MatchPerformanceOutcome.STORE:
            return replace(result, performance_id=answer.performance_id)
        if answer.outcome == MatchPerformanceOutcome.REVIEW:
            return replace(
                result,
                status=MatchStatus.NEEDS_REVIEW,
                reason_code=ReasonCode.NO_PERFORMANCE_BY_PERFORMER,
                reason_detail=format_no_performance_by_performer(result.confidence_score),
            )
        return result

    def _performances_built(self) -> bool:
        if self._built is None:
            self._built = self._reads.performances_built()
            if not self._built:
                logger.info("match_performances_waiting", waiting_for=PERFORMANCES_BUILT_SETTING)
        return self._built

    def _main_copy_default(self, work_id: str) -> UUID | None:
        if work_id not in self._defaults:
            file_id = master_selection_service.main_copy_file_id(
                self._reads.master_of(work_id), self._reads.work_files(work_id)
            )
            self._defaults[work_id] = (
                self._reads.performance_of_file(file_id) if file_id is not None else None
            )
        return self._defaults[work_id]

    def _line_artists(self, artist: BroadcastArtist) -> frozenset[str]:
        if artist.id not in self._artists:
            self._artists[artist.id] = frozenset(
                link.artist_id for link in self._links.tier1_links(artist.id)
            )
        return self._artists[artist.id]


class IdentityMatchingEngine:
    """Iterates strategies in order; returns first non-None result.

    No persistence — the service function (match_identities_for_playlist)
    owns all DB writes.
    """

    def __init__(self, strategies: list[IdentityMatchingStrategy]) -> None:
        self._strategies = strategies

    def resolve(
        self,
        identity: BroadcastTrackIdentity,
        artist: BroadcastArtist,
    ) -> IdentityMatchResult | None:
        for strategy in self._strategies:
            result = strategy.apply(identity, artist)
            if result is not None:
                return result
        return None


def trial_result(today: IdentityMatchResult, trial: IdentityMatchResult) -> IdentityMatchResult:
    """A song's result in trial mode (AUD-R100, amended by AUD-R101).

    ``today`` is today's strategy chain's result, ``trial`` the same chain's with V11.1 scoring
    the titles. V11.1 alone decides whether the song is hidden (auto_rejected): when both hide
    it the result is today's, and when only V11.1 does it is V11.1's, with
    TITLE_SCORES_DISAGREE. The song auto-matches only when both auto-match the same file; the
    result is then today's. Every other song goes to review, showing V11.1's file, score and
    tier, with TITLE_SCORES_DISAGREE when the two differ in status or file, else V11.1's
    reason. A result no title score went into (no candidate, for one) is the same in both, so
    it comes back unchanged.
    """
    if today.status == trial.status == MatchStatus.AUTO_REJECTED:
        return today
    agree = today.status == trial.status and today.library_file_id == trial.library_file_id
    if agree and today.status == MatchStatus.AUTO_MATCHED:
        return today
    if agree:
        return replace(trial, status=MatchStatus.NEEDS_REVIEW)
    hidden = trial.status == MatchStatus.AUTO_REJECTED
    return replace(
        trial,
        status=MatchStatus.AUTO_REJECTED if hidden else MatchStatus.NEEDS_REVIEW,
        reason_code=ReasonCode.TITLE_SCORES_DISAGREE,
        reason_detail=format_title_scores_disagree(today.confidence_score, trial.confidence_score),
    )


@dataclass(frozen=True)
class IdentityMatchingRepos:
    """The repositories match_identities_for_playlist reads from and writes through.

    Every new collaborator this function needs means editing this dataclass and
    the one place that builds it (identity_matching_tasks.py), not the
    function signature — see AUD-015 and the precedent EnrichmentRepos set in
    library_enrichment_service.py.
    """

    track_identity_repo: BroadcastTrackIdentityRepository
    broadcast_artist_repo: BroadcastArtistRepository
    match_repo: MatchRepository
    library_file_repo: LibraryFileRepository
    catalog_repo: ArtistCatalogRepository
    # Step B's pre-check (AUD-R031). None: every song that reaches Step B searches.
    recording_search_reach: RecordingSearchReachRepository | None = None
    # Tier 1's link reader (phase 1a S7). None: no links, so a resolved name is a data fault;
    # the tasks always pass it (tests/services/test_matching_repos_wiring.py).
    link_repo: LogNameLinkRepository | None = None
    # The not-an-artist list (phase 1c, C7): no line of a listed name is decided
    # (lines_to_match). None: nothing is listed; the task and the dry run pass it.
    placeholders: LogNamePlaceholderRepository | None = None
    # A new automatic match's performance (phase 4.3 PR 2b, SPEC S3; AUD-R122). None: no
    # performance is asked or stored, as before; the task and the matching dry run pass
    # PgSongPerformanceRepository (tests/services/test_song_performance_wiring.py). It comes
    # before song_candidates, which 2a's locked wiring test keeps last (every build is by
    # keyword).
    song_performances: SongPerformances | None = None
    # The one song-candidate rule's reads (phase 4.3 PR 2a, SPEC S1): Tier 1's candidates. None:
    # the rule is composed from the ports above (no credits, no merges); the task and both dry
    # runs pass PgSongCandidateRepository (tests/services/test_song_ports_wiring.py).
    song_candidates: SongCandidateRepository | None = None


@dataclass(frozen=True)
class IdentityEngineInputs:
    """What the identity engine is built from (phase 0b, S6).

    match_identities_for_playlist builds its engine from one of these, and so does the
    gate's matching dry run (scripts/dry_run_matching.py), so a dry run decides what the
    task would. ``recording_search`` is one per run (AUD-R028, D16); ``exclusions_by_identity``
    comes from load_exclusions over the run's songs.
    """

    repos: IdentityMatchingRepos
    mb_client: MusicBrainzClientProtocol
    strong_match_threshold: int
    recording_search: RecordingSearch
    exclusions_by_identity: ExclusionsByIdentity
    # Trial mode (AUD-R100): V11.1, which scores the titles of a second chain. None: today's
    # scorer alone. In trial mode ``recording_search`` should remember its answers.
    trial_title_score: TitleScore | None = None


def build_identity_engine(inputs: IdentityEngineInputs) -> SongEngines:
    """MBID fast path (with its MusicBrainz recording search) → fuzzy fallback.

    With ``trial_title_score`` (V11.1, trial mode) the same chain again, its titles scored by
    it; it shares the first chain's reads and search.
    """
    repos = inputs.repos
    exclusions_by_identity = inputs.exclusions_by_identity
    mbid_path = ResolvedArtistMbidStrategy(
        repos.library_file_repo,
        repos.link_repo,
        inputs.mb_client,
        repos.catalog_repo,
        inputs.strong_match_threshold,
        exclusions_by_identity=exclusions_by_identity,
        recording_search=inputs.recording_search,
        recording_search_reach=repos.recording_search_reach,
        song_candidates=repos.song_candidates,
    )
    fuzzy_fallback = BroadcastToLocalStrategy(
        repos.library_file_repo,
        inputs.strong_match_threshold,
        exclusions_by_identity=exclusions_by_identity,
    )
    trial_title_score = inputs.trial_title_score
    trial = (
        IdentityMatchingEngine(
            [
                mbid_path.scored_by(trial_title_score),
                fuzzy_fallback.scored_by(trial_title_score),
            ]
        )
        if trial_title_score is not None
        else None
    )
    performances = (
        None
        if repos.song_performances is None or repos.link_repo is None
        else MatchPerformanceStep(
            repos.song_performances, LogNameLinkService(repos.link_repo, repos.catalog_repo)
        )
    )
    return SongEngines(
        today=IdentityMatchingEngine([mbid_path, fuzzy_fallback]),
        trial=trial,
        recording_search=inputs.recording_search,
        performances=performances,
    )


def resolve_one_line(
    identity: BroadcastTrackIdentity,
    artist: BroadcastArtist | None,
    engine: SongEngines,
) -> IdentityMatchResult:
    """The decision for one song: the engine's, or one of the three the run makes itself.

    - No artist row (an orphan): NEEDS_REVIEW / ORPHANED_IDENTITY, so it surfaces in review
      tooling and stops getting reprocessed on every matching run.
    - Step B could not reach MusicBrainz (AUD-R028, D16): _MB_DEFERRAL, the song deferred
      whole; the rest of the playlist carries on.
    - The engine exhausted all strategies: AUTO_REJECTED / NO_CANDIDATES. Should not happen
      given the strategies' defensive exhaustiveness; no candidate means AUTO_REJECTED
      (AUD-R022 D6), never stuck PENDING.

    None of the three has a file. A permanent MusicBrainz error propagates.
    """
    if artist is None:
        return IdentityMatchResult(
            status=MatchStatus.NEEDS_REVIEW,
            tier=MatchTier.UNCLASSIFIED,
            confidence_score=0.0,
            library_file_id=None,
            reason_code=ReasonCode.ORPHANED_IDENTITY,
            reason_detail=(f"No broadcast_artist row for id {identity.broadcast_artist_id}"),
        )
    try:
        result = engine.resolve(identity, artist)
    except MusicBrainzUnavailableError:
        return _MB_DEFERRAL
    if result is None:
        return IdentityMatchResult(
            status=MatchStatus.AUTO_REJECTED,
            tier=MatchTier.UNCLASSIFIED,
            confidence_score=0.0,
            library_file_id=None,
            reason_code=ReasonCode.NO_CANDIDATES,
            reason_detail=("All matching strategies exhausted — no result produced"),
        )
    return result


@dataclass(frozen=True)
class SongEngines:
    """The strategy chains of one run of song matching (build_identity_engine)."""

    today: IdentityMatchingEngine
    # Trial mode (AUD-R100): the same chain with V11.1 scoring the titles. None without it.
    trial: IdentityMatchingEngine | None
    # Step B's search, one per run: the MusicBrainz cut-off counts this run's songs only
    # (AUD-R028, D16). In trial mode both chains share it, and it remembers its answers.
    recording_search: RecordingSearch
    # S3 (phase 4.3 PR 2b): a new automatic match's performance. None: none is asked.
    performances: MatchPerformanceStep | None = None

    def resolve(
        self, identity: BroadcastTrackIdentity, artist: BroadcastArtist
    ) -> IdentityMatchResult | None:
        """Today's result for the song or, in trial mode, the trial_result of both chains,
        held for review if it would auto-match a song of an auto_rejected or manual_rejected
        name (R-1, ``hold_name_rejected``). Last, an automatic match of a linked name takes
        its performance, or goes to review when its act has none (S3,
        ``MatchPerformanceStep``), so trial mode compares both scorers as before and S3 sees
        only what both would auto-match.

        Raises MusicBrainzUnavailableError when either chain's Step B cannot reach
        MusicBrainz, so the song is deferred whole (AUD-R028), even when today's chain alone
        would decide it.
        """
        today = self.today.resolve(identity, artist)
        if today is None:
            return None
        if self.trial is None:
            return self._settle(hold_name_rejected(today, artist.match_status), identity, artist)
        trial = self.trial.resolve(identity, artist)
        combined = today if trial is None else trial_result(today, trial)
        return self._settle(hold_name_rejected(combined, artist.match_status), identity, artist)

    def _settle(
        self, result: IdentityMatchResult, identity: BroadcastTrackIdentity, artist: BroadcastArtist
    ) -> IdentityMatchResult:
        if self.performances is None:
            return result
        return self.performances.settle(result, identity, artist)


def build_song_engines(
    songs: list[BroadcastTrackIdentity],
    repos: IdentityMatchingRepos,
    mb_client: MusicBrainzClientProtocol,
    strong_match_threshold: int = 80,
    *,
    trial_title_score: TitleScore | None = None,
) -> SongEngines:
    """The strategy chains for one run over ``songs`` (build_identity_engine's).

    The songs' rejections are read once, here, and Step B's search is one per run (AUD-R028,
    D16); in trial mode it remembers its answers, so both chains search once per song.
    """
    return build_identity_engine(
        IdentityEngineInputs(
            repos=repos,
            mb_client=mb_client,
            strong_match_threshold=strong_match_threshold,
            recording_search=RecordingSearch(
                mb_client, remember_answers=trial_title_score is not None
            ),
            exclusions_by_identity=load_exclusions(songs, repos.library_file_repo),
            trial_title_score=trial_title_score,
        )
    )


def match_identities_for_playlist(
    playlist_id: UUID,
    repos: IdentityMatchingRepos,
    mb_client: MusicBrainzClientProtocol,
    strong_match_threshold: int = 80,
    progress: MatchingProgress = NO_PROGRESS,
    *,
    trial_title_score: TitleScore | None = None,
) -> list[str]:
    """Resolve pending identities for a playlist.

    The strategies are build_song_engines'. Persistence lives here, not in strategies.

    ``trial_title_score`` (V11.1) turns on trial mode (AUD-R100): every song is resolved by
    the chain twice, once with each title scorer, and takes their trial_result. MusicBrainz is
    then searched at most once per song, for both chains. None: today's scorer alone.

    Returns list of work_ids for newly AUTO_MATCHED identities so the caller
    can trigger downstream master-selection recalculation. This return
    contract is preserved from the legacy implementation.

    A song whose MusicBrainz recording search fails transiently is deferred and the run
    carries on; a permanent MusicBrainz error propagates (AUD-R028, D16).

    ``progress`` ticks once per pending song, after its result is written (spec 2026-10-17).

    A pending song of a name on the not-an-artist list is left as it is (``lines_to_match``).
    """
    pending = repos.track_identity_repo.get_pending_for_playlist(playlist_id)
    if not pending:
        logger.info("no_pending_identities", playlist_id=str(playlist_id))
        return []

    # Resolve artists up-front to avoid N+1 queries inside the loop.
    artist_ids = [identity.broadcast_artist_id for identity in pending]
    artists_by_id = {a.id: a for a in repos.broadcast_artist_repo.get_by_ids(artist_ids)}
    pending = lines_to_match(pending, artists_by_id, repos.placeholders)
    if not pending:
        logger.info("no_pending_identities", playlist_id=str(playlist_id))
        return []

    engines = build_song_engines(
        pending, repos, mb_client, strong_match_threshold, trial_title_score=trial_title_score
    )

    auto_matched = 0
    auto_rejected = 0
    needs_review = 0
    deferred = 0
    decided_meanwhile = 0
    work_ids: list[str] = []
    # A name listed while this run matches (phase 1c S6): the list is read again as each
    # artist's songs begin, and a listed name's songs are passed by.
    checked: dict[UUID, bool] = {}

    # Each artist's songs together, so the strategies read each artist once (_ArtistMemo).
    song_matches = SongMatchService(repos.match_repo)
    for identity in ticking(group_by_artist(pending), progress):
        artist = artists_by_id.get(identity.broadcast_artist_id)
        if artist is not None and repos.placeholders is not None:
            if artist.id not in checked:
                checked[artist.id] = bool(repos.placeholders.listed({artist.normalized_name}))
            if checked[artist.id]:
                continue
        if artist is None:
            logger.warning(
                "orphaned_identity_marked_for_review",
                identity_id=str(identity.id),
                missing_artist_id=str(identity.broadcast_artist_id),
            )
        # An orphan, a MusicBrainz deferral and an exhausted engine all come back as results
        # with no file, written through the guarded write below, which also deletes the
        # song's old suggestion (spec 2026-10-05 §4.2).
        result = resolve_one_line(identity, artist, engines)

        if not repos.track_identity_repo.update_match_status_if_pending(
            identity.id,
            result.status,
            result.tier,
            reason_code=result.reason_code,
            reason_detail=result.reason_detail,
            # Scored against this read's rejections: if the curator rejected another file
            # since, the result is stale and the job that re-queued the song redoes it.
            rejected_file_ids_read=identity.rejected_file_ids,
            # Scored with the artist as this run read it at stage start (Tier 1's gate): if
            # the curator linked or rejected the artist since, the result is stale too, and the
            # job the link enqueued redoes the song. An orphan has no artist to check.
            artist_status_read=None if artist is None else artist.match_status,
        ):
            # The user decided this song while the run was matching it (AUD-R018):
            # their decision wins, so no match row and no master recalculation.
            decided_meanwhile += 1
            continue

        # The new result replaces whatever the song showed before, "no file" included. A
        # re-check rewinds songs with their match rows kept, and matches has
        # UNIQUE(identity_id, library_file_id) with no ON CONFLICT (spec 2026-10-05 §4.2).
        # A suggestion worth showing (AUTO_MATCHED or NEEDS_REVIEW) is stored, so the
        # resolution-center UI's LEFT JOIN matches surfaces the real
        # confidence_score/triage_bucket. An AUTO_REJECTED result stores none (AUD-R022 D6):
        # a row would let _release_matches pull the song back into review when its file is
        # deleted, and would count as a suggestion for a missing file.
        shown = result.library_file_id is not None and result.status != MatchStatus.AUTO_REJECTED
        suggestion = (
            Match(
                id=uuid4(),
                identity_id=identity.id,
                library_file_id=result.library_file_id,
                confidence_score=result.confidence_score,
                match_tier=result.tier,
            )
            if shown
            else None
        )
        song_matches.record_result(identity.id, suggestion)
        # S3 (phase 4.3 PR 2b, D18 ask 7): an automatic match stores its credit's performance
        # at once, its preferred copy given first (3a S5), in the same transaction.
        if (
            suggestion is not None
            and result.performance_id is not None
            and result.status == MatchStatus.AUTO_MATCHED
            and repos.song_performances is not None
        ):
            give_preferred_copy(result.performance_id, repos.song_performances.performances)
            song_matches.store_performance(suggestion.id, result.performance_id)

        if result.status == MatchStatus.AUTO_MATCHED:
            auto_matched += 1
            if result.work_id:
                work_ids.append(result.work_id)
        elif result.status == MatchStatus.AUTO_REJECTED:
            auto_rejected += 1
        elif result is _MB_DEFERRAL:
            deferred += 1
        else:
            needs_review += 1

    logger.info(
        "identity_matching_complete",
        playlist_id=str(playlist_id),
        auto_matched=auto_matched,
        auto_rejected=auto_rejected,
        needs_review=needs_review,
        deferred=deferred,
        mb_cut_off=engines.recording_search.cut_off,
        decided_meanwhile=decided_meanwhile,
        work_ids_collected=len(work_ids),
    )
    return work_ids
