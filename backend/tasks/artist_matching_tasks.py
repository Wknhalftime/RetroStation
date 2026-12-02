from __future__ import annotations

from uuid import UUID

import structlog

from backend.config import get_settings
from backend.db.repositories.artist_names import PgArtistNameRepository
from backend.db.repositories.artists import PgArtistRepository
from backend.db.repositories.broadcast_artists import PgBroadcastArtistRepository
from backend.db.repositories.broadcast_track_identities import PgBroadcastTrackIdentityRepository
from backend.db.repositories.link_evidence import PgLinkEvidenceRepository
from backend.db.repositories.linker_decisions import PgLinkerDecisionRepository
from backend.db.repositories.log_name_links import PgLogNameLinkRepository
from backend.db.repositories.log_name_placeholders import PgLogNamePlaceholderRepository
from backend.db.repositories.mapping_rules import PgMappingRuleRepository
from backend.db.repositories.matches import PgMatchRepository
from backend.db.repositories.musicbrainz_cache import PgMusicBrainzCacheRepository
from backend.db.repositories.system_logs import PgSystemLogRepository
from backend.db.repositories.user_settings import PgUserSettingRepository
from backend.db.sync_conn import connect_sync
from backend.domain.enums import LogCategory, MatchStatus, ReasonCode, TaskType
from backend.services.artist_matching_service import (
    ArtistMatchingRepos,
    ArtistMatchThresholds,
    listed_names,
    match_artists_for_playlist,
)
from backend.services.linker_service import LinkerInputs
from backend.services.mb_client import MusicBrainzApiClient
from backend.services.repository_factory import build_thresholds
from backend.tasks import _matching_run
from backend.tasks._enqueue_chain import enqueue_or_log
from backend.tasks._error_boundary import task_failure_telemetry
from backend.tasks.huey_app import huey

logger = structlog.get_logger()


@huey.task()  # type: ignore[untyped-decorator]
def artist_matching_task(playlist_id: str, run_id: str | None = None) -> None:
    """Run artist matching for all PENDING artists in this playlist.

    Before matching, reset any DEFERRED_RETRY artists (and their child
    identities) whose IDs appear in this playlist's batch back to PENDING —
    gives the local engine a second chance now that the catalog may have
    grown since the prior attempt.

    Wraps the pipeline stage in `task_failure_telemetry` so any exception
    (repo error, MB client failure, UUID parse error) is surfaced as a
    FAILED TaskProgress row + ERROR SystemLog before re-raising to Huey.

    ``run_id`` names the matching run this stage reports to (spec 2026-10-17); it is passed
    on to identity matching. A plain ``str``, None for an upload's matching (no run).
    """
    settings = get_settings()

    # The stage reports to its run: counted at the start, finished on the way out unless it
    # hands on to identity matching (spec 2026-10-17).
    with _matching_run.matching_stage(run_id, settings.database_url) as stage:
        pid = UUID(playlist_id)
        with task_failure_telemetry(TaskType.MATCHING, LogCategory.MATCHING) as task_id:
            with (
                connect_sync(settings.database_url) as conn,
                MusicBrainzApiClient(
                    PgMusicBrainzCacheRepository(conn),
                    ttl_days=settings.mb_cache_ttl_days,
                ) as mb_client,
            ):
                # `with MusicBrainzApiClient(...)` is required — the client owns an
                # httpx.Client that only closes in __exit__. Without the context
                # manager a long-lived Huey worker leaks HTTP connections across
                # task runs.
                broadcast_artist_repo = PgBroadcastArtistRepository(conn)
                track_identity_repo = PgBroadcastTrackIdentityRepository(conn)
                placeholders = PgLogNamePlaceholderRepository(conn)

                # Reset scope is intentionally per-playlist: derived from
                # get_all_for_playlist(pid). See plan §"Reset scope rationale". A name on the
                # not-an-artist list is never reset, so it and its deferred lines stay
                # deferred (phase 1c, C7; Lance, 2026-11-03).
                playlist_artists = broadcast_artist_repo.get_all_for_playlist(pid)
                listed = listed_names(playlist_artists, placeholders)
                deferred_artist_ids = [
                    a.id
                    for a in playlist_artists
                    if a.match_status == MatchStatus.NEEDS_REVIEW
                    and a.reason_code == ReasonCode.DEFERRED_RETRY
                    and a.normalized_name not in listed
                ]
                artists_reset = broadcast_artist_repo.reset_deferred_by_ids(deferred_artist_ids)
                identities_reset = track_identity_repo.reset_deferred_by_artist_ids(
                    deferred_artist_ids
                )
                logger.info(
                    "deferred_reset_summary",
                    playlist_id=playlist_id,
                    artists_reset=artists_reset,
                    identities_reset=identities_reset,
                )

                # Evidence linking (phase 4.2 S4, S5): its ports read inside the stage, so the
                # task itself reads nothing new on this connection (R-a).
                linker = LinkerInputs(
                    evidence=PgLinkEvidenceRepository(conn),
                    cache=PgMusicBrainzCacheRepository(conn),
                    decisions=PgLinkerDecisionRepository(conn),
                    settings=PgUserSettingRepository(conn),
                    aliases=PgArtistNameRepository(conn),
                    thresholds=build_thresholds(settings).linking,
                    run_id=run_id,
                )
                repos = ArtistMatchingRepos(
                    broadcast_artist_repo=broadcast_artist_repo,
                    track_identity_repo=track_identity_repo,
                    artist_repo=PgArtistRepository(conn),
                    match_repo=PgMatchRepository(conn),
                    rules_repo=PgMappingRuleRepository(conn),
                    link_repo=PgLogNameLinkRepository(conn),
                    placeholders=placeholders,
                    linker=linker,
                )
                thresholds = ArtistMatchThresholds(
                    strong_match_threshold=settings.strong_match_threshold,
                    mb_score_gap=settings.mb_score_gap,
                    mb_auto_link_score=settings.mb_auto_link_score,
                    min_presentation_score=settings.min_presentation_score,
                    broadcast_name_max_len=settings.broadcast_name_max_len,
                )
                match_artists_for_playlist(
                    playlist_id=pid,
                    repos=repos,
                    mb_client=mb_client,
                    thresholds=thresholds,
                    progress=stage.progress,
                )
                conn.commit()

            logger.info(
                "artist_matching_task_complete",
                playlist_id=playlist_id,
                task_id=task_id,
            )

        # Hand off to identity matching, which needs this run's committed artist
        # results. Outside the telemetry boundary and guarded (AUD-R012 (1),
        # AUD-R014): an enqueue failure is logged on this run's own task_id and is
        # not an artist-matching failure. A run's stage passes on to the identity stage; a
        # refused hand-off ends it, failed.
        from backend.tasks.identity_matching_tasks import identity_matching_task

        # No run id (an upload's matching): the hand-off is exactly as it was before runs.
        identity_args = (playlist_id,) if run_id is None else (playlist_id, run_id)

        with connect_sync(settings.database_url, autocommit=True) as log_conn:
            enqueue_or_log(
                lambda: identity_matching_task(*identity_args),
                task_name="identity_matching_task",
                caller_task_id=task_id,
                log_category=LogCategory.MATCHING,
                sys_log_repo=PgSystemLogRepository(log_conn),
                on_failure=stage.refuse,
            )
            # At once, inside the block: an error closing the log connection must not end
            # a stage whose identity stage is already queued.
            if not stage.refused:
                stage.hand_on()
