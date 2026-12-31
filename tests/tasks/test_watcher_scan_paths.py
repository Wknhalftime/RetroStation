"""``library_scan_files_task`` path by path, on fakes (issue #313).

The scan of the disk itself and the missing-file reconciliation have their own tests; here
they are stand-ins, and what is checked is what the task does around them: which files it
groups, what it reports, what it releases, and that it always closes its connections. What
depends on PostgreSQL's own locks and transactions is in
``tests/integration/test_watcher_scan_recovery_pg.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest

from backend.domain.enums import EnrichmentStatus, LogLevel, TaskStatus
from backend.domain.library import AudioHash, AudioMetadata, LibraryFile, LibraryFolder
from backend.services.library_scan_service import FolderScanResult
from backend.tasks import library_enrichment_tasks, library_scan_tasks, library_watcher_tasks
from tests.fakes.system_logs import FakeSystemLogRepository
from tests.fakes.task_progress import FakeTaskProgressRepository
from tests.tasks.scan_fakes import Connection, Repos

JAZZ, ROCK = "/music/jazz", "/music/rock"
SCAN = "staging-task"


@dataclass
class Rig:
    repos: Repos = field(default_factory=Repos)
    progress: FakeTaskProgressRepository = field(default_factory=FakeTaskProgressRepository)
    logs: FakeSystemLogRepository = field(default_factory=FakeSystemLogRepository)
    progress_conn: Connection = field(default_factory=Connection)
    library_conn: Connection = field(default_factory=Connection)
    refuse_connection: Callable[[bool], bool] = lambda _autocommit: False
    written: dict[str, int] = field(default_factory=dict)
    """How many files each folder's visit writes (none unless set)."""
    scanned: list[str] = field(default_factory=list)
    enrichments: int = 0

    def connect(self, _url: str, *, autocommit: bool) -> Connection:
        if self.refuse_connection(autocommit):
            raise psycopg.OperationalError("the server refused the connection")
        return self.progress_conn if autocommit else self.library_conn

    def scan(self, *, folder_path: Path, **_repos: object) -> FolderScanResult:
        folder = folder_path.as_posix()
        self.scanned.append(folder)
        return FolderScanResult(files_written=self.written.get(folder, 0))

    def enqueue_enrichment(self) -> None:
        self.enrichments += 1

    def stage(self, path: str) -> LibraryFolder:
        """``path`` as the poll leaves it: its new hash staged for this scan."""
        folder = LibraryFolder(id=uuid4(), name=Path(path).name, full_path=path, folder_hash="old")
        self.repos.library_folders.upsert(folder)
        self.repos.library_folders.stage_hashes([(folder.id, "new")], SCAN)
        return folder

    def add_file(
        self,
        path: str,
        *,
        title: str | None = None,
        work_id: str | None = None,
        audio_hash: AudioHash | None = None,
        status: EnrichmentStatus = EnrichmentStatus.PENDING,
    ) -> UUID:
        file = LibraryFile(
            id=uuid4(),
            file_path=path,
            format="flac",
            enrichment_status=status,
            work_id=work_id,
            audio_hash=audio_hash,
            audio=AudioMetadata(track_title=title, artist_name="Prince" if title else None),
        )
        self.repos.library_files.upsert(file)
        return file.id

    def file(self, file_id: UUID) -> LibraryFile:
        file = self.repos.library_files.get_by_id(file_id)
        assert file is not None
        return file

    def folder_hash(self, path: str) -> str | None:
        folder = self.repos.library_folders.get_by_path(path)
        assert folder is not None
        return folder.folder_hash

    def staged(self) -> set[UUID]:
        return self.repos.library_folders.get_folders_with_staged_hashes()

    def run(self, *folders: str) -> None:
        library_watcher_tasks.library_scan_files_task.call_local(list(folders), SCAN)

    def statuses(self) -> list[TaskStatus]:
        return [run.status for run in self.progress.received_upserts]

    def messages(self) -> list[str]:
        return [log.message for log in self.logs.all]


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Rig:
    rig = Rig()
    task = library_watcher_tasks
    monkeypatch.setattr(task, "get_settings", lambda: SimpleNamespace(database_url="fake"))
    monkeypatch.setattr(task, "connect_sync", rig.connect)
    monkeypatch.setattr(task, "RepositoryFactory", lambda _conn: rig.repos)
    monkeypatch.setattr(task, "PgTaskProgressRepository", lambda _conn: rig.progress)
    monkeypatch.setattr(task, "PgSystemLogRepository", lambda _conn: rig.logs)
    monkeypatch.setattr(task, "scan_folder_incrementally", rig.scan)
    monkeypatch.setattr(library_scan_tasks, "reconcile_missing_after_scan", lambda *_args: None)
    monkeypatch.setattr(library_enrichment_tasks, "library_enrichment_task", rig.enqueue_enrichment)
    return rig


# ---- lock contention --------------------------------------------------------------------------


@pytest.mark.parametrize("lock_row", [{"acquired": False}, None], ids=["held", "no-answer"])
def test_a_scan_that_cannot_take_the_lock_releases_its_folders_and_does_nothing_else(
    rig: Rig, lock_row: dict[str, bool] | None
) -> None:
    rig.stage(JAZZ)
    rig.library_conn.lock_row = lock_row

    rig.run(JAZZ)

    assert rig.staged() == set(), "the next poll must see the folder again"
    assert rig.folder_hash(JAZZ) == "old", "the folder was not scanned, so it still differs"
    assert rig.scanned == []
    assert rig.progress.received_upserts == []
    assert rig.logs.all == []
    assert rig.enrichments == 0
    assert rig.library_conn.closed and rig.progress_conn.closed


# ---- grouping ---------------------------------------------------------------------------------


def test_a_file_without_a_work_is_grouped_and_queued_for_enrichment(rig: Rig) -> None:
    kiss = rig.add_file(f"{JAZZ}/kiss.flac", title="Kiss", status=EnrichmentStatus.FAILED)

    rig.run(JAZZ)

    file = rig.file(kiss)
    assert file.work_id is not None
    work = rig.repos.works.get_by_id(file.work_id)
    assert work is not None and work.title == "Kiss"
    assert file.recording_id is not None
    recording = rig.repos.recordings.get_by_id(file.recording_id)
    assert recording is not None and recording.work_id == file.work_id
    assert file.enrichment_status == EnrichmentStatus.PENDING


def test_a_file_that_already_has_a_work_is_left_alone(rig: Rig) -> None:
    kiss = rig.add_file(
        f"{JAZZ}/kiss.flac", title="Kiss", work_id="its-work", status=EnrichmentStatus.ENRICHED
    )

    rig.run(JAZZ)

    file = rig.file(kiss)
    assert (file.work_id, file.recording_id) == ("its-work", None)
    assert file.enrichment_status == EnrichmentStatus.ENRICHED


def test_a_copy_joins_its_originals_work_without_inventing_a_recording(rig: Rig) -> None:
    # The same audio elsewhere is on a work, but on no recording: the copy takes the work and
    # its enrichment state stays as it is.
    same_audio = AudioHash.parse("flac-md5:" + "ab" * 16)
    rig.add_file("/elsewhere/kiss.flac", title="Kiss", work_id="its-work", audio_hash=same_audio)
    copy = rig.add_file(
        f"{JAZZ}/kiss.flac", title="Kiss", audio_hash=same_audio, status=EnrichmentStatus.FAILED
    )

    rig.run(JAZZ)

    file = rig.file(copy)
    assert (file.work_id, file.recording_id) == ("its-work", None)
    assert file.enrichment_status == EnrichmentStatus.FAILED


def test_a_file_with_no_tags_stays_ungrouped_and_the_scan_completes(rig: Rig) -> None:
    untagged = rig.add_file(f"{JAZZ}/track01.flac")

    rig.run(JAZZ)

    assert rig.file(untagged).work_id is None
    assert rig.statuses()[-1] == TaskStatus.COMPLETED


@pytest.mark.parametrize(
    "error",
    [psycopg.DataError("bad value"), ValueError("malformed tag"), OSError("unreadable")],
    ids=["database", "metadata", "file"],
)
def test_one_files_expected_failure_leaves_it_for_the_next_visit(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    rig.stage(JAZZ)
    files = [rig.add_file(f"{JAZZ}/{t}.flac", title=t) for t in ("Kiss", "Cream", "1999")]
    group = library_watcher_tasks.assign_work

    def group_all_but_cream(file: LibraryFile, **repos: object) -> object:
        if file.audio.track_title == "Cream":
            raise error
        return group(file, **repos)  # type: ignore[arg-type]

    monkeypatch.setattr(library_watcher_tasks, "assign_work", group_all_but_cream)

    rig.run(JAZZ)

    assert [rig.file(f).work_id is not None for f in files] == [True, False, True]
    assert rig.statuses()[-1] == TaskStatus.COMPLETED
    assert rig.folder_hash(JAZZ) == "new"


def test_a_logic_bug_while_grouping_fails_the_scan(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.stage(JAZZ)
    rig.add_file(f"{JAZZ}/kiss.flac", title="Kiss")

    def broken(_file: LibraryFile, **_repos: object) -> object:
        raise KeyError("no such field")

    monkeypatch.setattr(library_watcher_tasks, "assign_work", broken)

    with pytest.raises(KeyError, match="no such field"):
        rig.run(JAZZ)

    assert rig.statuses()[-1] == TaskStatus.FAILED
    assert rig.staged() == set()
    assert rig.folder_hash(JAZZ) == "old"


# ---- progress and the hand-off ------------------------------------------------------------------


def test_a_scan_reports_each_folder_and_hands_off_once(rig: Rig) -> None:
    rig.stage(JAZZ)
    rig.written = {JAZZ: 2, ROCK: 3}

    rig.run(JAZZ, ROCK)

    runs = rig.progress.received_upserts
    assert len({run.task_id for run in runs}) == 1
    assert rig.statuses() == [TaskStatus.RUNNING] * 3 + [TaskStatus.COMPLETED]
    assert [run.progress_data["processed"] for run in runs] == [0, 1, 2, 2]
    assert [run.progress_data.get("files_written") for run in runs] == [None, 2, 5, 5]
    assert [run.progress_data.get("current_path") for run in runs] == ["", JAZZ, ROCK, None]
    assert all(run.progress_data["total"] == 2 for run in runs)
    assert runs[-1].completed_at is not None
    assert rig.messages() == ["watcher_scan_started", "watcher_scan_completed"]
    assert rig.enrichments == 1
    assert rig.staged() == set()
    assert rig.folder_hash(JAZZ) == "new"
    assert rig.library_conn.closed and rig.progress_conn.closed


@pytest.mark.parametrize("folders", [(JAZZ,), ()], ids=["nothing-new", "no-folders"])
def test_a_scan_that_writes_nothing_completes_without_enrichment(
    rig: Rig, folders: tuple[str, ...]
) -> None:
    rig.run(*folders)

    assert rig.scanned == list(folders)
    assert rig.statuses()[-1] == TaskStatus.COMPLETED
    assert rig.progress.received_upserts[-1].progress_data["files_written"] == 0
    assert rig.enrichments == 0
    assert rig.library_conn.closed and rig.progress_conn.closed


# ---- failures of the task itself ---------------------------------------------------------------


def test_a_failed_scan_releases_its_folders_reports_and_closes(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.stage(JAZZ)

    def unreadable(**_kwargs: object) -> FolderScanResult:
        raise RuntimeError("the disk went away")

    monkeypatch.setattr(library_watcher_tasks, "scan_folder_incrementally", unreadable)

    with pytest.raises(RuntimeError, match="the disk went away"):
        rig.run(JAZZ)

    assert rig.staged() == set()
    assert rig.folder_hash(JAZZ) == "old"
    failed = rig.progress.received_upserts[-1]
    assert failed.status == TaskStatus.FAILED
    assert failed.progress_data == {"error": "the disk went away", "source": "watcher"}
    assert failed.completed_at is not None
    log = rig.logs.all[-1]
    assert (log.message, log.level, log.trace_id) == (
        "watcher_scan_failed",
        LogLevel.ERROR,
        failed.task_id,
    )
    assert rig.enrichments == 0
    assert rig.library_conn.closed and rig.progress_conn.closed


def test_a_refused_data_connection_is_reported_and_the_other_is_closed(rig: Rig) -> None:
    rig.refuse_connection = lambda autocommit: not autocommit

    with pytest.raises(psycopg.OperationalError, match="refused"):
        rig.run(JAZZ)

    assert rig.statuses() == [TaskStatus.FAILED]
    assert rig.messages() == ["watcher_scan_failed"]
    assert rig.progress_conn.closed


def test_with_no_database_at_all_the_connection_error_itself_is_raised(rig: Rig) -> None:
    rig.refuse_connection = lambda _autocommit: True

    with pytest.raises(psycopg.OperationalError, match="refused"):
        rig.run(JAZZ)

    assert rig.progress.received_upserts == []
    assert rig.logs.all == []
