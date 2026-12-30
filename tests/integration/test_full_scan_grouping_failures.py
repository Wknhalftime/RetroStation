"""Integration: what one file's failure costs the full scan's grouping pass.

Files are grouped in chunks that commit together. A failure undoes only the file it hit:
the files grouped before it in the chunk keep their works, and the log counts what was kept.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from structlog.testing import capture_logs

from backend.db.repositories.task_progress import PgTaskProgressRepository
from backend.domain.library import LibraryFile
from backend.services.repository_factory import RepositoryFactory
from backend.tasks import library_scan_tasks
from tests.fixtures.audio_builders import tag_flac, write_flac

pytestmark = pytest.mark.integration

Conn = psycopg.Connection[dict[str, Any]]
SONGS = [
    ("Prince", "Kiss"),
    ("ABBA", "Fernando"),
    ("Queen", "Bicycle Race"),
    ("Cher", "Believe"),
]


@pytest.fixture
def library(tmp_path: Path) -> Path:
    """Four files by four artists, none grouped with another."""
    for number, (artist, title) in enumerate(SONGS, start=1):
        path = tmp_path / f"{number}.flac"
        write_flac(path, [(number * 200, -number * 200)])
        tag_flac(path, {"artist": artist, "title": title})
    return tmp_path


def _full_scan(conn: Conn, root: Path, chunk_size: int = 100) -> None:
    library_scan_tasks._run_scan(
        root_path=str(root),
        library_conn=conn,
        repos=RepositoryFactory(conn),
        progress_repo=PgTaskProgressRepository(conn),
        task_id=uuid4().hex,
        chunk_size=chunk_size,
    )
    conn.commit()


def _on_each_grouping(
    monkeypatch: pytest.MonkeyPatch, step: Callable[[int, LibraryFile], None]
) -> None:
    """Call *step* with each file's turn (from 1), after its work is written, before its link."""
    group = library_scan_tasks.assign_work
    turn = 0

    def grouped(file: LibraryFile, **repos: Any) -> object:
        nonlocal turn
        turn += 1
        result = group(file, **repos)
        step(turn, file)
        return result

    monkeypatch.setattr(library_scan_tasks, "assign_work", grouped)


def _grouped_titles(conn: Conn) -> set[str]:
    """The titles of the works that files are linked to."""
    rows = conn.execute(
        "SELECT w.title FROM library_files f JOIN works w ON w.id = f.work_id"
    ).fetchall()
    return {row["title"] for row in rows}


@pytest.mark.parametrize("failure", ["database", "metadata"])
def test_a_failed_file_undoes_only_its_own_grouping(
    migrated_db: str, library: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    failed: list[str] = []

    with psycopg.connect(migrated_db, row_factory=dict_row) as conn:

        def fail_the_third(turn: int, file: LibraryFile) -> None:
            if turn != 3:
                return
            failed.append(file.audio.track_title or "")
            if failure == "database":
                conn.execute("SELECT 1 / 0")
            raise ValueError("malformed tag")

        with monkeypatch.context() as patched, capture_logs() as logs:
            _on_each_grouping(patched, fail_the_third)
            _full_scan(conn, library)

        kept = {title for _, title in SONGS} - set(failed)
        assert len(kept) == 3
        assert _grouped_titles(conn) == kept
        works = {row["title"] for row in conn.execute("SELECT title FROM works").fetchall()}
        assert works == kept, "the failed file leaves no half-made work behind"
        totals = [entry for entry in logs if entry["event"] == "scan_grouping_complete"]
        assert [(entry["grouped"], entry["total"]) for entry in totals] == [(3, 4)]

        _full_scan(conn, library)
        assert _grouped_titles(conn) == {title for _, title in SONGS}


def test_groupings_commit_a_chunk_at_a_time(
    migrated_db: str, library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not a file at a time: a first scan of a large library would wait on every commit."""
    committed: list[int] = []

    with (
        psycopg.connect(migrated_db, row_factory=dict_row) as conn,
        psycopg.connect(migrated_db, row_factory=dict_row, autocommit=True) as observer,
    ):
        _on_each_grouping(
            monkeypatch, lambda _turn, _file: committed.append(len(_grouped_titles(observer)))
        )
        _full_scan(conn, library, chunk_size=2)

        assert committed == [0, 0, 2, 2]
        assert len(_grouped_titles(observer)) == 4


def test_a_lost_connection_stops_the_scan_at_once(
    migrated_db: str, library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    turns: list[int] = []
    conn = psycopg.connect(migrated_db, row_factory=dict_row)

    def lose_the_connection(turn: int, _file: LibraryFile) -> None:
        turns.append(turn)
        conn.execute("SELECT pg_terminate_backend(pg_backend_pid())")

    _on_each_grouping(monkeypatch, lose_the_connection)
    with conn, pytest.raises(psycopg.OperationalError):
        _full_scan(conn, library)

    assert turns == [1]
