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
from backend.db.repositories.musicbrainz_cache import PgMusicBrainzCacheRepository
from backend.db.repositories.system_logs import PgSystemLogRepository
from backend.db.sync_conn import connect_sync
from backend.domain.broadcast import BroadcastArtist
from backend.domain.enums import LogCategory, MatchStatus, ReasonCode, TaskType
from backend.domain.matching import NAME_MATCHED_STATUSES
from backend.repositories.broadcast_artists import BroadcastArtistRepository
from backend.repositories.song_link_rewind import SongLinkRewindRepository
from backend.services.artist_matching_service import (
    ArtistMatchingRepos,
    listed_names,
    match_artists_for_playlist,
)
from backend.services.linker_service import LinkerInputs
from backend.services.repository_factory import build_thresholds
from backend.tasks import _matching_run
from backend.tasks._enqueue_chain import enqueue_or_log
from backend.tasks._error_boundary import task_failure_telemetry
from backend.tasks.huey_app import huey

logger = structlog.get_logger()


def _start_set(
    playlist_artists: list[BroadcastArtist],
    listed: set[str],
    deferred_artist_ids: list[UUID],
    run_id: str | None,
) -> set[UUID]:
    """The names whose link may queue song matching for other playlists (D13; the
    coordinator's ruling on ask 5). On an upload: every name of this playlist pending when the
    stage begins (after the D8 reset), a listed name excepted. In a run: only the names this
    stage's own D8 reset made pending; any other pending name was pending when the run fanned
    out, so every playlist playing it is in the run already."""
    if run_id is not None:
        return set(deferred_artist_ids)
    pending = {
        name.id
        for name in playlist_artists
        if name.match_status == MatchStatus.PENDING and name.normalized_name not in listed
    }
    return pending | set(deferred_artist_ids)


def _other_playlists(
    names: BroadcastArtistRepository,
    songs: SongLinkRewindRepository,
    start_set: set[UUID],
    playlist_id: UUID,
) -> set[UUID]:
    """The playlists other than *playlist_id* that play a pending song of a name of
    *start_set* the stage matched (D13). Reads only: no read at all for an empty start set, and
    no playlist read (playlists_with_pending_songs) when no name of it is matched."""
    if not start_set:
        return set()
    matched = [
        name.id
        for name in names.get_by_ids(sorted(start_set))
        if name.match_status in NAME_MATCHED_STATUSES
    ]
    if not matched:
        return set()
    return songs.playlists_with_pending_songs(matched) - {playlist_id}


@huey.task()  # type: ignore[untyped-decorator]
def artist_matching_task(playlist_id: str, run_id: str | None = None) -> None:
    """Run artist matching for all PENDING artists in this playlist.

    Before matching, reset any DEFERRED_RETRY artists (and their child
    identities) whose IDs appear in this playlist's batch back to PENDING, a
    listed name excepted. Nothing defers a name any more (phase 4.3, D8); this
    clears what an older run left. The stage is the linker, always: it writes only
    while the harness gate holds, and otherwise records its decisions (D1).

    Wraps the pipeline stage in `task_failure_telemetry` so any exception
    (repo error, UUID parse error) is surfaced as a
    FAILED TaskProgress row + ERROR SystemLog before re-raising to Huey.

    ``run_id`` names the matching run this stage reports to (spec 2026-10-17); it is passed
    on to identity matching. A plain ``str``, None for an upload's matching (no run).

    A name the stage matches reopens its undecided songs in every playlist (phase 4.3 PR 2a,
    D13, through ``song_rewind``). So after the commit, and before its own hand-off, the task
    queues identity matching, with no run id, once for each other playlist that plays a pending
    song of a matched name of its start set (``_start_set``).
    """
    settings = get_settings()

    # The stage reports to its run: counted at the start, finished on the way out unless it
    # hands on to identity matching (spec 2026-10-17).
    with _matching_run.matching_stage(run_id, settings.database_url) as stage:
        pid = UUID(playlist_id)
        with task_failure_telemetry(TaskType.MATCHING, LogCategory.MATCHING) as task_id:
            # The linker reads MusicBrainz only through the cache (phase 4.2 S4), so the stage
            # opens no MusicBrainz client (phase 4.3 S8).
            with connect_sync(settings.database_url) as conn:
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
                    aliases=PgArtistNameRepository(conn),
                    thresholds=build_thresholds(settings).linking,
                    run_id=run_id,
                )
                repos = ArtistMatchingRepos(
                    broadcast_artist_repo=broadcast_artist_repo,
                    artist_repo=PgArtistRepository(conn),
                    link_repo=PgLogNameLinkRepository(conn),
                    placeholders=placeholders,
                    linker=linker,
                    song_rewind=track_identity_repo,
                )
                match_artists_for_playlist(
                    playlist_id=pid,
                    repos=repos,
                    progress=stage.progress,
                )
                # D13: read on the stage's connection before its commit, so a failing read
                # fails the stage like any stage error.
                others = _other_playlists(
                    broadcast_artist_repo,
                    track_identity_repo,
                    _start_set(playlist_artists, listed, deferred_artist_ids, run_id),
                    pid,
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
            sys_log_repo = PgSystemLogRepository(log_conn)
            # D13 (the coordinator's ruling on ask 5): song matching for each other playlist
            # that plays a song the stage's links reopened, once each, after the commit and
            # ahead of the stage's own hand-off. No run id, so it reports to no run; a refused
            # one is logged and refuses nothing (the next re-check finds the pending songs).
            # The lambdas are passed straight to enqueue_or_log (the event graph reads the
            # guarded enqueue there), which calls them before the loop moves on, so they see
            # this `other`. A refused one also says which playlist waits (its SystemLog is the
            # same as the stage's own hand-off's).
            if others:
                logger.info(
                    "link_reopened_playlists_queued",
                    playlist_id=playlist_id,
                    task_id=task_id,
                    others=[str(other) for other in sorted(others, key=str)],
                )
            for other in sorted(others, key=str):
                enqueue_or_log(
                    lambda: identity_matching_task(str(other)),  # noqa: B023
                    task_name="identity_matching_task",
                    caller_task_id=task_id,
                    log_category=LogCategory.MATCHING,
                    sys_log_repo=sys_log_repo,
                    on_failure=lambda: logger.warning(
                        "link_reopened_playlist_not_queued",
                        playlist_id=str(other),  # noqa: B023
                        task_id=task_id,
                    ),
                )
            enqueue_or_log(
                lambda: identity_matching_task(*identity_args),
                task_name="identity_matching_task",
                caller_task_id=task_id,
                log_category=LogCategory.MATCHING,
                sys_log_repo=sys_log_repo,
                on_failure=stage.refuse,
            )
            # At once, inside the block: an error closing the log connection must not end
            # a stage whose identity stage is already queued.
            if not stage.refused:
                stage.hand_on()
