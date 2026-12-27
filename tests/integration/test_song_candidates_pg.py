"""PgSongCandidateRepository, the one song-candidate rule's read (artist model phase 4.3 PR 2a,
SPEC S1, E2; C16, C31, M33; AUD-R040, AUD-R121): the cases in ``tests/song_candidate_cases.py``,
run here on PostgreSQL and in ``tests/fakes/test_song_candidates_fake.py`` on the fakes.

``test_merged_artist`` is E2's: a link to an artist merged into another reaches every member's
files and names the root. A second log name's link is its own (``ANOTHER_NAMES_LINK``, with
``test_the_second_name_reads_its_own_link``), and a name not on record reads nothing. Two more
cases are PostgreSQL's alone: the same-name part keeps its cap (``SONG_NAME_LOOKUP_LIMIT``,
ordered by id, as ``get_by_normalized_artist_name``) while the link part has none, and a credit
reaches through its performance's work.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import DictRow, dict_row

from backend.db.repositories.song_candidates import PgSongCandidateRepository
from backend.services import matching_constants
from tests.song_candidate_cases import (
    ANOTHER_NAMES_LINK,
    CANDIDATE_CASES,
    NAME,
    OTHER_NAME_EXPECTED,
    ArtistSpec,
    CandidateCase,
    GroupSpec,
    LinkSpec,
)
from tests.song_candidate_world_pg import CaseWorld, build_case_world

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row) as connection:
        yield connection


@pytest.mark.parametrize("case", list(CANDIDATE_CASES.values()), ids=list(CANDIDATE_CASES))
def test_candidates_for(conn: Conn, case: CandidateCase) -> None:
    world = build_case_world(conn, case)

    found = PgSongCandidateRepository(conn).candidates_for(world.name_id)

    assert {world.labels[c.file.id]: world.roots(c.link_groups) for c in found} == case.expected
    assert len(found) == len({c.file.id for c in found})


@pytest.mark.parametrize("case", list(CANDIDATE_CASES.values()), ids=list(CANDIDATE_CASES))
def test_linked_groups(conn: Conn, case: CandidateCase) -> None:
    world = build_case_world(conn, case)
    label_of = {artist_id: label for label, artist_id in world.artist_ids.items()}

    groups = PgSongCandidateRepository(conn).linked_groups(world.name_id)

    assert [GroupSpec(label_of[g.artist_id], label_of[g.root_id], g.mbids) for g in groups] == list(
        case.groups
    )


def test_merged_artist(conn: Conn) -> None:
    """E2: the name links to a member of a merge; its files and the root's are both reached,
    and each carries the root as its group."""
    world = build_case_world(
        conn, CANDIDATE_CASES["a_merged_artist_reaches_through_every_member_and_names_the_root"]
    )

    found = PgSongCandidateRepository(conn).candidates_for(world.name_id)

    assert {world.labels[c.file.id] for c in found} == {"by_root", "by_member"}
    assert {c.link_groups for c in found} == {frozenset({world.artist_ids["root"]})}


def test_the_second_name_reads_its_own_link(conn: Conn) -> None:
    """The other side of ANOTHER_NAMES_LINK: OTHER_NAME's read reaches its link's files, so
    their absence from NAME's read is the name filter's doing, not a missing seed."""
    world = build_case_world(conn, CANDIDATE_CASES[ANOTHER_NAMES_LINK])
    assert world.other_name_id is not None
    repository = PgSongCandidateRepository(conn)

    found = repository.candidates_for(world.other_name_id)

    assert {world.labels[c.file.id]: world.roots(c.link_groups) for c in found} == (
        OTHER_NAME_EXPECTED
    )
    assert [g.artist_id for g in repository.linked_groups(world.other_name_id)] == [
        world.artist_ids["smiths"]
    ]


@pytest.mark.parametrize("case", list(CANDIDATE_CASES.values()), ids=list(CANDIDATE_CASES))
def test_an_unknown_name_has_no_candidates(conn: Conn, case: CandidateCase) -> None:
    """Guard (holds under a stub that reads nothing): a name that is not on record reads
    nothing, whatever links and files exist."""
    build_case_world(conn, case)
    repository = PgSongCandidateRepository(conn)

    assert repository.candidates_for(uuid4()) == []
    assert repository.linked_groups(uuid4()) == []


@pytest.mark.slow
def test_the_same_name_part_keeps_its_cap_and_the_link_part_has_none(conn: Conn) -> None:
    """C16's bound stays on the same-name part: one more same-name file than
    ``SONG_NAME_LOOKUP_LIMIT``, and the read keeps the first files by id, as
    ``get_by_normalized_artist_name`` does. The link part is uncapped: as many files again,
    under another spelling and tagged with the linked MBID, are all candidates."""
    limit = matching_constants.SONG_NAME_LOOKUP_LIMIT
    world = CaseWorld(conn)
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
