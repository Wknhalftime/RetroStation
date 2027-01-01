"""The "By artist" view's two lists (artist model phase 5 PR 1, SPEC S1; M8, M11, M33).

``GET /matching/artist-groups`` lists every log name that has a performer, under each library
artist it links to, merges followed. ``GET /matching/unlinked-names`` lists the others. Between
them they hold every log name that isn't on the not-an-artist list, whatever its status and
whether or not it has anything to review: the review queue shows only names that do.

In the JSON a group's ``artist_id`` is a library artist; the ``names`` in it are log names. A
``name`` of null means MusicBrainz's name isn't fetched yet: the screen then links ``mbid``.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from tests.routers.artist_view_seed import (
    seed_artist,
    seed_link,
    seed_merge,
    seed_name,
    seed_played_name,
    seed_song,
    seed_stub,
    unmerge,
)

pytestmark = pytest.mark.integration

GROUPS = "/api/v1/matching/artist-groups"
UNLINKED = "/api/v1/matching/unlinked-names"
Conn = psycopg.Connection[Any]


def _get(client: TestClient, url: str, **params: str | int) -> dict[str, Any]:
    resp = client.get(url, params=params)
    assert resp.status_code == 200, f"{url}: {resp.status_code} {resp.text}"
    body: dict[str, Any] = resp.json()
    return body


def _names_by_artist(body: dict[str, Any]) -> dict[str, set[str]]:
    """Each group's artist id, and the ids of the log names in it."""
    return {g["artist_id"]: {n["id"] for n in g["names"]} for g in body["groups"]}


def _ids(rows: list[dict[str, Any]]) -> list[str]:
    return [row["id"] for row in rows]


def _in_group(body: dict[str, Any], artist_id: str, name_id: UUID) -> dict[str, Any]:
    [group] = [g for g in body["groups"] if g["artist_id"] == artist_id]
    [name] = [n for n in group["names"] if n["id"] == str(name_id)]
    return dict(name)


# --- the groups ------------------------------------------------------------------------------


def test_a_group_has_its_artist_its_plays_and_its_names(client: TestClient, db_conn: Conn) -> None:
    """Its names come most played first, whatever their text or age."""
    artist = seed_artist(db_conn, "Nirvana", "mbid-nirvana-us", "1980s–1990s US grunge band")
    less = seed_played_name(db_conn, "NIRVANA", 1, "auto_matched")
    more = seed_played_name(db_conn, "NIRVANA (LIVE)", 3)
    seed_song(db_conn, more, "Another Song", plays=2)
    seed_link(db_conn, more, artist)
    seed_link(db_conn, less, artist)
    db_conn.commit()

    body = _get(client, GROUPS)

    [group] = body["groups"]
    assert {k: v for k, v in group.items() if k != "names"} == {
        "artist_id": artist,
        "name": "Nirvana",
        "mbid": "mbid-nirvana-us",
        "disambiguation": "1980s–1990s US grunge band",
        "plays": 6,
    }
    assert group["names"] == [
        {
            "id": str(more),
            "original_name": "NIRVANA (LIVE)",
            "match_status": "manual_matched",
            "plays": 5,
            "other_artists": [],
        },
        {
            "id": str(less),
            "original_name": "NIRVANA",
            "match_status": "auto_matched",
            "plays": 1,
            "other_artists": [],
        },
    ]
    assert (body["group_total"], body["total"]) == (1, 2)


def test_two_artists_with_the_same_name_are_two_groups(client: TestClient, db_conn: Conn) -> None:
    """M8: a group is an artist, not a name."""
    american = seed_artist(db_conn, "Nirvana", "mbid-nirvana-us", "1980s–1990s US grunge band")
    british = seed_artist(db_conn, "Nirvana", "mbid-nirvana-uk", "60s band from the UK")
    grunge = seed_played_name(db_conn, "NIRVANA", 3)
    psych = seed_played_name(db_conn, "NIRVANA UK", 1)
    seed_link(db_conn, grunge, american)
    seed_link(db_conn, psych, british)
    db_conn.commit()

    body = _get(client, GROUPS)

    assert _names_by_artist(body) == {american: {str(grunge)}, british: {str(psych)}}
    assert {g["artist_id"]: g["disambiguation"] for g in body["groups"]} == {
        american: "1980s–1990s US grunge band",
        british: "60s band from the UK",
    }
    assert (body["group_total"], body["total"]) == (2, 2)


def test_a_merged_artists_names_are_under_the_main_one_until_an_unmerge(
    client: TestClient, db_conn: Conn
) -> None:
    """M33. Two merges deep, so a walk that stops after one step fails too."""
    main = seed_artist(db_conn, "Prince", "mbid-prince")
    symbol = seed_artist(db_conn, "The Artist", "mbid-symbol")
    oldest = seed_artist(db_conn, "Prince & The Revolution", "mbid-revolution")
    names = {
        main: seed_played_name(db_conn, "PRINCE", 1),
        symbol: seed_played_name(db_conn, "TAFKAP", 2),
        oldest: seed_played_name(db_conn, "PRINCE/REVOLUTION", 3),
    }
    for artist, name_id in names.items():
        seed_link(db_conn, name_id, artist)
    seed_merge(db_conn, symbol, main)
    seed_merge(db_conn, oldest, symbol)
    db_conn.commit()

    merged = _get(client, GROUPS)

    assert _names_by_artist(merged) == {main: {str(n) for n in names.values()}}
    [group] = merged["groups"]
    assert (group["name"], group["plays"]) == ("Prince", 6)
    assert (merged["group_total"], merged["total"]) == (1, 3)

    unmerge(db_conn, oldest)
    unmerge(db_conn, symbol)
    db_conn.commit()

    parted = _get(client, GROUPS)

    assert _names_by_artist(parted) == {a: {str(n)} for a, n in names.items()}
    assert (parted["group_total"], parted["total"]) == (3, 3)


def test_a_name_linked_to_both_sides_of_a_merge_is_in_its_group_once(
    client: TestClient, db_conn: Conn
) -> None:
    """It has one performer, so it names no other, and its plays count once."""
    main = seed_artist(db_conn, "Prince", "mbid-prince")
    symbol = seed_artist(db_conn, "The Artist", "mbid-symbol")
    name_id = seed_played_name(db_conn, "PRINCE", 4)
    seed_link(db_conn, name_id, main)
    seed_link(db_conn, name_id, symbol)
    seed_merge(db_conn, symbol, main)
    db_conn.commit()

    body = _get(client, GROUPS)

    [group] = body["groups"]
    assert _ids(group["names"]) == [str(name_id)]
    assert group["names"][0]["other_artists"] == []
    assert group["plays"] == 4
    assert (body["group_total"], body["total"]) == (1, 1)


def test_a_name_with_two_performers_is_in_both_groups_and_counts_once(
    client: TestClient, db_conn: Conn
) -> None:
    """M11. Each row names the other performer, by its main artist once that one is merged."""
    edge = seed_artist(db_conn, "Jagged Edge", "mbid-edge")
    alias = seed_artist(db_conn, "Cornell Haynes", "mbid-haynes")
    nelly = seed_artist(db_conn, "Nelly", "mbid-nelly")
    seed_merge(db_conn, alias, nelly)
    both = seed_played_name(db_conn, "JAGGED EDGE/NELLY", 5)
    seed_link(db_conn, both, edge)
    seed_link(db_conn, both, alias)
    db_conn.commit()

    body = _get(client, GROUPS)

    assert _names_by_artist(body) == {edge: {str(both)}, nelly: {str(both)}}
    assert _in_group(body, edge, both)["other_artists"] == [
        {"artist_id": nelly, "name": "Nelly", "mbid": "mbid-nelly"}
    ]
    assert _in_group(body, nelly, both)["other_artists"] == [
        {"artist_id": edge, "name": "Jagged Edge", "mbid": "mbid-edge"}
    ]
    assert {g["plays"] for g in body["groups"]} == {5}
    assert body["total"] == 1
    assert body["group_total"] == 2


# --- which list a name is in -----------------------------------------------------------------


def test_every_name_is_in_the_list_its_links_say(client: TestClient, db_conn: Conn) -> None:
    """A performer is an active link (M12): a suggested or a rejected one is none. Status decides
    nothing. A name on the not-an-artist list (here two the migrations put there) is in neither,
    linked or not."""
    artist = seed_artist(db_conn, "Chad Kroeger", "mbid-chad")
    matched = seed_played_name(db_conn, "CHAD KROEGER/JOSEY SCOTT", 2)
    seed_link(db_conn, matched, artist)
    seed_link(db_conn, seed_name(db_conn, "VARIOUS"), artist)
    seed_name(db_conn, "VARIOUS ARTISTS", "pending")

    suggested = seed_name(db_conn, "CHAD KROGER", "needs_review")
    seed_link(db_conn, suggested, artist, state="suggested", origin="automatic")
    declined = seed_name(db_conn, "CHAD", "needs_review")
    seed_link(db_conn, declined, artist, state="rejected")
    rejected = seed_name(db_conn, "TRAFFIC REPORT", "manual_rejected")
    waiting = seed_name(db_conn, "ZZZYX QWERTY", "pending")
    unlinked_but_matched = seed_name(db_conn, "LOST ITS LINK", "manual_matched")
    db_conn.commit()

    groups = _get(client, GROUPS)
    unlinked = _get(client, UNLINKED)

    assert _names_by_artist(groups) == {artist: {str(matched)}}
    assert (groups["group_total"], groups["total"]) == (1, 1)
    assert {n["id"]: n["match_status"] for n in unlinked["names"]} == {
        str(suggested): "needs_review",
        str(declined): "needs_review",
        str(rejected): "manual_rejected",
        str(waiting): "pending",
        str(unlinked_but_matched): "manual_matched",
    }
    assert unlinked["total"] == 5


def test_a_matched_name_with_nothing_to_review_is_listed_though_the_queue_leaves_it_out(
    client: TestClient, db_conn: Conn
) -> None:
    artist = seed_artist(db_conn, "Aaron Lewis", "mbid-aaron")
    name_id = seed_played_name(db_conn, "AARON LEWIS/FRED DURST", 2)
    seed_link(db_conn, name_id, artist)
    db_conn.commit()

    assert _names_by_artist(_get(client, GROUPS)) == {artist: {str(name_id)}}
    assert _get(client, "/api/v1/matching/queue", include_unlikely="true")["items"] == []


def test_an_unlinked_name_has_its_text_status_and_plays(client: TestClient, db_conn: Conn) -> None:
    name_id = seed_played_name(db_conn, "ZZZYX QWERTY", 3, "needs_review")
    db_conn.commit()

    assert _get(client, UNLINKED) == {
        "names": [
            {
                "id": str(name_id),
                "original_name": "ZZZYX QWERTY",
                "match_status": "needs_review",
                "plays": 3,
            }
        ],
        "total": 1,
    }


# --- order and paging ------------------------------------------------------------------------

TIED = 60  # more than one default page of either list
PAGE = 7


def _pages(client: TestClient, url: str, key: str) -> Iterator[list[dict[str, Any]]]:
    offset = 0
    while rows := _get(client, url, limit=PAGE, offset=offset)[key]:
        yield rows
        offset += PAGE


def _rewrite(conn: Conn, table: str, column: str) -> None:
    """Store the table's rows again in another order, as everyday updates do: with no fixed
    tie-break, tied rows then come back in another order."""
    ids = [row["id"] for row in conn.execute(f"SELECT id FROM {table} ORDER BY md5(id::text)")]
    for row_id in ids:
        conn.execute(f"UPDATE {table} SET {column} = {column} WHERE id = %s", (row_id,))
    conn.commit()


def test_paging_gives_each_group_once_with_ties_on_plays(client: TestClient, db_conn: Conn) -> None:
    for n in range(TIED):
        name_id = seed_name(db_conn, f"TIED NAME {n:02}")
        seed_link(db_conn, name_id, seed_artist(db_conn, "Same Name", f"mbid-{uuid4()}"))
    top = seed_artist(db_conn, "Most Played", "mbid-top")
    seed_link(db_conn, seed_played_name(db_conn, "MOST PLAYED", 2), top)
    db_conn.commit()

    paged: list[str] = []
    for rows in _pages(client, GROUPS, "groups"):
        paged += [g["artist_id"] for g in rows]
        _rewrite(db_conn, "broadcast_artists", "original_name")
        _rewrite(db_conn, "artists", "name")

    assert len(paged) == len(set(paged)) == TIED + 1
    assert paged[0] == top
    whole = _get(client, GROUPS, limit=100)
    assert [g["artist_id"] for g in whole["groups"]] == paged
    assert whole["group_total"] == TIED + 1
    default = _get(client, GROUPS)
    assert [g["artist_id"] for g in default["groups"]] == paged[:25]
    assert (default["group_total"], default["total"]) == (TIED + 1, TIED + 1)


def test_paging_gives_each_unlinked_name_once_with_ties_on_plays(
    client: TestClient, db_conn: Conn
) -> None:
    for n in range(TIED):
        seed_name(db_conn, f"TIED NAME {n:02}", "pending")
    top = seed_played_name(db_conn, "MOST PLAYED", 2, "needs_review")
    db_conn.commit()

    paged: list[str] = []
    for rows in _pages(client, UNLINKED, "names"):
        paged += _ids(rows)
        _rewrite(db_conn, "broadcast_artists", "original_name")

    assert len(paged) == len(set(paged)) == TIED + 1
    assert paged[0] == str(top)
    assert _ids(_get(client, UNLINKED, limit=100)["names"]) == paged
    default = _get(client, UNLINKED)
    assert _ids(default["names"]) == paged[:50]
    assert default["total"] == TIED + 1


# --- search ----------------------------------------------------------------------------------


def test_search_finds_a_group_by_a_names_text_and_by_any_of_its_artists(
    client: TestClient, db_conn: Conn
) -> None:
    """A group found by its artist shows all its names, whatever their text says; the artist may
    be one merged into the main one."""
    prince = seed_artist(db_conn, "Prince", "mbid-prince")
    symbol = seed_artist(db_conn, "Love Symbol", "mbid-symbol")
    seed_merge(db_conn, symbol, prince)
    nelly = seed_artist(db_conn, "Nelly", "mbid-nelly")
    formerly = seed_played_name(db_conn, "TAFKAP", 1)
    the_artist = seed_played_name(db_conn, "THE ARTIST", 1)
    hot = seed_played_name(db_conn, "HOT IN HERRE GUY", 1)
    seed_link(db_conn, formerly, prince)
    seed_link(db_conn, the_artist, symbol)
    seed_link(db_conn, hot, nelly)
    db_conn.commit()

    by_text = _get(client, GROUPS, q="herre")
    assert _names_by_artist(by_text) == {nelly: {str(hot)}}
    assert (by_text["group_total"], by_text["total"]) == (1, 1)

    for artist_name in ("prince", "love symbol"):
        by_artist = _get(client, GROUPS, q=artist_name)
        assert _names_by_artist(by_artist) == {prince: {str(formerly), str(the_artist)}}
        assert (by_artist["group_total"], by_artist["total"]) == (1, 2)

    nothing = _get(client, GROUPS, q="no such artist")
    assert nothing == {"groups": [], "group_total": 0, "total": 0}


def test_search_finds_an_unlinked_name_by_its_text(client: TestClient, db_conn: Conn) -> None:
    found = seed_name(db_conn, "ZZZYX QWERTY", "pending")
    seed_name(db_conn, "SOMEBODY ELSE", "pending")
    db_conn.commit()

    assert _ids(_get(client, UNLINKED)["names"]) != []
    body = _get(client, UNLINKED, q="qwerty")
    assert (_ids(body["names"]), body["total"]) == ([str(found)], 1)
    assert _get(client, UNLINKED, q="no such name") == {"names": [], "total": 0}


@pytest.mark.parametrize("char", ["%", "_", "\\"])
def test_search_takes_wildcards_as_plain_characters(
    client: TestClient, db_conn: Conn, char: str
) -> None:
    linked, unlinked = {}, {}
    for text in (f"AB{char}CD", "ABXCD"):
        linked[text] = seed_name(db_conn, text)
        seed_link(db_conn, linked[text], seed_artist(db_conn, f"Artist {len(linked)}"))
        unlinked[text] = seed_name(db_conn, f"{text} TOO", "pending")
    by_artist = seed_name(db_conn, "PLAIN")
    marked = seed_artist(db_conn, f"Ef{char}gh")
    seed_link(db_conn, by_artist, marked)
    seed_link(db_conn, seed_name(db_conn, "PLAIN TOO"), seed_artist(db_conn, "Efxgh"))
    db_conn.commit()
    wanted = f"AB{char}CD"

    groups = _get(client, GROUPS, q=wanted)
    assert [_ids(g["names"]) for g in groups["groups"]] == [[str(linked[wanted])]]
    assert _ids(_get(client, UNLINKED, q=wanted)["names"]) == [str(unlinked[wanted])]
    assert _names_by_artist(_get(client, GROUPS, q=f"Ef{char}gh")) == {marked: {str(by_artist)}}


# --- artists with no name yet ----------------------------------------------------------------


def test_an_unnamed_artist_shows_the_name_its_link_was_made_for(
    client: TestClient, db_conn: Conn
) -> None:
    """The link's evidence keeps what the curator picked. Search finds the group by the name it
    shows."""
    stub, mbid = seed_stub(db_conn)
    name_id = seed_name(db_conn, "HERO GUY")
    seed_link(db_conn, name_id, stub, evidence={"target_name": "Josey Scott"})
    db_conn.commit()

    [group] = _get(client, GROUPS)["groups"]
    assert (group["artist_id"], group["name"], group["mbid"]) == (stub, "Josey Scott", mbid)
    assert _names_by_artist(_get(client, GROUPS, q="josey")) == {stub: {str(name_id)}}


def test_an_unnamed_artist_with_nothing_to_show_has_no_name_and_never_its_mbid(
    client: TestClient, db_conn: Conn
) -> None:
    """Null is the screen's "Name not fetched yet", in the group and beside another performer."""
    stub, mbid = seed_stub(db_conn)
    named = seed_artist(db_conn, "Chad Kroeger", "mbid-chad")
    name_id = seed_name(db_conn, "CHAD KROEGER/JOSEY SCOTT")
    seed_link(db_conn, name_id, stub)
    seed_link(db_conn, name_id, named)
    db_conn.commit()

    body = _get(client, GROUPS)

    [group] = [g for g in body["groups"] if g["artist_id"] == stub]
    assert (group["name"], group["mbid"]) == (None, mbid)
    assert _in_group(body, named, name_id)["other_artists"] == [
        {"artist_id": stub, "name": None, "mbid": mbid}
    ]
