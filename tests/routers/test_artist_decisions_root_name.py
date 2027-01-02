"""A shared name's artists say whom they are merged into, by name (artist model phase 5 PR 4,
AUD-R134), on PostgreSQL.

``root_name`` is the name of the main artist an artist is merged into, which may not be on the row:
the page says it on the artist's line, and in the confirm before a Merge that moves that main
artist. It is null for an artist merged into none, and while the main artist has no name of its own,
never its MBID (AUD-R127).
"""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from tests.routers.artist_decisions_seed import (
    seed_artist,
    seed_files,
    seed_shared_name,
    seed_stub,
)

pytestmark = pytest.mark.integration

type Conn = psycopg.Connection[DictRow]

BAND = "0d000000-0000-4000-8000-0000000000a1"
SINGER = "0d000000-0000-4000-8000-0000000000a2"


def _two_acts(conn: Conn) -> tuple[str, str]:
    band = seed_artist(conn, "Alice Cooper", BAND)
    singer = seed_artist(conn, "Alice Cooper", SINGER)
    seed_files(conn, band, "Alice Cooper", 2)
    seed_files(conn, singer, "Alice Cooper")
    seed_shared_name(conn, "alice cooper", BAND, SINGER)
    return band, singer


def _merge(client: TestClient, artist_id: str, primary_id: str) -> None:
    response = client.post(
        f"/api/v1/library/artists/{artist_id}/merge", json={"primary_id": primary_id}
    )
    assert response.status_code == 204, response.text


def _root_names(client: TestClient) -> dict[str, Any]:
    response = client.get("/api/v1/library/artist-decisions")
    assert response.status_code == 200, response.text
    (row,) = response.json()["open"]
    return {artist["id"]: artist["root_name"] for artist in row["artists"]}


def test_an_artist_names_the_main_artist_at_the_end_of_its_merges(
    client: TestClient, db_conn: Conn
) -> None:
    band, singer = _two_acts(db_conn)
    between = seed_artist(db_conn, "Vincent Furnier")
    main = seed_artist(db_conn, "Alice Cooper Group")
    db_conn.commit()
    _merge(client, singer, between)
    _merge(client, between, main)

    assert _root_names(client) == {band: None, singer: "Alice Cooper Group"}


def test_a_main_artist_with_no_name_yet_has_none(client: TestClient, db_conn: Conn) -> None:
    band, singer = _two_acts(db_conn)
    stub, _mbid = seed_stub(db_conn)
    db_conn.commit()
    _merge(client, singer, stub)

    assert _root_names(client) == {band: None, singer: None}
