"""``library_scan_task`` path by path, on fakes (issue #313).

Walking the disk and reconciling missing files have their own tests; here they are stand-ins,
and what is checked is the task around them: the grouping pass, the reports and the
connections. What depends on real transactions is in
``tests/integration/test_library_scan_recovery_pg.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest

from backend.domain.enums import EnrichmentStatus, LogLevel, TaskStatus
from backend.domain.library import AudioHash, AudioMetadata, LibraryFile, LibraryQuarantine
from backend.tasks import (
    library_enrichment_tasks,
    library_hash_backfill_tasks,
    library_scan_tasks,
)
from tests.fakes.system_logs import FakeSystemLogRepository
from tests.fakes.task_progress import FakeTaskProgressRepository
from tests.tasks.scan_fakes import Connection, Repos

ROOT = "/music"


@dataclass
class Rig:
    repos: Repos = field(default_factory=Repos)
    progress: FakeTaskProgressRepository = field(default_factory=FakeTaskProgressRepository)
    logs: FakeSystemLogRepository = field(default_factory=FakeSystemLogRepository)
    progress_conn: Connection = field(default_factory=Connection)
    library_conn: Connection = field(default_factory=Connection)
    refuse_connection: Callable[[bool], bool] = lambda _autocommit: False
    on_disk: list[LibraryFile] = field(default_factory=list)
    enqueued: list[str] = field(default_factory=list)

    def connect(self, _url: str, *, autocommit: bool) -> Connection:
        if self.refuse_connection(autocommit):
            raise psycopg.OperationalError("the server refused the connection")
        return self.progress_conn if autocommit else self.library_conn

    def walk(
        self, _root: Path, *, on_file: Callable[[LibraryFile], None], **_callbacks: object
    ) -> tuple[list[LibraryFile], list[LibraryQuarantine]]:
        for file in self.on_disk:
            on_file(file)
        return self.on_disk, []

    def put(
        self,
        name: str,
        *,
        title: str,
        audio_hash: AudioHash | None = None,
        status: EnrichmentStatus = EnrichmentStatus.PENDING,
    ) -> str:
        """Add a file the walk will find, and answer its path."""
        path = str(Path(ROOT) / name)
        self.on_disk.append(
            LibraryFile(
                id=uuid4(),
                file_path=path,
                format="flac",
                enrichment_status=status,
                audio_hash=audio_hash,
                audio=AudioMetadata(track_title=title, artist_name="Prince"),
            )
        )
        return path

    def file(self, path: str) -> LibraryFile:
        file = self.repos.library_files.get_by_path(path)
        assert file is not None
        return file

    def run(self) -> None:
        library_scan_tasks.library_scan_task.call_local(ROOT)

    def statuses(self) -> list[TaskStatus]:
        return [run.status for run in self.progress.received_upserts]

    def messages(self) -> list[str]:
        return [log.message for log in self.logs.all]


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Rig:
    rig = Rig()
    task = library_scan_tasks
    monkeypatch.setattr(task, "get_settings", lambda: SimpleNamespace(database_url="fake"))
    monkeypatch.setattr(task, "connect_sync", rig.connect)
    monkeypatch.setattr(task, "RepositoryFactory", lambda _conn: rig.repos)
    monkeypatch.setattr(task, "PgTaskProgressRepository", lambda _conn: rig.progress)
    monkeypatch.setattr(task, "PgSystemLogRepository", lambda _conn: rig.logs)
    monkeypatch.setattr(task, "scan_directory", rig.walk)
    monkeypatch.setattr(task, "diff_tree", lambda *_args: ([], []))
    monkeypatch.setattr(task, "reconcile_missing_after_scan", lambda *_args: None)
    monkeypatch.setattr(
        library_hash_backfill_tasks,
        "library_hash_backfill_task",
        lambda: rig.enqueued.append("hashes"),
    )
    monkeypatch.setattr(
        library_enrichment_tasks,
        "library_enrichment_task",
        lambda: rig.enqueued.append("enrichment"),
    )
    return rig


# ---- grouping ---------------------------------------------------------------------------------


def test_a_new_file_is_grouped_and_the_scan_hands_off(rig: Rig) -> None:
    kiss = rig.put("kiss.flac", title="Kiss")

    rig.run()

    file = rig.file(kiss)
    assert file.work_id is not None and file.recording_id is not None
    work = rig.repos.works.get_by_id(file.work_id)
    assert work is not None and work.title == "Kiss"
    assert rig.statuses()[-1] == TaskStatus.COMPLETED
    assert rig.messages() == ["scan_started", "scan_completed"]
    assert rig.enqueued == ["hashes", "enrichment"]
    assert rig.library_conn.closed and rig.progress_conn.closed


def test_a_copy_joins_its_originals_work_without_inventing_a_recording(
    rig: Rig, tmp_path: Path
) -> None:
    # The same audio elsewhere is on a work, but on no recording. The original is still on
    # disk, so the new file is a copy of it and not the same file moved.
    original = tmp_path / "kiss.flac"
    original.touch()
    same_audio = AudioHash.parse("flac-md5:" + "ab" * 16)
    rig.repos.library_files.upsert(
        LibraryFile(
            id=uuid4(),
            file_path=str(original),
            format="flac",
            enrichment_status=EnrichmentStatus.ENRICHED,
            work_id="its-work",
            audio_hash=same_audio,
        )
    )
    copy = rig.put("kiss.flac", title="Kiss", audio_hash=same_audio, status=EnrichmentStatus.FAILED)

    rig.run()

    file = rig.file(copy)
    assert file.id != rig.file(str(original)).id
    assert (file.work_id, file.recording_id) == ("its-work", None)
    assert file.enrichment_status == EnrichmentStatus.FAILED


@pytest.mark.parametrize(
    "error",
    [psycopg.DataError("bad value"), ValueError("malformed tag"), OSError("unreadable")],
    ids=["database", "metadata", "file"],
)
def test_a_files_expected_failure_does_not_stop_the_files_after_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    kiss, cream = rig.put("a.flac", title="Kiss"), rig.put("b.flac", title="Cream")
    group = library_scan_tasks.assign_work

    def group_all_but_kiss(file: LibraryFile, **repos: object) -> object:
        if file.audio.track_title == "Kiss":
            raise error
        return group(file, **repos)  # type: ignore[arg-type]

    monkeypatch.setattr(library_scan_tasks, "assign_work", group_all_but_kiss)

    rig.run()

    assert rig.file(kiss).work_id is None
    assert rig.file(cream).work_id is not None
    assert rig.statuses()[-1] == TaskStatus.COMPLETED


def test_a_logic_bug_while_grouping_fails_the_scan(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.put("kiss.flac", title="Kiss")

    def broken(_file: LibraryFile, **_repos: object) -> object:
        raise KeyError("no such field")

    monkeypatch.setattr(library_scan_tasks, "assign_work", broken)

    with pytest.raises(KeyError, match="no such field"):
        rig.run()

    assert rig.statuses()[-1] == TaskStatus.FAILED
    assert rig.messages() == ["scan_started", "scan_failed"]
    assert rig.enqueued == []
    assert rig.library_conn.closed and rig.progress_conn.closed


# ---- nothing to do, and connections refused ---------------------------------------------------


def test_an_empty_scan_completes_with_a_warning_and_hands_nothing_off(rig: Rig) -> None:
    rig.run()

    done = rig.progress.received_upserts[-1]
    assert done.status == TaskStatus.COMPLETED
    assert done.progress_data["warning"] == "no_audio_files_found"
    assert rig.enqueued == []
    assert rig.library_conn.closed and rig.progress_conn.closed


def test_a_refused_data_connection_is_reported_and_the_other_is_closed(rig: Rig) -> None:
    rig.refuse_connection = lambda autocommit: not autocommit

    with pytest.raises(psycopg.OperationalError, match="refused"):
        rig.run()

    assert rig.statuses() == [TaskStatus.RUNNING, TaskStatus.FAILED]
    failed = rig.progress.received_upserts[-1]
    assert failed.progress_data["error"] == "the server refused the connection"
    log = rig.logs.all[-1]
    assert (log.message, log.level, log.trace_id) == (
        "scan_failed",
        LogLevel.ERROR,
        failed.task_id,
    )
    assert rig.progress_conn.closed


def test_with_no_database_at_all_the_connection_error_itself_is_raised(rig: Rig) -> None:
    rig.refuse_connection = lambda _autocommit: True

    with pytest.raises(psycopg.OperationalError, match="refused"):
        rig.run()

    assert rig.progress.received_upserts == []
    assert rig.logs.all == []
