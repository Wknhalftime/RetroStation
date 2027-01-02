from collections.abc import AsyncGenerator, Callable, Generator
from datetime import UTC, datetime
from functools import partial
from ipaddress import IPv4Address
from pathlib import Path
from typing import Annotated, Any

import psycopg
import structlog
from fastapi import Depends, Header, HTTPException, Request, status
from psycopg import AsyncConnection

from backend.config import BindHost, get_settings, is_internal_client
from backend.db.pool import get_pool
from backend.db.repositories.artist_works import AsyncArtistWorksReader
from backend.db.repositories.names_by_artist import AsyncNamesByArtistReader
from backend.db.repositories.stream_cue_coverage import (
    COVERAGE_READ_BOUNDS,
    BoundedCueCoverageRepository,
)
from backend.db.repositories.version_entries import AsyncVersionEntryReader
from backend.db.repositories.work_page import AsyncWorkPageReader
from backend.db.sync_conn import commit_or_unavailable
from backend.domain.liners import LinerStorageError
from backend.domain.streaming import ClipStorageError, StreamTiming
from backend.domain.system import StorageUnavailableError
from backend.playout.peaks import PeakSettings, read_peaks
from backend.repositories.artist_decisions import ArtistDecisionRepository
from backend.repositories.artist_works import ArtistWorksReader
from backend.repositories.names_by_artist import NamesByArtistReader
from backend.repositories.stream_cue_coverage import CueCoverageRepository
from backend.repositories.user_settings import UserSettingRepository
from backend.services.artist_resolution_service import ArtistResolutionRepos
from backend.services.audio_tags import probe_clip
from backend.services.credit_pick_service import CreditPickRepos
from backend.services.identity_resolution_service import SongDecisionRepos
from backend.services.master_choice_service import MasterChoiceRepos
from backend.services.mb_client import MusicBrainzApiClient, MusicBrainzClientProtocol
from backend.services.mb_mirror import PgMirrorReader, mirror_config
from backend.services.mb_source import SourceStatus, source_status
from backend.services.merge_list_service import MergeListRepos
from backend.services.missing_file_reconciliation_service import ReconciliationRepos
from backend.services.repository_factory import (
    RepositoryFactory,
    artist_resolution_repos,
    credit_pick_repos,
    merge_list_repos,
    reconciliation_repos,
    song_decision_repos,
    work_curation_repos,
    work_merge_repos,
)
from backend.services.streaming.cue_editor import CueEditorPorts, ReadPeaks
from backend.services.streaming.liner_cues import LinerCuePorts
from backend.services.streaming.liners import LinerPorts, liner_folder
from backend.services.streaming.service import StreamService
from backend.services.streaming.sign_off import SignOffPorts, sign_off_folder
from backend.services.streaming.station_years import StationYearRepos
from backend.services.streaming.stream_settings import StreamingState, streaming_state
from backend.services.version_entry_service import VersionEntryRepos
from backend.services.work_curation_service import WorkCurationRepos
from backend.services.work_merge_service import WorkMergeRepos
from backend.services.work_move_service import WorkMoveRepos
from backend.services.work_page_service import WorkPageRepos

logger = structlog.get_logger()

_LOOPBACK_BIND: BindHost = IPv4Address("127.0.0.1")


def require_internal_client(request: Request) -> None:
    """403 unless the request comes from this machine, as the API is bound (D24, D45)."""
    client = "" if request.client is None else request.client.host
    bind: BindHost = getattr(request.app.state, "server_host", _LOOPBACK_BIND)
    if not is_internal_client(client, bind):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="internal clients only")


def get_stream_service(request: Request) -> StreamService:
    """The app's stream service; 503 ``unavailable`` while streaming is off (D34)."""
    service: StreamService | None = getattr(request.app.state, "stream_service", None)
    if service is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="unavailable")
    return service


async def get_current_token(
    x_airwave_token: Annotated[str | None, Header()] = None,
) -> str:
    settings = get_settings()
    if x_airwave_token != settings.airwave_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Airwave-Token header",
        )
    return x_airwave_token


async def get_db_connection() -> AsyncGenerator[AsyncConnection[Any]]:
    pool = get_pool()
    async with pool.connection() as conn:
        yield conn
        await conn.commit()


def get_mb_client() -> Generator[MusicBrainzClientProtocol]:
    """Yield a MusicBrainzApiClient backed by a fresh sync connection.

    Opens a dedicated sync psycopg connection (same pattern as Huey tasks)
    so the sync MB client and sync cache repository can share it.  On
    successful request handling the connection is committed; on exception
    the connection is rolled back so partial cache writes from a failed
    `/mb-artists` request never persist.

    A connection already lost is not rolled back, as in ``get_sync_repos``: the rollback
    would raise and replace the route's own answer (a 503 for ``StorageUnavailableError``)
    with a 500, and a dead connection has nothing left to roll back.
    """
    from backend.db.repositories.musicbrainz_cache import PgMusicBrainzCacheRepository
    from backend.db.sync_conn import connect_sync

    settings = get_settings()
    with (
        connect_sync(settings.database_url) as conn,
        MusicBrainzApiClient(
            PgMusicBrainzCacheRepository(conn),
            ttl_days=settings.mb_cache_ttl_days,
        ) as client,
    ):
        try:
            yield client
        except BaseException:
            if not conn.closed:
                conn.rollback()
            raise
        else:
            _commit_mb_cache(conn)


def _commit_mb_cache(conn: psycopg.Connection[Any]) -> None:
    """Keep the search's cache rows. A connection lost by now loses only those rows: the
    search's answer is already right, so it is logged and the answer stands."""
    try:
        commit_or_unavailable(conn)
    except StorageUnavailableError as lost:
        logger.warning("mb_cache_commit_lost", error=str(lost))


def get_sync_repos() -> Generator[RepositoryFactory]:
    """Pg repositories on a fresh sync connection, for sync endpoints calling sync services.

    Committed when the request succeeds, rolled back when it raises (an
    HTTPException mapped from a domain error included). Depend on it through
    ``SyncRepos``: its "function" scope ends the transaction before the response
    is sent, and one shared scope keeps it to one connection per request.

    A connection already lost (e.g. its commit failed because the server went away) is not
    rolled back (I1): that rollback would raise and replace the route's own answer, such as
    a 503 for the failed commit, with a 500. psycopg's ``__exit__`` then skips it too.

    A commit that meets a lost connection stored nothing, so it answers ``503 unavailable``
    rather than the route's success or a 500 (the "function" scope runs it before the
    response is sent).
    """
    from backend.db.sync_conn import connect_sync

    with connect_sync(get_settings().database_url) as conn:
        try:
            yield RepositoryFactory(conn)
        except BaseException:
            if not conn.closed:
                conn.rollback()
            raise
        else:
            try:
                commit_or_unavailable(conn)
            except StorageUnavailableError as lost:
                raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "unavailable") from lost


# "function": commit before the response goes out, so a client never sees a success
# whose commit then fails, nor refetches ahead of it. FastAPI caches a dependency per
# (function, scope), so every user must share this one alias to share the connection.
SyncRepos = Annotated[RepositoryFactory, Depends(get_sync_repos, scope="function")]


def get_reconciliation_repos(repos: SyncRepos) -> ReconciliationRepos:
    """The fold repositories for one request, on the request's connection."""
    return reconciliation_repos(repos)


def get_artist_resolution_repos(repos: SyncRepos) -> ArtistResolutionRepos:
    """The artist Resolve and Unmatch repositories, on the request's connection (phase 1a,
    C75)."""
    return artist_resolution_repos(repos)


def get_version_entry_repos(repos: SyncRepos) -> VersionEntryRepos:
    """The version pages' writes' repositories, on the request's connection (phase 2b S5)."""
    return VersionEntryRepos(
        works=repos.works, files=repos.library_files, versions=repos.version_entries
    )


def get_credit_pick_repos(repos: SyncRepos) -> CreditPickRepos:
    """Credit picks' repositories, on the request's connection (phase 3a PR 3, S9)."""
    return credit_pick_repos(repos)


def get_song_decision_repos(repos: SyncRepos) -> SongDecisionRepos:
    """A song's Resolve, Reject and Unmatch repositories, on the request's connection (phase
    3a PR 1, C75)."""
    return song_decision_repos(repos)


def get_work_curation_repos(repos: SyncRepos) -> WorkCurationRepos:
    """The works writes' repositories, on the request's connection (phase 0c, C75)."""
    return work_curation_repos(repos)


def get_work_merge_repos(repos: SyncRepos) -> WorkMergeRepos:
    """The guarded merge's repositories, on the request's connection (phase 3b PR 3)."""
    return work_merge_repos(repos)


def get_merge_list_repos(repos: SyncRepos) -> MergeListRepos:
    """The merge list's repositories, on the request's connection (phase 3b PR 4)."""
    return merge_list_repos(repos)


def get_merge_list_commit(repos: SyncRepos) -> Callable[[], None]:
    """The request's commit, which Apply runs after each group (3b D26); a lost connection is
    ``StorageUnavailableError`` (503 at the route)."""
    return repos.commit_or_unavailable


def get_artist_decision_repo(repos: SyncRepos) -> ArtistDecisionRepository:
    """The shared artist names, on the request's connection (artist model phase 5 PR 4)."""
    return repos.artist_decisions


def get_station_year_repos(repos: SyncRepos) -> StationYearRepos:
    """The repositories the station-year list reads, on the request's connection (D70).

    No dependency on ``stream_service``: the list works while streaming is off.
    """
    return repos.station_year_repos()


def get_user_settings(repos: SyncRepos) -> UserSettingRepository:
    """The user-settings repository, on the request's connection."""
    return repos.user_settings


def get_musicbrainz_source_status(repos: SyncRepos) -> Callable[[], SourceStatus]:
    """The Settings page's MusicBrainz source read (AUD-R107): the stored choice on the request's
    connection, and the local copy's replication date through its own read-only connection. The
    route runs it off the event loop: a copy that is down takes the 3 s connect timeout."""
    return partial(
        source_status, repos.user_settings, mirror_config(get_settings()), PgMirrorReader.open
    )


def get_streaming_state(request: Request) -> StreamingState:
    """Streaming's state (D34, PG1): ``STREAM_ENABLED`` and whether the app's stream service
    started (``app.state.stream_service``, set at startup)."""
    running = getattr(request.app.state, "stream_service", None) is not None
    return streaming_state(enabled=get_settings().stream_enabled, running=running)


def get_sign_off_folder() -> Path:
    """The one sign-off folder (design note 6, M13): the upload writes it and the stream
    service reads it, both from ``STREAM_WORK_DIR``."""
    return sign_off_folder(get_settings().stream_work_dir)


def _sign_off_commit(repos: RepositoryFactory) -> Callable[[], None]:
    """The request's commit, with a lost database connection translated into the domain's
    ``ClipStorageError`` at this adapter boundary (I3; 503 at the route)."""

    def commit() -> None:
        try:
            repos.commit()
        except psycopg.OperationalError as lost:
            raise ClipStorageError(f"the sign-off setting could not be saved: {lost}") from lost

    return commit


def get_sign_off_ports(
    repos: SyncRepos, folder: Annotated[Path, Depends(get_sign_off_folder)]
) -> SignOffPorts:
    """The sign-off's ports (D26): the request's settings repository and commit, the shared
    sign-off folder and the real content probe (I2)."""
    return SignOffPorts(
        settings=repos.user_settings,
        folder=folder,
        probe=probe_clip,
        commit=_sign_off_commit(repos),
    )


def _liner_commit(repos: RepositoryFactory) -> Callable[[], None]:
    """The request's commit, with a lost database connection translated into the domain's
    ``LinerStorageError`` at this adapter boundary (503 at the route)."""

    def commit() -> None:
        try:
            repos.commit()
        except psycopg.OperationalError as lost:
            raise LinerStorageError(f"the liner could not be saved: {lost}") from lost

    return commit


def get_liner_ports(repos: SyncRepos) -> LinerPorts:
    """The station liners' ports (LR2, LR3): the request's liner and station repositories and
    commit, the liners root under ``STREAM_WORK_DIR`` (the folder the cue task reads) and the
    real content probe, whose unsupported-format message names a liner (not a sign-off)."""
    return LinerPorts(
        liners=repos.broadcast.liners,
        stations=repos.broadcast.stations,
        folder=liner_folder(get_settings().stream_work_dir),
        probe=partial(probe_clip, role="a liner"),
        commit=_liner_commit(repos),
        clock=lambda: datetime.now(UTC),
    )


def get_liner_cue_ports(repos: SyncRepos) -> LinerCuePorts:
    """The liner cue editor's ports (LR11): the request's liner and cue repositories, the
    liners root under ``STREAM_WORK_DIR`` and the liner commit (a lost connection becomes
    ``LinerStorageError``)."""
    return LinerCuePorts(
        liners=repos.broadcast.liners,
        cues=repos.streaming.cues,
        folder=liner_folder(get_settings().stream_work_dir),
        commit=_liner_commit(repos),
    )


def get_work_page_repos(
    conn: Annotated[AsyncConnection[Any], Depends(get_db_connection)],
) -> WorkPageRepos:
    """The work page's readers, on the read route's async connection (3b PR 5a)."""
    return WorkPageRepos(pages=AsyncWorkPageReader(conn), versions=AsyncVersionEntryReader(conn))


def get_artist_works_reader(
    conn: Annotated[AsyncConnection[Any], Depends(get_db_connection)],
) -> ArtistWorksReader:
    """The artist pages' works reads, on the read route's async connection (3b PR 5b, R9)."""
    return AsyncArtistWorksReader(conn)


def get_names_by_artist_reader(
    conn: Annotated[AsyncConnection[Any], Depends(get_db_connection)],
) -> NamesByArtistReader:
    """The "By artist" view's reads, on the read route's async connection (phase 5 PR 1)."""
    return AsyncNamesByArtistReader(conn)


def get_master_choice_repos(repos: SyncRepos) -> MasterChoiceRepos:
    """Choosing a work's master by hand, on the request's connection: the repositories a
    file's move onto the work writes through, and recordings to tell what its page shows."""
    return MasterChoiceRepos(
        move=WorkMoveRepos(
            files=repos.library_files,
            works=repos.works,
            song_masters=repos.song_masters,
            matches=repos.matches,
            performances=repos.performances,
        ),
        recordings=repos.recordings,
    )


def get_cue_coverage() -> CueCoverageRepository:
    """Cue coverage (D77, D89; PG7): works whether streaming is on or off (D51).

    Built, not opened: its bounded connection (``COVERAGE_READ_BOUNDS``) opens only inside
    ``coverage()``, when the route calls it, not here during dependency resolution (where a
    failure could never reach the route's own try/except; coordinator review, PR G2 Task 6).
    """
    return BoundedCueCoverageRepository(get_settings().database_url, COVERAGE_READ_BOUNDS)


def get_cue_editor_ports(repos: SyncRepos) -> CueEditorPorts:
    """The cue editor's ports, on the request's connection: files, stored cues, edits and
    measured endings."""
    return CueEditorPorts(
        files=repos.library_files,
        cues=repos.streaming.cues,
        edits=repos.streaming.edits,
        endings=repos.streaming.endings,
    )


def get_peak_reader() -> ReadPeaks:
    """The waveform's peak reader: FFmpeg from ``settings.ffmpeg_path``, read per call."""
    settings = PeakSettings(ffmpeg=get_settings().ffmpeg_path)
    return lambda path: read_peaks(path, settings)


def get_stream_timing() -> StreamTiming:
    """The radio's timing: the editor checks an edit against what the radio will play."""
    return StreamTiming()
