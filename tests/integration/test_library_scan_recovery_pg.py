"""The full scan's grouping pass on real PostgreSQL: what one file's failure leaves (#313).

Not covered, and reported separately: a *database* error part way through a chunk rolls the
whole chunk back, so files grouped earlier in it lose their works until the next scan. The
cases here are the ones where nothing earlier is uncommitted, or nothing is rolled back.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.db.repositories.task_progress import PgTaskProgressRepository
from backend.domain.library import LibraryFile
from backend.services.repository_factory import RepositoryFactory
from backend.tasks import library_scan_tasks
from tests.fixtures.audio_builders import tag_flac, write_flac

Conn = psycopg.Connection[dict[str, Any]]


def _flac(path: Path, artist: str, title: str, level: int) -> Path:
    write_flac(path, [(level, -level)])
    tag_flac(path, {"artist": artist, "title": title})
    return path


def _full_scan(conn: Conn, root: Path, chunk_size: int) -> None:
    library_scan_tasks._run_scan(
        root_path=str(root),
        library_conn=conn,
        repos=RepositoryFactory(conn),
        progress_repo=PgTaskProgressRepository(conn),
        task_id=uuid4().hex,
        chunk_size=chunk_size,
    )
    conn.commit()


def _grouped(conn: Conn, paths: list[Path]) -> list[bool]:
    files = [RepositoryFactory(conn).library_files.get_by_path(str(path)) for path in paths]
    assert None not in files, "every file stays indexed"
    return [file is not None and file.work_id is not None for file in files]


@pytest.mark.parametrize(
    ("error", "chunk_size"),
    [(psycopg.DataError("bad value"), 1), (ValueError("malformed tag"), 100)],
    ids=["database-after-a-chunk-commit", "metadata-inside-a-chunk"],
)
def test_committed_or_unrolled_groupings_survive_a_failed_file_and_a_rescan_repairs_it(
    migrated_db: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    chunk_size: int,
) -> None:
    paths = [
        _flac(tmp_path / "1.flac", "Prince", "Kiss", 300),
        _flac(tmp_path / "2.flac", "ABBA", "Fernando", 500),
        _flac(tmp_path / "3.flac", "Queen", "Bicycle Race", 700),
    ]
    group = library_scan_tasks.assign_work
    seen: list[str] = []

    def fail_the_second(file: LibraryFile, **repos: Any) -> object:
        seen.append(file.file_path)
        if len(seen) == 2:
            raise error
        return group(file, **repos)

    with psycopg.connect(migrated_db, row_factory=dict_row) as conn:
        with monkeypatch.context() as patched:
            patched.setattr(library_scan_tasks, "assign_work", fail_the_second)
            _full_scan(conn, tmp_path, chunk_size)

        assert sorted(seen) == [str(path) for path in paths]
        assert _grouped(conn, paths) == [str(path) != seen[1] for path in paths]

        _full_scan(conn, tmp_path, chunk_size)
        assert _grouped(conn, paths) == [True, True, True]
