from __future__ import annotations

from uuid import UUID

import structlog

from backend.config import get_settings
from backend.db.repositories.artists import PgArtistRepository
from backend.db.repositories.broadcast_artists import PgBroadcastArtistRepository
from backend.db.repositories.broadcast_track_identities import (
    PgBroadcastTrackIdentityRepository,
)
from backend.db.repositories.library_files import PgLibraryFileRepository
from backend.db.repositories.log_name_links import PgLogNameLinkRepository
from backend.db.repositories.log_name_placeholders import PgLogNamePlaceholderRepository
from backend.db.repositories.matches import PgMatchRepository
from backend.db.repositories.musicbrainz_cache import PgMusicBrainzCacheRepository
from backend.db.repositories.performances import PgPerformanceRepository
from backend.db.repositories.recordings import PgRecordingRepository
from backend.db.repositories.song_candidates import PgSongCandidateRepository
from backend.db.repositories.song_masters import PgSongMasterRepository
from backend.db.repositories.song_performances import PgSongPerformanceRepository
from backend.db.sync_conn import connect_sync
from backend.domain.enums import LogCategory, TaskType
from backend.services import master_selection_service
from backend.services.identity_matching_service import (
    IdentityMatchingRepos,
    SongPerformances,
    match_identities_for_playlist,
)
from backend.services.mb_client import MusicBrainzApiClient
from backend.services.title_scoring import v11_title_score
from backend.tasks import _matching_run
from backend.tasks._error_boundary import task_failure_telemetry
from backend.tasks.huey_app import huey

logger = structlog.get_logger()


@huey.task()  # type: ignore[untyped-decorator]
def identity_matching_task(playlist_id: str, run_id: str | None = None) -> None:
    """Run identity matching — terminal task in the pipeline chain.

    Wraps the pipeline stage in `task_failure_telemetry` so any exception
    surfaces as a FAILED TaskProgress row + ERROR SystemLog before
    re-raising to Huey.

    ``run_id`` names the matching run this stage reports to (spec 2026-10-17): the stage
    finishes there once its song masters are recalculated. None for an upload's matching.

    Every run is in title-scoring trial mode (AUD-R100): V11.1 scores beside today's scorer.
    V11.1 alone decides what is hidden, and a song auto-matches only when both auto-match the
    same file (AUD-R101). Ending the trial is Lance's decision.
    """
    settings = get_settings()

    # The stage reports to its run: counted at the start, finished on the way out, after the
    # song masters are recalculated (spec 2026-10-17).
    with (
        _matching_run.matching_stage(run_id, settings.database_url) as stage,
        task_failure_telemetry(TaskType.MATCHING, LogCategory.MATCHING) as task_id,
    ):
        with connect_sync(settings.database_url) as conn:
            with MusicBrainzApiClient(
                PgMusicBrainzCacheRepository(conn),
                ttl_days=settings.mb_cache_ttl_days,
            ) as mb_client:
                library_files = PgLibraryFileRepository(conn)
                repos = IdentityMatchingRepos(
                    track_identity_repo=PgBroadcastTrackIdentityRepository(conn),
                    broadcast_artist_repo=PgBroadcastArtistRepository(conn),
                    match_repo=PgMatchRepository(conn),
                    library_file_repo=library_files,
                    catalog_repo=PgArtistRepository(conn),
                    recording_search_reach=library_files,
                    link_repo=PgLogNameLinkRepository(conn),
                    placeholders=PgLogNamePlaceholderRepository(conn),
                    # The one song-candidate rule (phase 4.3 PR 2a, SPEC S1).
                    song_candidates=PgSongCandidateRepository(conn),
                    # A new automatic match's performance (phase 4.3 PR 2b, SPEC S3).
                    song_performances=SongPerformances(
                        PgSongPerformanceRepository(conn), PgPerformanceRepository(conn)
                    ),
                )
                work_ids = match_identities_for_playlist(
                    playlist_id=UUID(playlist_id),
                    repos=repos,
                    mb_client=mb_client,
                    strong_match_threshold=settings.strong_match_threshold,
                    progress=stage.progress,
                    trial_title_score=v11_title_score,
                )
            conn.commit()

            # Store matching's main-copy pick for the newly matched works, by the rule S3 reads
            # when it is asked; a present master of the work is kept (SPEC D19).
            if work_ids:
                master_selection_service.recalculate_song_masters(
                    work_ids=work_ids,
                    song_master_repo=PgSongMasterRepository(conn),
                    recording_repo=PgRecordingRepository(conn),
                    library_file_repo=PgLibraryFileRepository(conn),
                )
                conn.commit()

        logger.info(
            "identity_matching_task_complete",
            playlist_id=playlist_id,
            task_id=task_id,
        )
