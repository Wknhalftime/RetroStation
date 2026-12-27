"""PgSongCandidateRepository, the one song-candidate rule's read (artist model phase 4.3 PR 2a,
SPEC S1, E2; C16, C31, M33; AUD-R040, AUD-R121): the cases in ``tests/song_candidate_cases.py``,
run here on PostgreSQL and in ``tests/fakes/test_song_candidates_fake.py`` on the fakes.

``test_merged_artist`` is E2's: a link to an artist merged into another reaches every member's
files and names the root. Two more cases are PostgreSQL's alone: the same-name part keeps its
cap (``SONG_NAME_LOOKUP_LIMIT``, ordered by id, as ``get_by_normalized_artist_name``) while the
link part has none, and a credit reaches through its performance's work.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import DictRow, dict_row

from backend.db.repositories.library_files import PgLibraryFileRepository
from backend.db.repositories.song_candidates import PgSongCandidateRepository
from backend.domain.enums import LogNameLinkOrigin, LogNameLinkState
from backend.domain.library import AudioMetadata, LibraryFile
from backend.services import matching_constants
from tests.matching_seed import seed_pg_link
from tests.song_candidate_cases import (
    CANDIDATE_CASES,
    NAME,
    ArtistSpec,
    CandidateCase,
    FileSpec,
    LinkSpec,
    MergeSpec,
)

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row) as connection:
        yield connection


class _World:
    def __init__(self, conn: Conn) -> None:
        self.conn = conn
        self.files = PgLibraryFileRepository(conn)
        self.artist_ids: dict[str, str] = {}
        self.mbids: dict[str, str | None] = {}
        self.labels: dict[UUID, str] = {}
        row = conn.execute(
            """INSERT INTO broadcast_artists (original_name, normalized_name, match_status)
               VALUES (%s, %s, 'auto_matched') RETURNING id""",
            (NAME.upper(), NAME),
        ).fetchone()
        assert row is not None
        self.name_id = UUID(str(row["id"]))
        self.works: set[str] = set()

    def artist(self, label: str, spec: ArtistSpec) -> None:
        artist_id = f"artist-{label}-{uuid4().hex[:6]}"
        self.conn.execute(
            """INSERT INTO artists (id, name, sort_name, normalized_name, mbid)
               VALUES (%s, %s, %s, %s, %s)""",
            (artist_id, label, label, label, spec.mbid),
        )
        self.artist_ids[label] = artist_id
        self.mbids[label] = spec.mbid

    def link(self, n: int, link: LinkSpec) -> None:
        seed_pg_link(
            self.conn,
            self.name_id,
            self.artist_ids[link.artist],
            origin=LogNameLinkOrigin.AUTOMATIC,
            state=LogNameLinkState(link.state),
            strength=100 - n,
        )

    def merge(self, merge: MergeSpec) -> None:
        self.conn.execute(
            "INSERT INTO artist_merges (artist_id, primary_id) VALUES (%s, %s)",
            (self.artist_ids[merge.artist], self.artist_ids[merge.primary]),
        )

    def work(self, work_id: str) -> None:
        if work_id not in self.works:
            self.conn.execute("INSERT INTO works (id, title) VALUES (%s, 'lovesong')", (work_id,))
            self.works.add(work_id)

    def credit(self, work_id: str, artist: str | None, mbid: str | None) -> None:
        self.work(work_id)
        row = self.conn.execute(
            """INSERT INTO performances (work_id, version_type, length_ms)
               VALUES (%s, 'original', 200000) RETURNING id""",
            (work_id,),
        ).fetchone()
        assert row is not None
        artist_id = None if artist is None else self.artist_ids[artist]
        self.conn.execute(
            """INSERT INTO performance_credits
                   (performance_id, position, artist_id, mbid, credited_name, role)
               VALUES (%s, 0, %s, %s, 'credited', 'main')""",
            (row["id"], artist_id, mbid if artist is None else self.mbids[artist]),
        )

    def file(self, label: str, spec: FileSpec) -> UUID:
        if spec.work is not None:
            self.work(spec.work)
        path = f"D:/music/{label}-{uuid4().hex[:6]}.flac"
        file = self.files.upsert(
            LibraryFile(
                id=uuid4(),
                file_path=path,
                format="flac",
                work_id=spec.work,
                audio=AudioMetadata(
                    artist_name=spec.artist_name,
                    normalized_artist_name=spec.artist_name,
                    artist_mbid=spec.artist_mbid,
                    album_artist_mbid=spec.album_artist_mbid,
                    track_title="lovesong",
                    normalized_title="lovesong",
                ),
            )
        )
        if spec.missing:
            self.files.mark_missing(path)
        self.labels[file.id] = label
        return file.id

    def roots(self, groups: frozenset[str]) -> frozenset[str]:
        by_id = {artist_id: label for label, artist_id in self.artist_ids.items()}
        return frozenset(by_id[group] for group in groups)


def _world(conn: Conn, case: CandidateCase) -> _World:
    world = _World(conn)
    for label, spec in case.artists.items():
        world.artist(label, spec)
    for n, link in enumerate(case.links):
        world.link(n, link)
    for merge in case.merges:
        world.merge(merge)
    for credit in case.credits:
        world.credit(credit.work, credit.artist, credit.mbid)
    for label, file in case.files.items():
        world.file(label, file)
    return world


@pytest.mark.parametrize("case", list(CANDIDATE_CASES.values()), ids=list(CANDIDATE_CASES))
def test_candidates_for(conn: Conn, case: CandidateCase) -> None:
    world = _world(conn, case)

    found = PgSongCandidateRepository(conn).candidates_for(world.name_id)

    assert {world.labels[c.file.id]: world.roots(c.link_groups) for c in found} == case.expected
    assert len(found) == len({c.file.id for c in found})


def test_merged_artist(conn: Conn) -> None:
    """E2: the name links to a member of a merge; its files and the root's are both reached,
    and each carries the root as its group."""
    world = _world(
        conn, CANDIDATE_CASES["a_merged_artist_reaches_through_every_member_and_names_the_root"]
    )

    found = PgSongCandidateRepository(conn).candidates_for(world.name_id)

    assert {world.labels[c.file.id] for c in found} == {"by_root", "by_member"}
    assert {c.link_groups for c in found} == {frozenset({world.artist_ids["root"]})}


@pytest.mark.slow
def test_the_same_name_part_keeps_its_cap_and_the_link_part_has_none(conn: Conn) -> None:
    """C16's bound stays on the same-name part: one more same-name file than
    ``SONG_NAME_LOOKUP_LIMIT``, and the read keeps the first files by id, as
    ``get_by_normalized_artist_name`` does. The link part is uncapped: as many files again,
    under another spelling and tagged with the linked MBID, are all candidates."""
    limit = matching_constants.SONG_NAME_LOOKUP_LIMIT
    world = _World(conn)
    world.artist("cure", ArtistSpec("mb-cure"))
    world.link(0, LinkSpec("cure"))
    for artist_name, mbid in ((NAME, None), ("cure, the", "mb-cure")):
        conn.execute(
            """INSERT INTO library_files
                   (file_path, file_status, format, artist_name, normalized_artist_name,
                    artist_mbid, track_title, normalized_title, duration_ms)
               SELECT 'D:/bulk/' || %s || '/' || n || '.flac', 'present', 'flac', %s, %s, %s,
                      'lovesong', 'lovesong', 200000
                 FROM generate_series(1, %s) AS n""",
            (artist_name, artist_name, artist_name, mbid, limit + 1),
        )
    same_name = [
        UUID(str(row["id"]))
        for row in conn.execute(
            "SELECT id FROM library_files WHERE normalized_artist_name = %s ORDER BY id", (NAME,)
        ).fetchall()
    ]

    found = PgSongCandidateRepository(conn).candidates_for(world.name_id)

    by_name = [c.file.id for c in found if c.file.audio.normalized_artist_name == NAME]
    by_link = [c for c in found if c.file.audio.normalized_artist_name == "cure, the"]
    assert sorted(by_name, key=str) == sorted(same_name[:limit], key=str)
    assert len(by_link) == limit + 1
    assert all(c.link_groups == frozenset({world.artist_ids["cure"]}) for c in by_link)
