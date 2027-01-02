"""Tagging a wrong file fixes it (artist model phase 5 PR 4, SPEC S10a; AUD-R134), on PostgreSQL
with real FLAC files read by a real scan.

The shared names page offers only Merge and Keep separate. A file filed under the wrong act of a
shared name is fixed by its tags instead, so this pins what that rests on: an untagged file
credited to one Alice Cooper (the singer) gets the other's (the band's) artist MBID, alone or
with a recording MBID as Picard writes them, and the next scan credits its performance to the
band. A log name linked to the band then reaches the file, and one linked to the singer no
longer does. Both scans do it: the full one and the watcher's task.

The log names are spelled unlike the files' artist, because a name also reaches every file of its
own spelling, whoever it is linked to.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import NamedTuple
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import DictRow, dict_row

from backend.config import get_settings
from backend.db.repositories.song_candidates import PgSongCandidateRepository
from backend.domain.enums import LogNameLinkOrigin
from backend.services.repository_factory import RepositoryFactory
from backend.tasks import huey_app
from backend.tasks.library_watcher_tasks import library_scan_files_task
from tests.fixtures.audio_builders import tag_flac, write_flac
from tests.integration.missing_file_seed import full_scan
from tests.matching_seed import seed_pg_link

pytestmark = pytest.mark.integration

type Conn = psycopg.Connection[DictRow]
type Scan = Callable[[Conn, Path], None]

SINGER = "0c000000-0000-4000-8000-0000000000a1"
BAND = "0c000000-0000-4000-8000-0000000000a2"
ELECTED = "0c000000-0000-4000-8000-0000000000f1"  # a recording MBID


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row) as connection:
        yield connection


@pytest.fixture(autouse=True)
def task_database(migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The watcher's own connections use the test database; what it hands off stays off the
    queue."""
    monkeypatch.setenv("DATABASE_URL", migrated_db)
    monkeypatch.setattr(huey_app.huey, "enqueue", lambda _task: None)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _watcher(conn: Conn, folder: Path) -> None:
    conn.commit()
    library_scan_files_task.call_local([str(folder)], uuid4().hex)


@pytest.fixture(params=[full_scan, _watcher], ids=["full_scan", "watcher"])
def scan(request: pytest.FixtureRequest) -> Scan:
    chosen: Scan = request.param
    return chosen


class Library(NamedTuple):
    untagged: Path
    singer_id: str
    band_id: str
    singer_name: UUID
    band_name: UUID


def _song(path: Path, level: int, title: str, artist_mbid: str | None = None) -> Path:
    """A FLAC by "Alice Cooper" with audio of its own."""
    write_flac(path, [(level, -level)])
    tags = {"artist": "Alice Cooper", "title": title}
    if artist_mbid is not None:
        tags["musicbrainz_artistid"] = artist_mbid
    tag_flac(path, tags)
    return path


def _artist_id(conn: Conn, mbid: str) -> str:
    row = conn.execute("SELECT id FROM artists WHERE mbid = %s", (mbid,)).fetchone()
    assert row is not None
    return str(row["id"])


def _log_name(conn: Conn, name: str, artist_id: str) -> UUID:
    """A log name linked by hand to one artist."""
    row = conn.execute(
        """INSERT INTO broadcast_artists (original_name, normalized_name, match_status)
           VALUES (%s, %s, 'manual_matched') RETURNING id""",
        (name.upper(), name),
    ).fetchone()
    assert row is not None
    name_id = UUID(str(row["id"]))
    seed_pg_link(conn, name_id, artist_id, origin=LogNameLinkOrigin.MANUAL)
    return name_id


def _library(conn: Conn, folder: Path, scan: Scan) -> Library:
    """The singer's tagged song, then an untagged one while the singer alone holds the name, so
    it is credited to the singer, then the band's tagged song."""
    _song(folder / "poison.flac", 100, "Poison", SINGER)
    scan(conn, folder)
    # As enrichment does: the name's one artist takes the files' MBID.
    RepositoryFactory(conn).artists.upsert_musicbrainz_artist(
        SINGER, "Alice Cooper", "Cooper, Alice", "alice cooper", "shock rock singer"
    )
    conn.commit()
    untagged = _song(folder / "elected.flac", 200, "Elected")
    scan(conn, folder)
    _song(folder / "schools_out.flac", 300, "School's Out", BAND)
    scan(conn, folder)
    singer_id, band_id = _artist_id(conn, SINGER), _artist_id(conn, BAND)
    library = Library(
        untagged,
        singer_id,
        band_id,
        _log_name(conn, "cooper, alice", singer_id),
        _log_name(conn, "the alice cooper group", band_id),
    )
    conn.commit()
    return library


def _credited(conn: Conn, path: Path) -> list[tuple[str | None, str | None]]:
    """(artist id, MBID) of each credit of the file's performance."""
    rows = conn.execute(
        """SELECT c.artist_id, c.mbid
             FROM library_files f JOIN performance_credits c ON c.performance_id = f.performance_id
            WHERE f.file_path = %s ORDER BY c.position""",
        (str(path),),
    ).fetchall()
    return [(r["artist_id"], r["mbid"]) for r in rows]


def _reaches(conn: Conn, name_id: UUID, path: Path) -> bool:
    found = PgSongCandidateRepository(conn).candidates_for(name_id)
    return str(path) in {candidate.file.file_path for candidate in found}


@pytest.mark.parametrize(
    "new_tags",
    [
        pytest.param({"musicbrainz_artistid": BAND}, id="artist_mbid"),
        pytest.param(
            {"musicbrainz_artistid": BAND, "musicbrainz_trackid": ELECTED},
            id="artist_and_recording_mbids",
        ),
    ],
)
def test_a_retagged_file_moves_to_the_act_its_tags_name(
    conn: Conn, tmp_path: Path, scan: Scan, new_tags: dict[str, str]
) -> None:
    folder = tmp_path / "library"
    library = _library(conn, folder, scan)
    assert _credited(conn, library.untagged) == [(library.singer_id, SINGER)]
    assert _reaches(conn, library.singer_name, library.untagged)
    assert not _reaches(conn, library.band_name, library.untagged)
    conn.commit()

    tag_flac(library.untagged, new_tags)
    scan(conn, folder)

    assert _credited(conn, library.untagged) == [(library.band_id, BAND)]
    assert _reaches(conn, library.band_name, library.untagged)
    assert not _reaches(conn, library.singer_name, library.untagged)
