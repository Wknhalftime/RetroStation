"""One log name's detail, and adding a performer to it (artist model phase 5 PR 1, SPEC S3, S4).

``GET /matching/artists/{id}`` takes the **log name's** id. It answers the name as the review queue
shapes it, with all its songs, plus ``links``: the library artists the name has an active link to
(its performers), the oldest link first. ``links[].artist_id`` is a **library artist's** id.

The queue itself doesn't change: an item there has no ``links``.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from tests.routers.artist_view_seed import (
    T0,
    seed_artist,
    seed_link,
    seed_merge,
    seed_name,
    seed_song,
    seed_stub,
)

pytestmark = pytest.mark.integration

MATCHING = "/api/v1/matching"
Conn = psycopg.Connection[Any]


def _detail(client: TestClient, name_id: UUID) -> dict[str, Any]:
    resp = client.get(f"{MATCHING}/artists/{name_id}")
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    return body


def _queue(client: TestClient) -> list[dict[str, Any]]:
    """Every name in the queue, those with no likely match too."""
    resp = client.get(f"{MATCHING}/queue", params={"include_unlikely": "true", "limit": 500})
    assert resp.status_code == 200
    items: list[dict[str, Any]] = resp.json()["items"]
    return items


def _assert_holds(detail: Any, item: Any, where: str = "detail") -> None:
    """*detail* has everything *item* has, with equal values and lists of the same length and
    order. It may have more keys, at any depth: later PRs add to the detail only."""
    if isinstance(item, dict) and isinstance(detail, dict):
        for key, value in item.items():
            assert key in detail, f"{where} has no {key}"
            _assert_holds(detail[key], value, f"{where}.{key}")
    elif isinstance(item, list) and isinstance(detail, list):
        assert len(detail) == len(item), where
        for n, value in enumerate(item):
            _assert_holds(detail[n], value, f"{where}[{n}]")
    else:
        assert detail == item, where


def _performers(detail: dict[str, Any]) -> list[str]:
    return [link["name"] for link in detail["links"]]


def test_the_detail_has_all_the_names_songs_finished_ones_too(
    client: TestClient, db_conn: Conn
) -> None:
    """A name with nothing to review: the queue doesn't list it, the detail shows every song."""
    name_id = seed_name(db_conn, "JAGGED EDGE")
    seed_link(db_conn, name_id, seed_artist(db_conn, "Jagged Edge", "mbid-edge"))
    songs = {
        str(seed_song(db_conn, name_id, f"Song {status}", status)): status
        for status in ("auto_matched", "manual_matched")
    }
    db_conn.commit()

    assert _queue(client) == []
    detail = _detail(client, name_id)

    assert detail["id"] == str(name_id)
    assert detail["original_name"] == "JAGGED EDGE"
    assert detail["match_status"] == "manual_matched"
    assert {s["id"]: s["match_status"] for s in detail["identities"]} == songs


def test_the_detail_holds_all_the_queues_item_does_plus_links(
    client: TestClient, db_conn: Conn
) -> None:
    """One shape for the panel in both tabs, and a queue that gained no field, not even a null
    one. The name has a suggestion, a song under review with its proposed file, a rejected song
    and a matched one."""
    name_id = seed_name(db_conn, "NELLY/P. DIDDY", "needs_review")
    suggested = seed_artist(db_conn, "Nelly", "mbid-nelly", "US rapper")
    seed_link(db_conn, name_id, suggested, state="suggested", origin="automatic")
    review = seed_song(db_conn, name_id, "Shake Ya Tailfeather", "needs_review")
    seed_song(db_conn, name_id, "Hot in Herre", "auto_rejected")
    seed_song(db_conn, name_id, "Ride wit Me", "auto_matched")
    file_row = db_conn.execute(
        """INSERT INTO library_files
               (file_path, file_status, duration_ms, track_title, normalized_artist_name, format,
                file_size, file_mtime_ns)
           VALUES (%s, 'present', 200000, 'Shake Ya Tailfeather', 'nelly/p. diddy', 'flac',
                   4000000, 800000000000000000)
           RETURNING id""",
        (f"D:/music/{uuid4()}.flac",),
    ).fetchone()
    assert file_row is not None
    db_conn.execute(
        """INSERT INTO matches
               (id, identity_id, library_file_id, target_type, confidence_score, match_tier)
           VALUES (%s, %s, %s, 'library_file', 90, 'local_file_fuzzy')""",
        (uuid4(), review, file_row["id"]),
    )
    db_conn.commit()

    [item] = _queue(client)
    detail = _detail(client, name_id)

    assert "links" not in item
    assert detail["links"] == []
    _assert_holds(detail, item)
    assert len(item["identities"]) == 3
    assert [s["id"] for s in item["identities"] if s["proposed_match"]] == [str(review)]
    assert [c["artist_id"] for c in item["candidates"]] == [suggested]


def test_links_are_the_active_ones_oldest_first(client: TestClient, db_conn: Conn) -> None:
    """A suggested or a rejected link is no performer. Each link has at least these six keys."""
    name_id = seed_name(db_conn, "AEROSMITH & YUNGBLUD")
    later = seed_artist(db_conn, "Aerosmith", "mbid-aero")
    first = seed_artist(db_conn, "YUNGBLUD", "mbid-yung", "English singer")
    seed_link(db_conn, name_id, later, at=T0 + timedelta(hours=1))
    seed_link(db_conn, name_id, first, origin="legacy", at=T0)
    seed_link(db_conn, name_id, seed_artist(db_conn, "Aeros", "mbid-aeros"), state="suggested")
    seed_link(db_conn, name_id, seed_artist(db_conn, "Smith", "mbid-smith"), state="rejected")
    db_conn.commit()

    keys = ("artist_id", "name", "disambiguation", "mbid", "origin", "merged_into")
    assert [{key: link[key] for key in keys} for link in _detail(client, name_id)["links"]] == [
        {
            "artist_id": first,
            "name": "YUNGBLUD",
            "disambiguation": "English singer",
            "mbid": "mbid-yung",
            "origin": "legacy",
            "merged_into": None,
        },
        {
            "artist_id": later,
            "name": "Aerosmith",
            "disambiguation": None,
            "mbid": "mbid-aero",
            "origin": "manual",
            "merged_into": None,
        },
    ]


def test_a_link_to_a_merged_artist_names_its_main_artist(client: TestClient, db_conn: Conn) -> None:
    """The link stays on the artist it was made to (M33). Two merges deep, and the main one is the
    end of the chain: the group the "By artist" list puts the name in."""
    main = seed_artist(db_conn, "Prince", "mbid-prince")
    symbol = seed_artist(db_conn, "The Artist", "mbid-symbol")
    oldest = seed_artist(db_conn, "Prince & The Revolution", "mbid-revolution")
    seed_merge(db_conn, symbol, main)
    seed_merge(db_conn, oldest, symbol)
    name_id = seed_name(db_conn, "PRINCE/REVOLUTION")
    seed_link(db_conn, name_id, oldest)
    db_conn.commit()

    [link] = _detail(client, name_id)["links"]

    assert (link["artist_id"], link["name"]) == (oldest, "Prince & The Revolution")
    assert link["merged_into"] == {"artist_id": main, "name": "Prince", "mbid": "mbid-prince"}


def test_an_unnamed_performer_shows_its_links_target_name_else_none(
    client: TestClient, db_conn: Conn
) -> None:
    """Never the bare MBID as a name; ``mbid`` is there for the screen's MusicBrainz link."""
    name_id = seed_name(db_conn, "CHAD KROEGER/JOSEY SCOTT")
    known, known_mbid = seed_stub(db_conn)
    unknown, unknown_mbid = seed_stub(db_conn)
    seed_link(db_conn, name_id, known, at=T0, evidence={"target_name": "Josey Scott"})
    seed_link(db_conn, name_id, unknown, at=T0 + timedelta(hours=1))
    db_conn.commit()

    links = _detail(client, name_id)["links"]

    assert [(link["artist_id"], link["name"], link["mbid"]) for link in links] == [
        (known, "Josey Scott", known_mbid),
        (unknown, None, unknown_mbid),
    ]


def test_an_unknown_id_is_404_and_so_is_a_library_artists(
    client: TestClient, db_conn: Conn
) -> None:
    """The id is a log name's. A known one answers, so this is the route's 404."""
    name_id = seed_name(db_conn, "NELLY")
    artist_id = seed_artist(db_conn, "Nelly", "mbid-nelly")
    db_conn.commit()

    assert _detail(client, name_id)["id"] == str(name_id)
    for unknown in (str(uuid4()), artist_id):
        assert client.get(f"{MATCHING}/artists/{unknown}").status_code == 404


# The SPEC's seven names, as the kept copy holds them: matched by hand, one performer, one song
# already matched. Each with the performer it has, the one it lacks, and its song's status.
HAND_LIST = [
    ("CHAD KROEGER/JOSEY SCOTT", "Chad Kroeger", "Josey Scott", "manual_matched"),
    ("AARON LEWIS/FRED DURST", "Aaron Lewis", "Fred Durst", "manual_matched"),
    ("BILMURI & A DAY TO REMEMBER", "Bilmuri", "A Day to Remember", "manual_matched"),
    ("JAGGED EDGE/NELLY", "Jagged Edge", "Nelly", "manual_matched"),
    ("M. CAREY/BOYZ II MEN", "Mariah Carey", "Boyz II Men", "manual_matched"),
    ("AEROSMITH & YUNGBLUD", "YUNGBLUD", "Aerosmith", "auto_matched"),
    ("YUNGBLUD/BETTENCOURT/BELLO", "YUNGBLUD", "Nuno Bettencourt", "manual_matched"),
]


def test_hand_list_names_can_be_found_and_added_to(
    client: TestClient, db_conn: Conn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the PR is for. The queue never shows these names; search finds each one under its
    performer, and today's resolve route gives it the other. The matched song stays matched."""
    for task in ("identity_matching_task", "recheck_linked_songs_task"):
        monkeypatch.setattr(f"backend.routers.matching.{task}", MagicMock())
    artists = {
        name: seed_artist(db_conn, name, f"mbid-{name}")
        for name in sorted({a for _, has, lacks, _ in HAND_LIST for a in (has, lacks)})
    }
    names: dict[str, UUID] = {}
    songs: dict[str, str] = {}
    for text, has, _, song_status in HAND_LIST:
        names[text] = seed_name(db_conn, text)
        seed_link(db_conn, names[text], artists[has])
        songs[text] = str(seed_song(db_conn, names[text], "One Song", song_status, plays=1))
    db_conn.commit()

    assert _queue(client) == []
    for text, has, lacks, song_status in HAND_LIST:
        found = client.get(f"{MATCHING}/artist-groups", params={"q": text})
        assert found.status_code == 200, found.text
        groups = [(g["artist_id"], [n["id"] for n in g["names"]]) for g in found.json()["groups"]]
        assert groups == [(artists[has], [str(names[text])])], text
        assert _performers(_detail(client, names[text])) == [has]

        added = client.post(
            f"{MATCHING}/artists/{names[text]}/resolve",
            json={"match_status": "manual_matched", "target_artist_id": artists[lacks]},
        )
        assert added.status_code == 200, added.text

        detail = _detail(client, names[text])
        assert _performers(detail) == [has, lacks]
        assert {s["id"]: s["match_status"] for s in detail["identities"]} == {
            songs[text]: song_status
        }
        regrouped = client.get(f"{MATCHING}/artist-groups", params={"q": text}).json()
        assert {g["artist_id"] for g in regrouped["groups"]} == {artists[has], artists[lacks]}
        assert regrouped["total"] == 1
