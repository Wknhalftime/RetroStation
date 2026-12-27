from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

import structlog

from backend.domain.broadcast import BroadcastArtist
from backend.domain.enums import MatchStatus, MatchTier, ReasonCode
from backend.domain.log_name_status import NameState
from backend.domain.matching import NAME_MATCHED_STATUSES
from backend.repositories.artist_catalog import ArtistCatalogRepository
from backend.repositories.broadcast_artists import BroadcastArtistRepository
from backend.repositories.log_name_links import LogNameLinkRepository
from backend.repositories.log_name_placeholders import LogNamePlaceholderRepository
from backend.repositories.song_link_rewind import SongLinkRewindRepository
from backend.services import link_gate
from backend.services.linker_service import LinkerInputs, plan_name, write_aliases
from backend.services.log_name_link_service import (
    NO_LINK_STORE,
    AnswerPlan,
    LinkTarget,
    LogNameLinkService,
    MatcherAnswer,
)
from backend.services.matching_progress import NO_PROGRESS, MatchingProgress, ticking
from backend.services.matching_reasons import format_listed_name
from backend.services.mb_types import MbArtistResult

logger = structlog.get_logger()


@dataclass(frozen=True)
class ArtistSuggestion:
    """An artist a result suggests: its target, its score and its MusicBrainz hit, if any."""

    target_id: str
    score: float
    mb_candidate: MbArtistResult | None = None


@dataclass(frozen=True)
class ArtistMatchResult:
    """A result the stage writes for a name the linker doesn't decide (a listed name)."""

    status: MatchStatus
    tier: MatchTier
    confidence_score: float
    target_id: str
    reason_code: ReasonCode | None = None
    reason_detail: str | None = None
    mb_candidate: MbArtistResult | None = None
    suggestions: tuple[ArtistSuggestion, ...] = ()


def listed_name_result() -> ArtistMatchResult:
    """The result for a log name on the not-an-artist list (C7, phase 1c S6, E3)."""
    return ArtistMatchResult(
        status=MatchStatus.NEEDS_REVIEW,
        tier=MatchTier.UNCLASSIFIED,
        confidence_score=0.0,
        target_id="",
        reason_code=ReasonCode.NO_CANDIDATES,
        reason_detail=format_listed_name(),
    )


def matcher_answer(result: ArtistMatchResult) -> MatcherAnswer:
    """What *result* writes, for the link service."""
    proposed = NameState(result.status, result.reason_code, result.reason_detail)
    if result.status == MatchStatus.AUTO_MATCHED:
        link = LinkTarget(
            result.target_id, result.tier, result.confidence_score, result.mb_candidate
        )
        return MatcherAnswer(proposed, link=link)
    return MatcherAnswer(
        proposed,
        suggestions=tuple(
            LinkTarget(s.target_id, result.tier, s.score, s.mb_candidate)
            for s in result.suggestions
        ),
    )


def _persist_artist_result(
    broadcast_artist: BroadcastArtist, plan: AnswerPlan, links: LogNameLinkService
) -> bool:
    written = links.write_plan(broadcast_artist.id, plan)
    if not written:
        logger.info("artist_decided_during_matching", broadcast_artist_id=str(broadcast_artist.id))
    return written


@dataclass(frozen=True)
class ArtistMatchingRepos:
    """The ports the artist stage writes through: the log names, the catalog, the linker's own
    (``LinkerInputs``), the link store, the not-an-artist list and the songs' link rewind. It
    holds no song store: from phase 4.3 the stage touches songs only through ``song_rewind``
    (S8; no cascade, D7; D13 from phase 4.3 PR 2a)."""

    broadcast_artist_repo: BroadcastArtistRepository
    artist_repo: ArtistCatalogRepository
    linker: LinkerInputs
    link_repo: LogNameLinkRepository | None = None
    placeholders: LogNamePlaceholderRepository | None = None
    # D13 (phase 4.3 PR 2a): a name the stage matches reopens its undecided songs, in every
    # playlist, on the stage's connection. None: nothing is rewound (only the artist task
    # passes it; the dry run's repos are read-only).
    song_rewind: SongLinkRewindRepository | None = None


def listed_names(
    names: Iterable[BroadcastArtist], placeholders: LogNamePlaceholderRepository | None
) -> set[str]:
    """The normalized names of *names* that are on the not-an-artist list."""
    if placeholders is None:
        return set()
    return placeholders.listed({name.normalized_name for name in names})


def match_artists_for_playlist(
    playlist_id: UUID,
    repos: ArtistMatchingRepos,
    progress: MatchingProgress = NO_PROGRESS,
) -> None:
    """The artist stage for one playlist: the linker decides each pending name (phase 4.3, D1).

    While the harness gate passes (``link_gate.harness_passed`` at the linker's thresholds), it
    records each decision and writes its links and the name's status; a listed name gets the
    list's answer; a name it matches reopens its undecided songs (D13, ``repos.song_rewind``).
    Otherwise it only records the decisions and writes nothing else, so the names stay pending
    for a later run. Each pending name ticks *progress* once."""
    pending = repos.broadcast_artist_repo.get_pending_for_playlist(playlist_id)
    if link_gate.harness_passed(repos.linker.thresholds):
        _run_linker(pending, repos, repos.linker, progress)
        return
    _record_decisions(pending, repos, repos.linker, progress)


def _record_decisions(
    pending: list[BroadcastArtist],
    repos: ArtistMatchingRepos,
    linker: LinkerInputs,
    progress: MatchingProgress,
) -> None:
    links = LogNameLinkService(repos.link_repo or NO_LINK_STORE, repos.artist_repo)
    listed = listed_names(pending, repos.placeholders)
    for name in ticking(pending, progress):
        if name.normalized_name not in listed:
            linker.decisions.record(plan_name(name, linker, links, repos.artist_repo).rows)


def _run_linker(
    pending: list[BroadcastArtist],
    repos: ArtistMatchingRepos,
    linker: LinkerInputs,
    progress: MatchingProgress,
) -> None:
    links = LogNameLinkService(
        repos.link_repo or NO_LINK_STORE, repos.artist_repo, repos.broadcast_artist_repo
    )
    listed = listed_names(pending, repos.placeholders)
    for name in ticking(pending, progress):
        if name.normalized_name in listed:
            plan = links.plan_answer(name.id, matcher_answer(listed_name_result()))
            _persist_artist_result(name, plan, links)
            continue
        planned = plan_name(name, linker, links, repos.artist_repo)
        linker.decisions.record(planned.rows)
        plan, made = planned.plan, planned.made
        if plan.writes and listed_names([name], repos.placeholders):
            plan, made = links.plan_answer(name.id, matcher_answer(listed_name_result())), ()
        if _persist_artist_result(name, plan, links):
            _reopen_songs(name, plan, repos.song_rewind)
            write_aliases(made, linker, repos.artist_repo)


def _reopen_songs(
    name: BroadcastArtist, plan: AnswerPlan, song_rewind: SongLinkRewindRepository | None
) -> None:
    """D13 (phase 4.3 PR 2a): a name whose written state is matched reopens its undecided songs
    in every playlist. Section (j)'s wider trigger (the coordinator, 2026-12-27): the written
    state decides, so a pending name made manual_matched by a manual link it already holds, with
    no link written, reopens them too. Called only after the name's guarded write succeeded."""
    if song_rewind is None or plan.state.status not in NAME_MATCHED_STATUSES:
        return
    song_rewind.rewind_on_link(name.id)
