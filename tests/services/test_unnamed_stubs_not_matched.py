"""An unnamed stub artist is not a matching candidate (artist model phase 1a, SPEC S15; S3).

``ArtistCatalogRepository.list_all()`` leaves out every artist whose name still equals its MBID
(an unnamed stub), on PostgreSQL and in the fake alike; local artists (no MBID) and named
MusicBrainz artists stay. It fed the old matcher's candidates until phase 4.3 retired that
matcher (SPEC S8), and its case of a log name spelled like a stub's MBID went with it. The
linker, now the artist stage, reads its candidates through the evidence port, which leaves
an unnamed stub out of a name's exact candidates; that case is now
tests/integration/test_linker_always_on_pg.py::
test_an_unnamed_stub_is_no_candidate_for_a_name_spelled_like_its_mbid, on PostgreSQL
through the real task (the fake evidence port knows no stubs).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.db.repositories.artists import PgArtistRepository
from backend.repositories.artist_catalog import ArtistCatalogRepository
from tests.fakes.artists import FakeArtistRepository

METALLICA = "65f4f0c5-ef9e-490c-aee3-909e7ae6b2ab"
UNNAMED = "00000000-0000-4000-8000-0000000000aa"
NAMED_STUB = "00000000-0000-4000-8000-0000000000bb"


def _three_artists(catalog: ArtistCatalogRepository) -> tuple[str, str, str, str]:
    """A local artist, a named MusicBrainz artist, an unnamed stub, a stub since named."""
    local = catalog.upsert_local_artist("Van Halen", "van halen")
    named = catalog.upsert_musicbrainz_artist(
        mbid=METALLICA, name="Metallica", sort_name="Metallica", normalized_name="metallica"
    )
    unnamed = catalog.create_stub(UNNAMED)
    was_stub = catalog.create_stub(NAMED_STUB)
    return local, named, unnamed.id, was_stub.id


def _assert_unnamed_stubs_left_out(
    catalog: ArtistCatalogRepository, name_stub: Callable[[str], None]
) -> None:
    local, named, unnamed, was_stub = _three_artists(catalog)
    name_stub(was_stub)

    listed = {artist.id for artist in catalog.list_all()}

    assert listed == {local, named, was_stub}
    assert unnamed not in listed
    stub = catalog.get_by_id(unnamed)
    assert stub is not None and (stub.name, stub.mbid) == (UNNAMED, UNNAMED)


def test_the_fake_leaves_unnamed_stubs_out() -> None:
    catalog = FakeArtistRepository()

    def name_stub(artist_id: str) -> None:
        artist = catalog.get_by_id(artist_id)
        assert artist is not None
        artist.name = artist.sort_name = "Ozzy Osbourne"

    _assert_unnamed_stubs_left_out(catalog, name_stub)


@pytest.fixture
def pg_conn(migrated_db: str) -> Iterator[psycopg.Connection[Any]]:
    with psycopg.connect(migrated_db, row_factory=dict_row) as conn:
        yield conn


@pytest.mark.integration
def test_postgres_leaves_unnamed_stubs_out(pg_conn: psycopg.Connection[Any]) -> None:
    def name_stub(artist_id: str) -> None:
        pg_conn.execute(
            "UPDATE artists SET name = 'Ozzy Osbourne', sort_name = 'Osbourne, Ozzy' WHERE id = %s",
            (artist_id,),
        )

    _assert_unnamed_stubs_left_out(PgArtistRepository(pg_conn), name_stub)
