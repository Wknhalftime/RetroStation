from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol

import psycopg
from psycopg.rows import DictRow

from backend.db.repositories.artist_cascade import PgArtistCascadeRepository
from backend.db.repositories.artist_credit_files import PgArtistCreditFilesRepository
from backend.db.repositories.artist_decisions import PgArtistDecisionRepository
from backend.db.repositories.artist_linking import PgArtistLinkingRepository
from backend.db.repositories.artist_merges import PgArtistMergeRepository
from backend.db.repositories.artist_names import PgArtistNameRepository
from backend.db.repositories.artist_resolution import PgArtistResolutionRepository
from backend.db.repositories.artist_tag_files import PgArtistTagFilesRepository
from backend.db.repositories.artist_wave import PgArtistWaveRepository
from backend.db.repositories.artists import PgArtistRepository
from backend.db.repositories.broadcast_artists import PgBroadcastArtistRepository
from backend.db.repositories.broadcast_days import PgBroadcastDayRepository
from backend.db.repositories.broadcast_play_events import PgBroadcastPlayEventRepository
from backend.db.repositories.broadcast_playlists import PgBroadcastPlaylistRepository
from backend.db.repositories.broadcast_stations import PgBroadcastStationRepository
from backend.db.repositories.broadcast_track_identities import PgBroadcastTrackIdentityRepository
from backend.db.repositories.cache_fill_work import PgCacheFillWorkRepository
from backend.db.repositories.credit_picks import PgCreditPickRepository
from backend.db.repositories.format_overrides import PgFormatOverrideRepository
from backend.db.repositories.library_files import PgLibraryFileRepository
from backend.db.repositories.library_folders import PgLibraryFolderRepository
from backend.db.repositories.library_quarantine import PgLibraryQuarantineRepository
from backend.db.repositories.library_suggestions import PgLibrarySuggestionRepository
from backend.db.repositories.link_check import PgLinkCheckRepository
from backend.db.repositories.log_name_links import PgLogNameLinkRepository
from backend.db.repositories.log_name_placeholders import PgLogNamePlaceholderRepository
from backend.db.repositories.matches import PgMatchRepository
from backend.db.repositories.mb_cache_listing import PgMusicBrainzCacheListing
from backend.db.repositories.merge_list import PgMergeListRepository
from backend.db.repositories.missing_files import PgMissingFileListingRepository
from backend.db.repositories.musicbrainz_cache import PgMusicBrainzCacheRepository
from backend.db.repositories.performances import PgPerformanceRepository
from backend.db.repositories.play_file_resolution import PgPlayFileResolutionRepository
from backend.db.repositories.playable_schedule import PgPlayableScheduleRepository
from backend.db.repositories.recording_index import PgRecordingIndexRepository
from backend.db.repositories.recordings import PgRecordingRepository
from backend.db.repositories.silent_files import PgSilentFileReportRepository
from backend.db.repositories.song_decisions import PgSongDecisionRepository
from backend.db.repositories.song_masters import PgSongMasterRepository
from backend.db.repositories.station_liners import PgStationLinerRepository
from backend.db.repositories.stream_cue_edits import PgStreamCueEditRepository
from backend.db.repositories.stream_cue_work import PgCueWorkRepository
from backend.db.repositories.stream_cues import PgStreamCueRepository
from backend.db.repositories.stream_endings import PgStreamEndingRepository
from backend.db.repositories.system_logs import PgSystemLogRepository
from backend.db.repositories.task_progress import PgTaskProgressRepository
from backend.db.repositories.user_settings import PgUserSettingRepository
from backend.db.repositories.version_entries import PgVersionEntryRepository
from backend.db.repositories.work_curation import PgWorkCurationRepository
from backend.db.repositories.work_keep_apart import PgWorkKeepApartRepository
from backend.db.repositories.work_merges import PgWorkMergeRepository
from backend.db.repositories.works import PgWorkRepository
from backend.db.sync_conn import commit_or_unavailable, connect_sync
from backend.domain.linking import LinkingThresholds
from backend.domain.matching import SongThresholds
from backend.repositories.recording_index import RecordingIndexRepository
from backend.services.artist_resolution_service import ArtistResolutionRepos
from backend.services.credit_pick_service import CreditPickRepos
from backend.services.identity_resolution_service import RecalcRepos, SongDecisionRepos
from backend.services.m3u_generator_service import M3uRepos
from backend.services.matching_constants import (
    MB_AUTO_LINK_SCORE,
    MB_SCORE_GAP,
    SONG_MIN_PRESENTATION_SCORE,
)
from backend.services.merge_list_service import MergeListRepos
from backend.services.missing_file_reconciliation_service import ReconciliationRepos
from backend.services.song_match_service import SongMatchService
from backend.services.streaming.station_years import StationYearRepos
from backend.services.work_curation_service import WorkCurationRepos
from backend.services.work_merge_service import WorkMergeRepos


@dataclass
class BroadcastRepos:
    """Broadcast-domain repositories; ``liners`` is each station's liner library (LR3);
    ``resolution`` holds what the artist Resolve and Unmatch write (phase 1a, C75), and
    ``cascade`` their cascade on the name's lines (phase 1b); ``placeholders`` is the
    not-an-artist list (phase 1c, C7)."""

    stations: PgBroadcastStationRepository
    playlists: PgBroadcastPlaylistRepository
    artists: PgBroadcastArtistRepository
    identities: PgBroadcastTrackIdentityRepository
    events: PgBroadcastPlayEventRepository
    days: PgBroadcastDayRepository
    liners: PgStationLinerRepository
    resolution: PgArtistResolutionRepository
    cascade: PgArtistCascadeRepository
    placeholders: PgLogNamePlaceholderRepository


@dataclass
class LibraryRepos:
    """Library-domain repositories."""

    files: PgLibraryFileRepository
    folders: PgLibraryFolderRepository
    quarantine: PgLibraryQuarantineRepository
    format_overrides: PgFormatOverrideRepository
    missing_files: PgMissingFileListingRepository


@dataclass
class CatalogRepos:
    """Catalog-domain repositories (artists, works, recordings, masters).

    ``play_file_resolution`` reads curation's view of which file plays for a play (D17);
    ``work_curation`` holds the works writes' own statements (phase 0c, C75);
    ``log_name_links`` is the log names' links to artists (phase 1a, C30).
    """

    artists: PgArtistRepository
    artist_linking: PgArtistLinkingRepository
    works: PgWorkRepository
    recordings: PgRecordingRepository
    matches: PgMatchRepository
    song_masters: PgSongMasterRepository
    play_file_resolution: PgPlayFileResolutionRepository
    work_curation: PgWorkCurationRepository
    log_name_links: PgLogNameLinkRepository


@dataclass
class SystemRepos:
    """System/infrastructure repositories."""

    task_progress: PgTaskProgressRepository
    musicbrainz_cache: PgMusicBrainzCacheRepository
    user_settings: PgUserSettingRepository
    system_logs: PgSystemLogRepository


@dataclass
class StreamingRepos:
    """Tune-in streaming repositories: the cue cache, the playable schedule reader, the
    cue pre-computation work reader (``cue_work``), the Library Silent Files report's read
    (``silent_files``, S6), the manual cue edits (``edits``), and the measured song endings
    (``endings``, EOM ending rules).

    The reader checks no cue freshness (D20): a cue row for the final file's audio is used as
    it is, whatever its ``analyser_version``.
    """

    cues: PgStreamCueRepository
    schedule: PgPlayableScheduleRepository
    cue_work: PgCueWorkRepository
    silent_files: PgSilentFileReportRepository
    edits: PgStreamCueEditRepository
    endings: PgStreamEndingRepository


class RepositoryFactory:
    """Instantiate all PG repositories from a single connection.

    Provides grouped sub-factories (``repos.broadcast``, ``repos.library``,
    ``repos.catalog``, ``repos.system``, ``repos.streaming``) and flat attribute access for
    backwards compatibility with existing task and router code.
    """

    def __init__(self, conn: psycopg.Connection[DictRow]) -> None:
        self._conn = conn
        self.broadcast = BroadcastRepos(
            stations=PgBroadcastStationRepository(conn),
            playlists=PgBroadcastPlaylistRepository(conn),
            artists=PgBroadcastArtistRepository(conn),
            identities=PgBroadcastTrackIdentityRepository(conn),
            events=PgBroadcastPlayEventRepository(conn),
            days=PgBroadcastDayRepository(conn),
            liners=PgStationLinerRepository(conn),
            resolution=PgArtistResolutionRepository(conn),
            cascade=PgArtistCascadeRepository(conn),
            placeholders=PgLogNamePlaceholderRepository(conn),
        )
        self.library = LibraryRepos(
            files=PgLibraryFileRepository(conn),
            folders=PgLibraryFolderRepository(conn),
            quarantine=PgLibraryQuarantineRepository(conn),
            format_overrides=PgFormatOverrideRepository(conn),
            missing_files=PgMissingFileListingRepository(conn),
        )
        self.catalog = CatalogRepos(
            artists=PgArtistRepository(conn),
            artist_linking=PgArtistLinkingRepository(conn),
            works=PgWorkRepository(conn),
            recordings=PgRecordingRepository(conn),
            matches=PgMatchRepository(conn),
            song_masters=PgSongMasterRepository(conn),
            play_file_resolution=PgPlayFileResolutionRepository(conn),
            work_curation=PgWorkCurationRepository(conn),
            log_name_links=PgLogNameLinkRepository(conn),
        )
        self.system = SystemRepos(
            task_progress=PgTaskProgressRepository(conn),
            musicbrainz_cache=PgMusicBrainzCacheRepository(conn),
            user_settings=PgUserSettingRepository(conn),
            system_logs=PgSystemLogRepository(conn),
        )
        self.streaming = StreamingRepos(
            cues=PgStreamCueRepository(conn),
            schedule=PgPlayableScheduleRepository(conn),
            cue_work=PgCueWorkRepository(conn),
            silent_files=PgSilentFileReportRepository(conn),
            edits=PgStreamCueEditRepository(conn),
            endings=PgStreamEndingRepository(conn),
        )

        # Flat access — delegates to sub-factories for backwards compatibility
        self.broadcast_stations = self.broadcast.stations
        self.broadcast_playlists = self.broadcast.playlists
        self.broadcast_artists = self.broadcast.artists
        self.broadcast_identities = self.broadcast.identities
        self.broadcast_events = self.broadcast.events
        self.broadcast_days = self.broadcast.days
        self.log_name_placeholders = self.broadcast.placeholders
        self.artists = self.catalog.artists
        self.artist_linking = self.catalog.artist_linking
        self.works = self.catalog.works
        self.recordings = self.catalog.recordings
        self.matches = self.catalog.matches
        self.song_masters = self.catalog.song_masters
        self.play_file_resolution = self.catalog.play_file_resolution
        self.work_curation = self.catalog.work_curation
        self.log_name_links = self.catalog.log_name_links
        self.library_files = self.library.files
        self.library_suggestions = PgLibrarySuggestionRepository(conn)
        self.artist_tag_files = PgArtistTagFilesRepository(conn)
        self.artist_credit_files = PgArtistCreditFilesRepository(conn)
        self.artist_names = PgArtistNameRepository(conn)
        self.artist_merges = PgArtistMergeRepository(conn)
        self.artist_wave = PgArtistWaveRepository(conn)
        self.version_entries = PgVersionEntryRepository(conn)
        self.song_decisions = PgSongDecisionRepository(conn)
        self.performances = PgPerformanceRepository(conn)
        self.credit_picks = PgCreditPickRepository(conn)
        self.work_merges = PgWorkMergeRepository(conn)
        self.merge_list = PgMergeListRepository(conn)
        self.artist_decisions = PgArtistDecisionRepository(conn)
        self.work_keep_apart = PgWorkKeepApartRepository(conn)
        self.mb_cache_listing = PgMusicBrainzCacheListing(conn)
        self.cache_fill_work = PgCacheFillWorkRepository(conn)
        self.link_check = PgLinkCheckRepository(conn)
        self.library_folders = self.library.folders
        self.library_quarantine = self.library.quarantine
        self.format_overrides = self.library.format_overrides
        self.missing_files = self.library.missing_files
        self.task_progress = self.system.task_progress
        self.musicbrainz_cache = self.system.musicbrainz_cache
        self.user_settings = self.system.user_settings
        self.system_logs = self.system.system_logs

    def commit(self) -> None:
        """Commit the request's connection now, ahead of an action that cannot be undone
        (e.g. the sign-off's old clip file is deleted only after this commit lands, PG3/I1)."""
        self._conn.commit()

    def commit_or_unavailable(self) -> None:
        """Commit the request's connection now; a connection lost before or during the commit
        is the domain's ``StorageUnavailableError`` (503 at a route)."""
        commit_or_unavailable(self._conn)

    def m3u_repos(self) -> M3uRepos:
        """The repositories both M3U exports read."""
        return M3uRepos(
            track_identities=self.broadcast.identities,
            play_file_resolution=self.catalog.play_file_resolution,
            library_files=self.library.files,
            user_settings=self.system.user_settings,
        )

    def station_year_repos(self) -> StationYearRepos:
        """The repositories the station-year list reads (D70)."""
        return StationYearRepos(stations=self.broadcast.stations, days=self.broadcast.days)


@contextmanager
def recalc_repos(db_url: str) -> Iterator[RecalcRepos]:
    """Open a sync connection scoped to one manual-resolve master recalc.

    Composition root for ``identity_resolution_service.recalculate_for_work_sync``'s
    ``repos_factory`` argument (AUD-054): builds the concrete Pg adapters and
    hands back the ``RecalcRepos`` port bundle the service depends on, so
    that module never imports ``backend.db`` itself.
    """
    with connect_sync(db_url) as conn:
        yield RecalcRepos(
            song_masters=PgSongMasterRepository(conn),
            recordings=PgRecordingRepository(conn),
            library_files=PgLibraryFileRepository(conn),
            commit=conn.commit,
        )


def reconciliation_repos(repos: RepositoryFactory) -> ReconciliationRepos:
    """The port bundle missing-file folds and deletes write through, on *repos*' connection.

    Composition root, beside recalc_repos (AUD-054): the scan task and the Missing
    Files endpoints build it here instead of each wiring it by hand.
    """
    return ReconciliationRepos(
        files=repos.library_files,
        matches=repos.matches,
        works=repos.works,
        song_masters=repos.song_masters,
        format_overrides=repos.format_overrides,
        performances=repos.performances,
    )


def work_curation_repos(repos: RepositoryFactory) -> WorkCurationRepos:
    """The port bundle the works writes (merge, split, reassign, format overrides, the
    master delete) run through, on *repos*' connection (phase 0c, C75)."""
    return WorkCurationRepos(
        curation=repos.work_curation,
        works=repos.works,
        files=repos.library_files,
        recordings=repos.recordings,
        song_masters=repos.song_masters,
        overrides=repos.format_overrides,
        matches=repos.matches,
        artists=repos.artists,
        links=repos.log_name_links,
        merges=repos.artist_merges,
        performances=repos.performances,
        lines=repos.work_merges,
        credits=repos.credit_picks,
        keep_apart=repos.work_keep_apart,
    )


def work_merge_repos(repos: RepositoryFactory) -> WorkMergeRepos:
    """The guarded merge's bundle, on *repos*' connection (phase 3b PR 3)."""
    return WorkMergeRepos(curation=work_curation_repos(repos), log=repos.work_merges)


def merge_list_repos(repos: RepositoryFactory) -> MergeListRepos:
    """The merge list's bundle, on *repos*' connection (phase 3b PR 4)."""
    return MergeListRepos(
        merge_list=repos.merge_list,
        settings=repos.user_settings,
        works=repos.works,
        performances=repos.performances,
        merge=work_merge_repos(repos),
        keep_apart=repos.work_keep_apart,
    )


def recording_index_repo(conn: psycopg.Connection[DictRow]) -> RecordingIndexRepository:
    """The global recording index on an autocommit connection (phase 3b PR 4, S5)."""
    return PgRecordingIndexRepository(conn)


def song_decision_repos(repos: RepositoryFactory) -> SongDecisionRepos:
    """The port bundle a song's Resolve, Reject and Unmatch write through, on *repos*'
    connection (phase 3a PR 1, C75): its matches through the one song-match writer (C52)."""
    return SongDecisionRepos(
        songs=repos.song_decisions,
        files=repos.library_files,
        song_matches=SongMatchService(repos.matches),
        commit=repos.commit_or_unavailable,
    )


def artist_resolution_repos(repos: RepositoryFactory) -> ArtistResolutionRepos:
    """The port bundle the artist Resolve and Unmatch write through, on *repos*' connection
    (phase 1a, C75)."""
    return ArtistResolutionRepos(
        resolution=repos.broadcast.resolution,
        links=repos.log_name_links,
        catalog=repos.artists,
        cascade=repos.broadcast.cascade,
        commit=repos.commit_or_unavailable,
        names=repos.broadcast_artists,
        placeholders=repos.log_name_placeholders,
    )


def credit_pick_repos(repos: RepositoryFactory) -> CreditPickRepos:
    """The port bundle Credit picks read and write through, on *repos*' connection (phase 3a
    PR 3, S9)."""
    return CreditPickRepos(
        credit_picks=repos.credit_picks, performances=repos.performances, matches=repos.matches
    )


# --- thresholds (phase 4.2 PR 1, S3; C25, C48; AUD-R022 D6, AUD-R095) -----------------------------


class ThresholdSettings(Protocol):
    """The two settings the thresholds read; the locked matching-run rigs' settings hold both."""

    @property
    def strong_match_threshold(self) -> int: ...

    @property
    def broadcast_name_max_len(self) -> int: ...


@dataclass(frozen=True)
class Thresholds:
    """Evidence linking's values and song matching's, built once (C25, C48)."""

    linking: LinkingThresholds
    song: SongThresholds


def build_thresholds(settings: ThresholdSettings) -> Thresholds:
    """The one place either is built (C25). The linker keeps its module's defaults, with the
    log's name width. Song matching's values come from where it reads them today (AUD-R022 D6):
    its constants, and only the strong match from the settings, so an artist-tuned .env never
    moves song matching (C48)."""
    return Thresholds(
        linking=LinkingThresholds(name_max_len=settings.broadcast_name_max_len),
        song=SongThresholds(
            auto_match=MB_AUTO_LINK_SCORE,
            strong_match=settings.strong_match_threshold,
            lead=MB_SCORE_GAP,
            floor=SONG_MIN_PRESENTATION_SCORE,
        ),
    )
