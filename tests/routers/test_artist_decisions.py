"""Shared artist names, listed and kept separate (artist model phase 5 PR 4, SPEC S10 to S12, E8,
E9; AUD-R134, AUD-R135), on PostgreSQL.

``GET /api/v1/library/artist-decisions`` answers ``{"open": [row, ...], "kept": [row, ...]}``. A
row::

    {"id", "name", "reason", "plays",
     "artists": [{"id", "name", "disambiguation", "mbid", "files", "root_id"}, ...]}

- A name is one row, whatever ``library_suggestions`` holds for it. Its ``name`` is the shortest
  spelling its files carry, so "Slash" and not "Slash feat. Iggy Pop".
- Its artists are worked out on each read: those whose MBID is on a present file under the name,
  and the name-only artist when a present file is credited to it. Never the stored candidates,
  which go stale, and never by the artist's name: The Hippies From Hell is under "def leppard".
  ``root_id`` is the main artist of the artist's merge group, itself when it isn't merged.
- It is open while its artists are in two or more merge groups, so a Merge or Unmerge made anywhere
  counts and nothing writes the row. A name kept separate is listed under ``kept`` instead, however
  its artists change (E8).
- ``plays`` are the plays of the log names with an active link to any of its artists, each once.
- An artist MusicBrainz hasn't named yet answers ``name: null``, never its MBID (S1).
- An artist the linker recorded as a duplicate is a row of its own, ``reason: "duplicate"`` and
  ``id: null``, as it can't be kept separate: with the artists that hold its name, until it is
  merged, and only while no other row, open or kept, has it (S12).

``GET .../count`` answers ``{"total"}``: the open rows, which ``listed`` checks on every read here.
``PUT`` and ``DELETE .../{id}/keep-separate`` answer 204, a repeat too, and 404 for an unknown id.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from backend.services.repository_factory import RepositoryFactory
from backend.tasks.artist_identity_tasks import sweep_artist_identities
from tests.routers.artist_decisions_seed import (
    seed_artist,
    seed_different_acts,
    seed_files,
    seed_link,
    seed_played_name,
    seed_shared_name,
    seed_stub,
)

pytestmark = pytest.mark.integration

type Conn = psycopg.Connection[DictRow]
type Row = dict[str, Any]

DECISIONS = "/api/v1/library/artist-decisions"
ARTISTS = "/api/v1/library/artists"
BAND = "0d000000-0000-4000-8000-0000000000a1"
SINGER = "0d000000-0000-4000-8000-0000000000a2"
TRIBUTE = "0d000000-0000-4000-8000-0000000000a3"
LEPPARD = "0d000000-0000-4000-8000-0000000000b1"
HIPPIES = "0d000000-0000-4000-8000-0000000000b2"
ALICE = "alice cooper"


# --- calls ------------------------------------------------------------------------------------


def listed(client: TestClient) -> tuple[list[Row], list[Row]]:
    """The open and the kept rows. In every state, the count is the number of open rows."""
    response = client.get(DECISIONS)
    assert response.status_code == 200, response.text
    body = response.json()
    count = client.get(f"{DECISIONS}/count")
    assert count.status_code == 200, count.text
    assert count.json()["total"] == len(body["open"])
    return body["open"], body["kept"]


def only(rows: list[Row]) -> Row:
    assert len(rows) == 1, rows
    return rows[0]


def ids(row: Row) -> set[str]:
    return {artist["id"] for artist in row["artists"]}


def roots(row: Row) -> dict[str, str]:
    return {artist["id"]: artist["root_id"] for artist in row["artists"]}


def files(row: Row) -> dict[str, int]:
    return {artist["id"]: artist["files"] for artist in row["artists"]}


def keep(client: TestClient, row: Row) -> None:
    response = client.put(f"{DECISIONS}/{row['id']}/keep-separate")
    assert response.status_code == 204, response.text


def undo(client: TestClient, row: Row) -> None:
    response = client.delete(f"{DECISIONS}/{row['id']}/keep-separate")
    assert response.status_code == 204, response.text


def merge(client: TestClient, artist_id: str, primary_id: str) -> None:
    """Merge on the artist page: today's route, which knows nothing of these rows."""
    response = client.post(f"{ARTISTS}/{artist_id}/merge", json={"primary_id": primary_id})
    assert response.status_code == 204, response.text


def unmerge(client: TestClient, artist_id: str) -> None:
    response = client.delete(f"{ARTISTS}/{artist_id}/merge")
    assert response.status_code == 204, response.text


def alice_coopers(conn: Conn) -> tuple[str, str]:
    """The band (2 files) and the singer (1), who share one name. Their ids."""
    band = seed_artist(conn, "Alice Cooper", BAND, disambiguation="the band")
    singer = seed_artist(conn, "Alice Cooper", SINGER)
    seed_files(conn, band, "Alice Cooper", 2)
    seed_files(conn, singer, "Alice Cooper")
    seed_shared_name(conn, ALICE, BAND, SINGER)
    conn.commit()
    return band, singer


# --- the open rows (S10) ------------------------------------------------------------------------


def test_nothing_shared_lists_nothing(client: TestClient) -> None:
    assert listed(client) == ([], [])


def test_one_row_per_shared_name_most_played_first(client: TestClient, db_conn: Conn) -> None:
    band, singer = alice_coopers(db_conn)
    leppard = seed_artist(db_conn, "Def Leppard", LEPPARD)
    hippies = seed_artist(db_conn, "The Hippies From Hell", HIPPIES)
    seed_files(db_conn, leppard, "Def Leppard", 3)
    seed_files(db_conn, hippies, "Def Leppard")
    seed_shared_name(db_conn, "def leppard", LEPPARD, HIPPIES)
    seed_link(db_conn, seed_played_name(db_conn, "ALICE COOPER", 2), singer)
    seed_link(db_conn, seed_played_name(db_conn, "DEF LEPPARD", 5), leppard)
    db_conn.commit()

    rows, kept = listed(client)

    assert kept == []
    assert [(r["name"], r["reason"], r["plays"]) for r in rows] == [
        ("Def Leppard", "shared_name", 5),
        ("Alice Cooper", "shared_name", 2),
    ]
    assert [(a["id"], a["name"], a["files"]) for a in rows[0]["artists"]] == [
        (leppard, "Def Leppard", 3),
        (hippies, "The Hippies From Hell", 1),
    ]
    assert [(a["id"], a["mbid"], a["disambiguation"], a["files"]) for a in rows[1]["artists"]] == [
        (band, BAND, "the band", 2),
        (singer, SINGER, None, 1),
    ]
    assert roots(rows[1]) == {band: band, singer: singer}


def test_an_untagged_file_adds_the_name_only_artist(client: TestClient, db_conn: Conn) -> None:
    band, singer = alice_coopers(db_conn)
    local = seed_artist(db_conn, "Alice Cooper")
    db_conn.commit()
    assert ids(only(listed(client)[0])) == {band, singer}  # no file is credited to it

    seed_files(db_conn, local, "Alice Cooper", 4)
    db_conn.commit()

    row = only(listed(client)[0])
    assert files(row) == {band: 2, singer: 1, local: 4}
    assert [a["mbid"] for a in row["artists"]] == [None, BAND, SINGER]  # most files first


def test_a_missing_file_counts_for_nobody(client: TestClient, db_conn: Conn) -> None:
    band, singer = alice_coopers(db_conn)
    tribute = seed_artist(db_conn, "Alice Cooper", TRIBUTE)
    local = seed_artist(db_conn, "Alice Cooper")
    for gone in (band, tribute, local):
        seed_files(db_conn, gone, "Alice Cooper", missing=True)
    db_conn.commit()

    assert files(only(listed(client)[0])) == {band: 2, singer: 1}

    db_conn.execute(
        "UPDATE library_files SET file_status = 'missing', missing_since = now()"
        " WHERE artist_mbid = %s",
        (SINGER,),
    )
    db_conn.commit()

    assert listed(client) == ([], [])


def test_the_stored_candidates_are_not_read(client: TestClient, db_conn: Conn) -> None:
    """The row still names the singer, whose file was retagged since, and not the tribute."""
    band, singer = alice_coopers(db_conn)
    tribute = seed_artist(db_conn, "Alice Cooper", TRIBUTE)
    seed_files(db_conn, tribute, "Alice Cooper")
    db_conn.execute(
        "UPDATE library_files SET artist_mbid = %s WHERE artist_mbid = %s", (BAND, SINGER)
    )
    db_conn.commit()

    row = only(listed(client)[0])

    assert ids(row) == {band, tribute}
    assert singer not in ids(row)


def test_the_name_is_its_shortest_spelling(client: TestClient, db_conn: Conn) -> None:
    conspirators = seed_artist(db_conn, "Slash feat. Myles Kennedy", BAND)
    slash = seed_artist(db_conn, "Slash", SINGER)
    seed_files(db_conn, conspirators, "Slash feat. Myles Kennedy", 3, normalized="slash")
    seed_files(db_conn, slash, "Slash")
    seed_shared_name(db_conn, "slash", BAND, SINGER)
    db_conn.commit()

    assert only(listed(client)[0])["name"] == "Slash"


def test_an_artist_with_no_name_yet_is_not_named_by_its_mbid(
    client: TestClient, db_conn: Conn
) -> None:
    band = seed_artist(db_conn, "Alice Cooper", BAND)
    stub, mbid = seed_stub(db_conn)
    seed_files(db_conn, band, "Alice Cooper", 2)
    seed_files(db_conn, stub, "Alice Cooper")
    seed_shared_name(db_conn, ALICE, BAND, mbid)
    db_conn.commit()

    artists = only(listed(client)[0])["artists"]

    assert [(a["id"], a["name"], a["mbid"]) for a in artists] == [
        (band, "Alice Cooper", BAND),
        (stub, None, mbid),
    ]


def test_each_play_counts_once(client: TestClient, db_conn: Conn) -> None:
    """Two links of one log name are one name's plays; a link that isn't active brings none."""
    band, singer = alice_coopers(db_conn)
    both = seed_played_name(db_conn, "ALICE COOPER", 5)
    seed_link(db_conn, both, band)
    seed_link(db_conn, both, singer)
    seed_link(db_conn, seed_played_name(db_conn, "COOPER, ALICE", 3), singer)
    seed_link(db_conn, seed_played_name(db_conn, "VINCENT FURNIER", 11), singer, "suggested")
    seed_link(db_conn, seed_played_name(db_conn, "ALICE IN CHAINS", 13), band, "rejected")
    db_conn.commit()

    assert only(listed(client)[0])["plays"] == 8


# --- merged and unmerged (S10) --------------------------------------------------------------------


def test_a_merge_takes_the_row_off_and_unmerge_brings_it_back(
    client: TestClient, db_conn: Conn
) -> None:
    band, singer = alice_coopers(db_conn)

    merge(client, singer, band)
    assert listed(client) == ([], [])

    unmerge(client, singer)
    assert ids(only(listed(client)[0])) == {band, singer}


def test_the_row_stays_until_all_its_artists_are_one_group(
    client: TestClient, db_conn: Conn
) -> None:
    """Merged through an artist the row doesn't hold: each answers its group's main artist."""
    band, singer = alice_coopers(db_conn)
    tribute = seed_artist(db_conn, "Alice Cooper", TRIBUTE)
    seed_files(db_conn, tribute, "Alice Cooper")
    solo = seed_artist(db_conn, "Vincent Furnier")
    db_conn.commit()

    merge(client, singer, solo)
    merge(client, tribute, singer)  # into a merged artist: both end at solo

    row = only(listed(client)[0])
    assert roots(row) == {band: band, singer: solo, tribute: solo}

    merge(client, solo, band)
    assert listed(client) == ([], [])


def test_row_returns_after_new_artist(client: TestClient, db_conn: Conn) -> None:
    """E9: a new untagged file's name-only artist is outside the merge."""
    band, singer = alice_coopers(db_conn)
    merge(client, singer, band)
    assert listed(client) == ([], [])

    local = seed_artist(db_conn, "Alice Cooper")
    seed_files(db_conn, local, "Alice Cooper")
    db_conn.commit()

    assert roots(only(listed(client)[0])) == {band: band, singer: band, local: local}


# --- kept separate (S10, S11, E8) -----------------------------------------------------------------


def test_keep_separate_remembered(client: TestClient, db_conn: Conn) -> None:
    """It leaves the open rows; a third MBID and the scan's sweep don't bring it back (E8)."""
    band, singer = alice_coopers(db_conn)
    row = only(listed(client)[0])

    keep(client, row)

    rows, kept = listed(client)
    assert rows == []
    assert only(kept) == row

    db_conn.execute(
        """INSERT INTO library_files (id, file_path, file_status, artist_name,
                                      normalized_artist_name, artist_mbid, track_title, format)
           VALUES (%s, 'D:/music/tribute.flac', 'present', 'Alice Cooper', %s, %s, 'Poison',
                   'flac')""",
        (uuid4(), ALICE, TRIBUTE),
    )
    db_conn.commit()
    sweep = sweep_artist_identities(db_conn, RepositoryFactory(db_conn))
    assert sweep is not None
    assert sweep.rows_written == 1  # the scan did see the third act

    rows, kept = listed(client)
    assert rows == []
    assert {a["mbid"] for a in only(kept)["artists"]} == {BAND, SINGER, TRIBUTE}
    assert {band, singer} < ids(only(kept))


def test_a_kept_name_stays_listed_when_its_artists_change(
    client: TestClient, db_conn: Conn
) -> None:
    """One group, or one act left: it still shows, so its Undo can be reached."""
    band, singer = alice_coopers(db_conn)
    keep(client, only(listed(client)[0]))

    merge(client, singer, band)
    rows, kept = listed(client)
    assert rows == []
    assert roots(only(kept)) == {band: band, singer: band}

    db_conn.execute("UPDATE library_files SET file_status = 'missing', missing_since = now()")
    db_conn.commit()
    rows, kept = listed(client)
    assert rows == []
    assert only(kept)["artists"] == []


def test_undo_keep_separate(client: TestClient, db_conn: Conn) -> None:
    """Each call can be repeated, and only its own name moves."""
    alice_coopers(db_conn)
    leppard = seed_artist(db_conn, "Def Leppard", LEPPARD)
    hippies = seed_artist(db_conn, "The Hippies From Hell", HIPPIES)
    for act in (leppard, hippies):
        seed_files(db_conn, act, "Def Leppard")
    seed_shared_name(db_conn, "def leppard", LEPPARD, HIPPIES)
    db_conn.commit()
    alice = next(r for r in listed(client)[0] if r["name"] == "Alice Cooper")

    keep(client, alice)
    keep(client, alice)
    rows, kept = listed(client)
    assert [r["name"] for r in rows] == ["Def Leppard"]
    assert [r["name"] for r in kept] == ["Alice Cooper"]

    undo(client, alice)
    undo(client, alice)
    rows, kept = listed(client)
    assert {r["name"] for r in rows} == {"Def Leppard", "Alice Cooper"}
    assert kept == []


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_an_unknown_row_is_refused(client: TestClient, db_conn: Conn, method: str) -> None:
    alice_coopers(db_conn)
    before = listed(client)

    response = client.request(method, f"{DECISIONS}/{uuid4()}/keep-separate")

    assert response.status_code == 404
    assert "detail" in response.json()
    assert response.json()["detail"] != "Not Found"  # the route's own answer, not a missing route
    assert listed(client) == before


# --- the linker's other two cases (S12) ---------------------------------------------------------


def test_different_acts_row(client: TestClient, db_conn: Conn) -> None:
    """A MusicBrainz artist took the name a name-only artist holds: both are on the row, and it is
    kept separate like any other."""
    local = seed_artist(db_conn, "Alice Cooper")
    band = seed_artist(db_conn, "Alice Cooper", BAND)
    seed_files(db_conn, local, "Alice Cooper", 2)
    seed_files(db_conn, band, "Alice Cooper")
    seed_different_acts(db_conn, ALICE, BAND)
    db_conn.commit()

    row = only(listed(client)[0])
    assert row["reason"] == "different_acts"
    assert files(row) == {local: 2, band: 1}

    keep(client, row)
    rows, kept = listed(client)
    assert rows == []
    assert ids(only(kept)) == {local, band}


def test_a_different_acts_row_has_each_holder_of_the_name(
    client: TestClient, db_conn: Conn
) -> None:
    """A stub linked by hand can have no file under the name; the two still share it."""
    local = seed_artist(db_conn, "Alice Cooper")
    band = seed_artist(db_conn, "Alice Cooper", BAND)
    seed_files(db_conn, local, "Alice Cooper", 2)
    seed_different_acts(db_conn, ALICE, BAND)
    db_conn.commit()

    assert files(only(listed(client)[0])) == {local: 2, band: 0}


def test_a_name_with_both_reasons_is_one_row(client: TestClient, db_conn: Conn) -> None:
    """Kept separate once, it stays so when the second reason comes later (E8), and Undo takes
    back both."""
    band, singer = alice_coopers(db_conn)
    keep(client, only(listed(client)[0]))
    local = seed_artist(db_conn, "Alice Cooper")
    seed_files(db_conn, local, "Alice Cooper")
    seed_different_acts(db_conn, ALICE, BAND)
    db_conn.commit()

    rows, kept = listed(client)
    assert rows == []
    assert ids(only(kept)) == {band, singer, local}

    undo(client, only(kept))
    rows, kept = listed(client)
    assert ids(only(rows)) == {band, singer, local}
    assert kept == []

    keep(client, only(rows))
    rows, kept = listed(client)
    assert rows == []
    assert ids(only(kept)) == {band, singer, local}


def test_undo_reaches_a_reason_kept_before_the_row_it_is_asked_of(
    client: TestClient, db_conn: Conn
) -> None:
    """Kept as ``different_acts``, then shared by a second MBID too: one Undo takes back the
    name, whichever of its rows the page holds."""
    local = seed_artist(db_conn, "Alice Cooper")
    band = seed_artist(db_conn, "Alice Cooper", BAND)
    seed_files(db_conn, local, "Alice Cooper")
    seed_files(db_conn, band, "Alice Cooper")
    seed_different_acts(db_conn, ALICE, BAND)
    db_conn.commit()
    keep(client, only(listed(client)[0]))

    singer = seed_artist(db_conn, "Alice Cooper", SINGER)
    seed_files(db_conn, singer, "Alice Cooper")
    seed_shared_name(db_conn, ALICE, BAND, SINGER)
    db_conn.commit()
    rows, kept = listed(client)
    assert rows == []

    undo(client, only(kept))

    rows, kept = listed(client)
    assert ids(only(rows)) == {local, band, singer}
    assert kept == []


@pytest.mark.parametrize("main", ["holder", "duplicate"])
def test_lists_linker_duplicates(client: TestClient, db_conn: Conn, main: str) -> None:
    """Until it is merged, whichever of the two Lance keeps; it has no id to keep separate by."""
    local = seed_artist(db_conn, "Alice Cooper", duplicate=True)
    band = seed_artist(db_conn, "Alice Cooper", BAND)
    seed_artist(db_conn, "Prince")
    seed_files(db_conn, local, "Alice Cooper", 2)
    seed_link(db_conn, seed_played_name(db_conn, "ALICE COOPER", 4), local)
    db_conn.commit()

    rows, kept = listed(client)
    row = only(rows)
    assert (row["id"], row["name"], row["reason"], row["plays"]) == (
        None,
        "Alice Cooper",
        "duplicate",
        4,
    )
    assert ids(row) == {local, band}
    assert files(row)[local] == 2
    assert kept == []

    merged, primary = (local, band) if main == "holder" else (band, local)
    merge(client, merged, primary)
    assert listed(client) == ([], [])

    unmerge(client, merged)
    assert ids(only(listed(client)[0])) == {local, band}


def test_a_duplicate_of_an_artist_with_another_name_is_listed_alone(
    client: TestClient, db_conn: Conn
) -> None:
    """The record doesn't say whose duplicate it is, and the one that holds its MBID may have no
    name yet: the page offers the artist page's search."""
    local = seed_artist(db_conn, "Alice Cooper", duplicate=True)
    seed_stub(db_conn)
    db_conn.commit()

    row = only(listed(client)[0])

    assert row["reason"] == "duplicate"
    assert ids(row) == {local}


def test_a_duplicate_already_on_a_row_is_not_listed_twice(
    client: TestClient, db_conn: Conn
) -> None:
    band, singer = alice_coopers(db_conn)
    local = seed_artist(db_conn, "Alice Cooper", duplicate=True)
    seed_files(db_conn, local, "Alice Cooper")
    db_conn.commit()

    row = only(listed(client)[0])
    assert row["reason"] == "shared_name"
    assert ids(row) == {band, singer, local}

    keep(client, row)
    rows, kept = listed(client)
    assert rows == []
    assert ids(only(kept)) == {band, singer, local}
