"""Targeted re-check of undecided matching (AUD-R022 D1; spec 2026-10-05 §4.2), and the re-check
of a few names' songs after a click (``recheck_linked_songs_task``, AUD-R123).

The two producers of ``rematch_undecided_task``:
- ``mb_enrichment_task`` hands off ``rematch_undecided_task("changed")``;
- the Re-run Matching button queues ``"all"`` through ``queue_recheck_all``.

One run:
- reads the watermark;
- rewinds the wave's undecided artists and songs to pending, and commits;
- opens the matching run's progress row (spec 2026-10-17) and hands every playlist with
  pending work to ``artist_matching_task(playlist_id, run_id)``, which hands on to identity
  matching. The row stays RUNNING until the run's last stage ends.
"""

from __future__ import annotations

import sqlite3
from uuid import UUID

import structlog

from backend.config import get_settings
from backend.db.repositories.artist_wave import PgArtistWaveRepository
from backend.db.repositories.system_logs import PgSystemLogRepository
from backend.db.sync_conn import connect_sync
from backend.domain.enums import LogCategory, RecheckScope, TaskType
from backend.domain.matching import NAME_MATCHED_STATUSES, RecheckNotQueuedError
from backend.services.matching_recheck_service import (
    playlists_with_pending_work,
    recheck_names,
    rewind_wave,
)
from backend.services.repository_factory import RepositoryFactory
from backend.tasks import _matching_run
from backend.tasks._enqueue_chain import enqueue_or_log
from backend.tasks._error_boundary import task_failure_telemetry
from backend.tasks._task_run import TaskLifecycleMessages, TaskRunConfig, task_run
from backend.tasks.huey_app import huey

logger = structlog.get_logger()


@huey.task()  # type: ignore[untyped-decorator]
def rematch_undecided_task(scope: str) -> dict[str, int]:
    """Re-check undecided matching for one wave, then fan out to artist matching.

    ``scope`` is ``"changed"``: the artists of files indexed or gone missing since the newest
    COMPLETED re-check, and the names those files reach through artists (AUD-R123). Or it is
    ``"all"``. It is a plain ``str``, because a StrEnum task
    parameter is an EV07 hit. The run sits inside ``task_run``, so its COMPLETED row is the next
    run's watermark.
    """
    settings = get_settings()
    # Whatever way this ends, a stage of the run it opened but never queued is finished
    # as failed, so the run's row closes.
    with _matching_run.run_fan_out(settings.database_url) as run:
        task_id = ""
        playlist_ids: list[UUID] = []
        summary: dict[str, int] = {}

        config = TaskRunConfig(
            task_type=TaskType.MATCHING_RECHECK,
            log_category=LogCategory.MATCHING,
            messages=TaskLifecycleMessages(
                started="matching_recheck_started",
                completed="matching_recheck_completed",
                failed="matching_recheck_failed",
            ),
            read_progress=lambda: (0, 0),
        )

        with task_run(settings.database_url, config) as handle:
            task_id = handle.task_id
            recheck_scope = RecheckScope(scope)
            handle.report_running(
                progress_data={"processed": 0, "total": 0, "scope": recheck_scope.value}
            )
            # handle.started_at was taken before any query. Once this run's COMPLETED row is
            # written, it is the next run's watermark. FAILED and RUNNING rows never count.
            watermark = handle.progress_repo.last_completed_started_at(TaskType.MATCHING_RECHECK)
            handle.log_started(
                details={
                    "scope": recheck_scope.value,
                    "watermark": watermark.isoformat() if watermark is not None else None,
                }
            )
            with connect_sync(settings.database_url) as conn:
                repos = RepositoryFactory(conn)
                names = recheck_names(
                    recheck_scope,
                    watermark,
                    repos.library_files,
                    repos.artist_linking,
                    wave=PgArtistWaveRepository(conn),
                )
                counts = rewind_wave(names, repos.broadcast_artists, repos.broadcast_identities)
                # Committed before the fan-out: the matching worker reads the rewound statuses.
                conn.commit()
                playlist_ids = sorted(
                    playlists_with_pending_work(
                        repos.broadcast_artists, repos.broadcast_identities
                    ),
                    key=str,
                )
            # The run's row opens now, counted after the rewind's commit, while this re-check's
            # own row is still RUNNING: the bottom bar never shows a gap (spec 2026-10-17).
            run.open(len(playlist_ids))
            summary = {
                "artists_rewound": counts.artists,
                "songs_rewound": counts.songs,
                "playlists": len(playlist_ids),
            }
            details: dict[str, object] = {
                "scope": recheck_scope.value,
                "wave_names": None if names is None else len(names),
                **summary,
            }
            handle.set_completed(
                progress_data={"processed": 1, "total": 1, **details},
                details=details,
            )

        logger.info("matching_recheck_task_complete", task_id=task_id, scope=scope, **summary)

        # Hand each playlist with pending work to artist matching, even when the wave was empty:
        # items left pending by a failed downstream run are retried this way. Guarded per
        # playlist (AUD-R012 (1), AUD-R014) on a fresh autocommit connection, after the envelope,
        # as library_enrichment_task does. The run is already COMPLETED; a refused enqueue is
        # logged on its task_id, and ends its stage of the matching run, failed.
        from backend.tasks.artist_matching_tasks import artist_matching_task

        with connect_sync(settings.database_url, autocommit=True) as log_conn:
            sys_log_repo = PgSystemLogRepository(log_conn)
            for playlist_id in playlist_ids:
                pid = str(playlist_id)
                enqueue_or_log(
                    lambda: artist_matching_task(pid, run.run_id),  # noqa: B023 - called at once
                    task_name="artist_matching_task",
                    caller_task_id=task_id,
                    log_category=LogCategory.MATCHING,
                    sys_log_repo=sys_log_repo,
                    on_failure=run.refused,
                )
                run.accounted()

        return summary


@huey.task()  # type: ignore[untyped-decorator]
def rematch_names_task(names: list[str]) -> dict[str, int]:
    """Re-check the log names given (normalized names), then fan out to artist matching.

    The cache fill hands it off per tier, for the names that tier filled (phase 4.1 S7, M4). It
    rewinds as ``rematch_undecided_task`` does, through ``rewind_wave``, and opens the same
    matching run; but it runs on its own task type (``names_recheck``), so its COMPLETED row is
    never the "changed" re-check's watermark (R6).
    """
    settings = get_settings()
    with _matching_run.run_fan_out(settings.database_url) as run:
        task_id = ""
        playlist_ids: list[UUID] = []
        summary: dict[str, int] = {}
        config = TaskRunConfig(
            task_type=TaskType.NAMES_RECHECK,
            log_category=LogCategory.MATCHING,
            messages=TaskLifecycleMessages(
                started="names_recheck_started",
                completed="names_recheck_completed",
                failed="names_recheck_failed",
            ),
            read_progress=lambda: (0, 0),
        )
        with task_run(settings.database_url, config) as handle:
            task_id = handle.task_id
            handle.report_running(progress_data={"processed": 0, "total": 0, "names": len(names)})
            handle.log_started(details={"names": len(names)})
            with connect_sync(settings.database_url) as conn:
                repos = RepositoryFactory(conn)
                counts = rewind_wave(
                    set(names), repos.broadcast_artists, repos.broadcast_identities
                )
                # Committed before the fan-out: the matching worker reads the rewound statuses.
                conn.commit()
                playlist_ids = sorted(
                    playlists_with_pending_work(
                        repos.broadcast_artists, repos.broadcast_identities
                    ),
                    key=str,
                )
            run.open(len(playlist_ids))
            summary = {
                "artists_rewound": counts.artists,
                "songs_rewound": counts.songs,
                "playlists": len(playlist_ids),
            }
            details: dict[str, object] = {"names": len(names), **summary}
            handle.set_completed(
                progress_data={"processed": 1, "total": 1, **details}, details=details
            )

        logger.info("names_recheck_task_complete", task_id=task_id, **summary)

        # The fan-out as rematch_undecided_task's, made here in the task's own body: the event
        # graph (AUD-R019) reads a hand-off where its task makes it, not in a shared helper.
        from backend.tasks.artist_matching_tasks import artist_matching_task

        with connect_sync(settings.database_url, autocommit=True) as log_conn:
            sys_log_repo = PgSystemLogRepository(log_conn)
            for playlist_id in playlist_ids:
                pid = str(playlist_id)
                enqueue_or_log(
                    lambda: artist_matching_task(pid, run.run_id),  # noqa: B023 - called at once
                    task_name="artist_matching_task",
                    caller_task_id=task_id,
                    log_category=LogCategory.MATCHING,
                    sys_log_repo=sys_log_repo,
                    on_failure=run.refused,
                )
                run.accounted()

        return summary


@huey.task()  # type: ignore[untyped-decorator]
def recheck_linked_songs_task(name_ids: list[str]) -> None:
    """Match the undecided songs of these log names again, after a hand link, a Merge or an
    Unmerge changed the files they can reach (phase 4.4 PR 1, SPEC S0, E5; AUD-R123).

    A matching run reads a name's links and merge groups once and commits at the end. Its
    guarded write sees only a change of the name's status, so it can store results scored on the
    old links after the click has committed. The click queues this job after that commit, and
    the job puts such songs back to pending for a run that reads the new links.

    That rests on at most one task running at a time against the database (AUD-R017), not on the
    queue's order: a run that read the old links has ended before this job starts. Nothing
    enforces it across two stacks on one database. A job that is killed, or that the queue
    refuses, leaves its songs as they are until Re-run Matching (accepted, E5).

    Only names still auto_matched or manual_matched are rewound, read again here, so a Reject or
    Unmatch committed before that read stands. One that lands between the read and the rewind has
    its undecided songs matched again, as Re-run Matching would do (accepted). Matched and
    hand-rejected songs are never touched (``rewind_on_link``), nor is a listed name's song.
    ``rematch_names_task`` won't do: it rewinds hand-rejected songs and undecided names too.
    """
    settings = get_settings()
    with (
        task_failure_telemetry(TaskType.MATCHING, LogCategory.MATCHING) as task_id,
        connect_sync(settings.database_url) as conn,
    ):
        repos = RepositoryFactory(conn)
        asked = [UUID(name_id) for name_id in name_ids]
        matched = [
            name.id
            for name in repos.broadcast_artists.get_by_ids(asked)
            if name.match_status in NAME_MATCHED_STATUSES
        ]
        for name_id in matched:
            repos.broadcast_identities.rewind_on_link(name_id)
        # Committed before the fan-out: the matching worker reads the rewound statuses.
        conn.commit()
        # By "has a pending song", not by songs rewound: one the click's own rewind left
        # pending needs its matching too.
        playlist_ids = sorted(
            repos.broadcast_identities.playlists_with_pending_songs(matched), key=str
        )

    logger.info(
        "linked_songs_recheck_task_complete",
        task_id=task_id,
        names=len(name_ids),
        matched_names=len(matched),
        playlists=len(playlist_ids),
    )

    # Outside the telemetry and guarded per playlist (AUD-R012 (1), AUD-R014), with no run id:
    # as artist_matching_task queues the other playlists a link reopens (D13).
    from backend.tasks.identity_matching_tasks import identity_matching_task

    with connect_sync(settings.database_url, autocommit=True) as log_conn:
        sys_log_repo = PgSystemLogRepository(log_conn)
        for playlist_id in playlist_ids:
            enqueue_or_log(
                lambda: identity_matching_task(str(playlist_id)),  # noqa: B023 - called at once
                task_name="identity_matching_task",
                caller_task_id=task_id,
                log_category=LogCategory.MATCHING,
                sys_log_repo=sys_log_repo,
            )


def queue_recheck_all() -> None:
    """Queue a re-check of everything undecided (the Re-run Matching button).

    Raises:
        RecheckNotQueuedError: the Huey store refused the enqueue. The ``sqlite3`` error is
            translated here, at the adapter layer, so the router maps a domain error only.
    """
    try:
        rematch_undecided_task(RecheckScope.ALL.value)
    except sqlite3.Error as exc:
        raise RecheckNotQueuedError(f"the re-check could not be queued: {exc}") from exc
