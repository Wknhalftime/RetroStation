"""The watcher's scan task on real PostgreSQL: its advisory lock and its transactions (#313).

Only what a fake cannot answer: that a lock another scan holds is respected and given back,
that one file's failed grouping takes back exactly its own writes, and that a scan that dies
keeps the folders it had finished and frees the ones it had staged.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.config import get_settings
from backend.domain.library import LibraryFile
from backend.services.folder_hash_service import diff_tree
from backend.services.library_scan_service import FolderScanResult
from backend.services.repository_factory import RepositoryFactory
from backend.tasks import (
    library_enrichment_tasks,
    library_scan_tasks,
    library_watcher_tasks,
)
from backend.tasks.library_watcher_tasks import detect_changed_folders, library_scan_files_task
from tests.fixtures.audio_builders import tag_flac, write_flac

Conn = psycopg.Connection[dict[str, Any]]

SCAN = "staging-task"


@pytest.fixture
def conn(migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Conn]:
    """The test's own connection; the task opens its own to the same database, and its
    hand-off to enrichment is switched off so nothing reaches the real task queue."""
    monkeypatch.setenv("DATABASE_URL", migrated_db)
    monkeypatch.setattr(library_enrichment_tasks, "library_enrichment_task", lambda: None)
    get_settings.cache_clear()
    with psycopg.connect(migrated_db, row_factory=dict_row, autocommit=True) as conn:
        yield conn
    monkeypatch.undo()
    get_settings.cache_clear()


def _flac(path: Path, artist: str, title: str, level: int) -> Path:
    write_flac(path, [(level, -level)])
    tag_flac(path, {"artist": artist, "title": title})
    return path


def _stage_changes(conn: Conn, root: Path) -> list[str]:
    """The poll's part: find the changed folders under ``root`` and stage their hashes."""
    folders = RepositoryFactory(conn).library_folders
    changed, pending = detect_changed_folders(folders, folders, str(root), datetime.now(UTC))
    folders.stage_hashes(pending, SCAN)
    return sorted(changed)


def _still_changed(conn: Conn, root: Path) -> list[str]:
    """The folders the next poll would scan."""
    folders = RepositoryFactory(conn).library_folders
    return sorted(detect_changed_folders(folders, folders, str(root), datetime.now(UTC))[0])


def _stored(conn: Conn, path: Path) -> LibraryFile | None:
    return RepositoryFactory(conn).library_files.get_by_path(str(path))


def _column(conn: Conn, query: str) -> list[Any]:
    return [next(iter(row.values())) for row in conn.execute(query).fetchall()]  # type: ignore[arg-type]


def _lock_is_free(conn: Conn, folder: str) -> bool:
    row = conn.execute(
        "SELECT pg_try_advisory_lock(hashtext(%s)::bigint) AS free", (folder,)
    ).fetchone()
    assert row is not None
    return bool(row["free"])


def test_a_folder_another_scan_holds_is_left_for_the_next_poll(
    conn: Conn, migrated_db: str, tmp_path: Path
) -> None:
    diff_tree(str(tmp_path), RepositoryFactory(conn).library_folders)
    kiss = _flac(tmp_path / "prince" / "kiss.flac", "Prince", "Kiss", 300)
    changed = _stage_changes(conn, tmp_path)
    assert changed == [str(kiss.parent)]

    with psycopg.connect(migrated_db) as other_scan:
        other_scan.execute("SELECT pg_advisory_lock(hashtext(%s)::bigint)", (changed[0],))
        library_scan_files_task.call_local(changed, SCAN)

    assert _stored(conn, kiss) is None
    assert _column(conn, "SELECT status FROM progress_tracking") == []
    assert _still_changed(conn, tmp_path) == changed

    # Once the other scan is gone the same folder is scanned, and its lock is given back.
    assert _stage_changes(conn, tmp_path) == changed
    library_scan_files_task.call_local(changed, SCAN)
    assert _stored(conn, kiss) is not None
    assert _still_changed(conn, tmp_path) == []
    assert _lock_is_free(conn, changed[0])


@pytest.mark.parametrize(
    "error",
    [psycopg.DataError("bad value"), ValueError("malformed tag")],
    ids=["database", "metadata"],
)
def test_a_files_failed_grouping_takes_back_only_its_own_writes(
    conn: Conn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    album = tmp_path / "various"
    paths = [
        _flac(album / "1.flac", "Prince", "Kiss", 300),
        _flac(album / "2.flac", "ABBA", "Fernando", 500),
        _flac(album / "3.flac", "Queen", "Bicycle Race", 700),
    ]
    group = library_scan_tasks.assign_work
    grouped: list[str] = []

    def fail_the_second(file: LibraryFile, **repos: Any) -> object:
        """Group for real, then fail the second file after its rows were written."""
        result = group(file, **repos)
        grouped.append(file.file_path)
        if len(grouped) == 2:
            raise error
        return result

    monkeypatch.setattr(library_scan_tasks, "assign_work", fail_the_second)

    library_scan_files_task.call_local([str(album)], SCAN)

    assert sorted(grouped) == [str(path) for path in paths]
    failed = grouped[1]
    for path in paths:
        file = _stored(conn, path)
        assert file is not None
        assert (file.work_id is None) == (str(path) == failed)
        assert (file.recording_id is None) == (str(path) == failed)
    for table in ("artists", "works", "recordings", "song_masters"):
        assert _column(conn, f"SELECT count(*) FROM {table}") == [2], table
    assert _column(conn, "SELECT status FROM progress_tracking") == ["completed"]

    # The next visit repairs the file that failed, though nothing on disk changed.
    library_scan_files_task.call_local([str(album)], SCAN)
    repaired = _stored(conn, Path(failed))
    assert repaired is not None and repaired.work_id is not None


def test_a_scan_that_dies_keeps_finished_folders_and_frees_its_staged_ones(
    conn: Conn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    diff_tree(str(tmp_path), RepositoryFactory(conn).library_folders)
    kiss = _flac(tmp_path / "a" / "kiss.flac", "Prince", "Kiss", 300)
    fernando = _flac(tmp_path / "b" / "fernando.flac", "ABBA", "Fernando", 500)
    changed = _stage_changes(conn, tmp_path)
    assert changed == [str(kiss.parent), str(fernando.parent)]
    scan = library_watcher_tasks.scan_folder_incrementally

    def die_in_b(*, folder_path: Path, **repos: Any) -> FolderScanResult:
        result = scan(folder_path=folder_path, **repos)
        if folder_path == fernando.parent:
            raise RuntimeError("the worker was told to stop")
        return result

    monkeypatch.setattr(library_watcher_tasks, "scan_folder_incrementally", die_in_b)

    with pytest.raises(RuntimeError, match="told to stop"):
        library_scan_files_task.call_local(changed, SCAN)

    finished = _stored(conn, kiss)
    assert finished is not None and finished.work_id is not None
    assert _stored(conn, fernando) is None, "the folder it died in was never committed"
    assert _still_changed(conn, tmp_path) == changed
    assert _column(conn, "SELECT status FROM progress_tracking") == ["failed"]
    assert _column(conn, "SELECT message FROM system_logs ORDER BY created_at") == [
        "watcher_scan_started",
        "watcher_scan_failed",
    ]
    assert _lock_is_free(conn, changed[0])
