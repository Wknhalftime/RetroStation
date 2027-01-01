"""The shared artist names' port: the fake against PostgreSQL (phase 5 PR 4, S10 to S12).

``names`` is each name ``library_suggestions`` holds a row for, once, kept separate or not, with the
artists it has today; what is still to decide is the service's to say. ``duplicates`` is each artist
the linker recorded as one that no merge names, with the other artists that hold its name.
``plays_by_name`` is the plays of each log name with an active link to each artist, so the caller
can count a name linked to two of them once. ``set_kept`` moves every row of the name its id is one
of, can be repeated, and answers whether there is such a row. The adapter commits nothing.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import DictRow, dict_row

from backend.db.repositories.artist_decisions import PgArtistDecisionRepository
from backend.domain.artist_decisions import DecisionArtist, LinkerDuplicate, SharedArtistName
from backend.domain.enums import SuggestionReason
from backend.repositories.artist_decisions import ArtistDecisionRepository
from tests.fakes.artist_decisions import FakeArtistDecisionRepository
from tests.routers import artist_decisions_seed as seed

pytestmark = pytest.mark.integration

BAND_MBID = "0d000000-0000-4000-8000-0000000000a1"
SINGER_MBID = "0d000000-0000-4000-8000-0000000000a2"


class Library:
    """One shared name, one with both reasons, and a duplicate; the same on either side."""

    def __init__(self, conn: psycopg.Connection[DictRow]) -> None:
        self.band = seed.seed_artist(conn, "Alice Cooper", BAND_MBID, disambiguation="the band")
        self.singer = seed.seed_artist(conn, "Alice Cooper", SINGER_MBID)
        seed.seed_files(conn, self.band, "Alice Cooper", 2)
        seed.seed_files(conn, self.singer, "Alice Cooper")
        seed.seed_shared_name(conn, "alice cooper", BAND_MBID, SINGER_MBID)
        self.prince = seed.seed_artist(conn, "Prince", duplicate=True)
        self.alice_name = seed.seed_played_name(conn, "ALICE COOPER", 3)
        seed.seed_link(conn, self.alice_name, self.band)
        seed.seed_link(conn, self.alice_name, self.singer)
        row = conn.execute("SELECT id FROM library_suggestions").fetchone()
        assert row is not None
        self.row_id: UUID = row["id"]

    def name(self, *, kept: bool) -> SharedArtistName:
        return SharedArtistName(
            id=self.row_id,
            name="Alice Cooper",
            reason=SuggestionReason.SHARED_NAME,
            kept=kept,
            artists=(
                DecisionArtist(
                    id=self.band,
                    name="Alice Cooper",
                    disambiguation="the band",
                    mbid=BAND_MBID,
                    files=2,
                    root_id=self.band,
                ),
                DecisionArtist(
                    id=self.singer,
                    name="Alice Cooper",
                    disambiguation=None,
                    mbid=SINGER_MBID,
                    files=1,
                    root_id=self.singer,
                ),
            ),
        )

    def duplicate(self) -> LinkerDuplicate:
        return LinkerDuplicate(
            artist=DecisionArtist(
                id=self.prince,
                name="Prince",
                disambiguation=None,
                mbid=None,
                files=0,
                root_id=self.prince,
            ),
            same_name=(),
        )


@pytest.fixture
def conn(migrated_db: str) -> Iterator[psycopg.Connection[DictRow]]:
    with psycopg.connect(migrated_db, row_factory=dict_row) as connection:
        yield connection
        connection.rollback()


@pytest.fixture
def library(conn: psycopg.Connection[DictRow]) -> Library:
    return Library(conn)


@pytest.fixture(params=["fake", "pg"])
def repo(
    request: pytest.FixtureRequest, conn: psycopg.Connection[DictRow], library: Library
) -> ArtistDecisionRepository:
    if request.param == "pg":
        return PgArtistDecisionRepository(conn)
    return FakeArtistDecisionRepository(
        names=[library.name(kept=False)],
        duplicates=[library.duplicate()],
        plays={
            library.band: {library.alice_name: 3},
            library.singer: {library.alice_name: 3},
        },
    )


def test_the_fake_is_a_whole_port() -> None:
    assert isinstance(FakeArtistDecisionRepository(), ArtistDecisionRepository)


def test_a_name_has_its_artists_most_files_first(
    repo: ArtistDecisionRepository, library: Library
) -> None:
    assert list(repo.names()) == [library.name(kept=False)]


def test_a_duplicate_comes_with_the_holders_of_its_name(
    repo: ArtistDecisionRepository, library: Library
) -> None:
    assert list(repo.duplicates()) == [library.duplicate()]


def test_plays_are_by_log_name_for_each_artist_asked_for(
    repo: ArtistDecisionRepository, library: Library
) -> None:
    plays = repo.plays_by_name([library.band, library.prince])

    assert {artist: dict(names) for artist, names in plays.items() if names} == {
        library.band: {library.alice_name: 3}
    }
    assert not any(repo.plays_by_name([]).values())


def test_a_name_is_kept_and_put_back_and_either_can_be_repeated(
    repo: ArtistDecisionRepository, library: Library
) -> None:
    assert repo.set_kept(library.row_id, True) is True
    assert repo.set_kept(library.row_id, True) is True
    assert list(repo.names()) == [library.name(kept=True)]

    assert repo.set_kept(library.row_id, False) is True
    assert repo.set_kept(library.row_id, False) is True
    assert list(repo.names()) == [library.name(kept=False)]


def test_an_unknown_row_changes_nothing(repo: ArtistDecisionRepository, library: Library) -> None:
    assert repo.set_kept(uuid4(), True) is False
    assert list(repo.names()) == [library.name(kept=False)]


def test_the_adapter_commits_nothing(conn: psycopg.Connection[DictRow], library: Library) -> None:
    conn.commit()
    PgArtistDecisionRepository(conn).set_kept(library.row_id, True)
    conn.rollback()

    assert list(PgArtistDecisionRepository(conn).names()) == [library.name(kept=False)]
