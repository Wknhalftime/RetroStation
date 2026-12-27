"""``tests/song_candidate_cases.py``'s cases seeded on PostgreSQL (artist model phase 4.3 PR 2a,
SPEC S1; AUD-R121): the log name (``NAME``, auto_matched), the catalog artists, the name's links,
merges, credits and files, and, for a case with ``other_links``, a second log name
(``OTHER_NAME``, auto_matched) holding them. Used by the candidate read's tests and the queue's
mask test.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import psycopg
from psycopg.rows import DictRow

from backend.db.repositories.library_files import PgLibraryFileRepository
from backend.domain.enums import LogNameLinkOrigin, LogNameLinkState
from backend.domain.library import AudioMetadata, LibraryFile
from tests.matching_seed import seed_pg_link
from tests.song_candidate_cases import (
    NAME,
    OTHER_NAME,
    ArtistSpec,
    CandidateCase,
    FileSpec,
    LinkSpec,
    MergeSpec,
)

type Conn = psycopg.Connection[DictRow]


class CaseWorld:
    def __init__(self, conn: Conn) -> None:
        self.conn = conn
        self.files = PgLibraryFileRepository(conn)
        self.artist_ids: dict[str, str] = {}
        self.mbids: dict[str, str | None] = {}
        self.labels: dict[UUID, str] = {}
        self.name_id = self._name(NAME)
        self.other_name_id: UUID | None = None
        self.works: set[str] = set()

    def _name(self, normalized: str) -> UUID:
        row = self.conn.execute(
            """INSERT INTO broadcast_artists (original_name, normalized_name, match_status)
               VALUES (%s, %s, 'auto_matched') RETURNING id""",
            (normalized.upper(), normalized),
        ).fetchone()
        assert row is not None
        return UUID(str(row["id"]))

    def other_name(self) -> UUID:
        """The second log name (OTHER_NAME, auto_matched), seeded on first use."""
        if self.other_name_id is None:
            self.other_name_id = self._name(OTHER_NAME)
        return self.other_name_id

    def artist(self, label: str, spec: ArtistSpec) -> None:
        artist_id = f"artist-{label}-{uuid4().hex[:6]}"
        self.conn.execute(
            """INSERT INTO artists (id, name, sort_name, normalized_name, mbid)
               VALUES (%s, %s, %s, %s, %s)""",
            (artist_id, label, label, label, spec.mbid),
        )
        self.artist_ids[label] = artist_id
        self.mbids[label] = spec.mbid

    def link(self, n: int, link: LinkSpec, *, name_id: UUID | None = None) -> None:
        """*link*, the case's n-th, held by NAME, or by *name_id* when given. With no
        ``created_at`` it is stamped at seed time."""
        seed_pg_link(
            self.conn,
            self.name_id if name_id is None else name_id,
            self.artist_ids[link.artist],
            origin=LogNameLinkOrigin(link.origin),
            state=LogNameLinkState(link.state),
            strength=link.strength_at(n),
            created_at=link.created_at,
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
        """A performance of *work_id* crediting *artist* by id, with its MBID unless *mbid* is
        given, or only *mbid* (no artist id)."""
        if mbid is None and artist is not None:
            mbid = self.mbids[artist]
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
            (row["id"], artist_id, mbid),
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


def build_case_world(conn: Conn, case: CandidateCase) -> CaseWorld:
    """The case seeded on PostgreSQL: its artists, links, merges, credits and files."""
    world = CaseWorld(conn)
    for label, spec in case.artists.items():
        world.artist(label, spec)
    for n, link in enumerate(case.links):
        world.link(n, link)
    for n, link in enumerate(case.other_links):
        world.link(n, link, name_id=world.other_name())
    for merge in case.merges:
        world.merge(merge)
    for credit in case.credits:
        world.credit(credit.work, credit.artist, credit.mbid)
    for label, file in case.files.items():
        world.file(label, file)
    return world
