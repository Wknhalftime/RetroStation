"""Acceptance: a rejected name stays reachable, with its Unmatch, after its last held song is
approved (artist model phase 4.3, the undo gap; Lance 2026-12-26: "Yes, in the fold"; AUD-R120).

R-1 holds for review a song the run would auto-match while its name is rejected, and TitlePanel
shows the name's songs matched by hand beside the held ones, so an Approve can be undone with
Unmatch (Lance 2026-12-24: "Show approved ones too"). The queue listed a rejected name only while
one of its songs was pending or in review, so approving the last held song took the name, and
that Unmatch, out of the queue.

- Now a rejected name (auto_rejected or manual_rejected) with a song matched by hand stays
  listed. With nothing to review it is never likely, so it sits behind "Show N artists with no
  likely match", as a matched name with only rejected songs does (spec 2026-10-13 R7), and counts
  in ``unlikely_total``. Its approved song is listed, manual_matched, for TitlePanel's Unmatch.
- Unmatch parks the song manual_rejected without that file. With no song in review or matched by
  hand left, the name leaves the queue again, as a rejected name with only rejected songs does.
- A song the matcher matched (auto_matched) does not keep a rejected name listed: TitlePanel
  shows no such song under a name that is not matched, so its panel would offer nothing to undo.
- A name on the not-an-artist list stays hidden (phase 1c S6).
"""

from __future__ import annotations

from typing import Any

import pytest

from backend.domain.enums import MatchStatus, MatchTier, ReasonCode
from tests.routers.test_matching import (
    _insert_artist,
    _insert_identity,
    _insert_library_file,
    _insert_match_row,
)

# The queue, Approve and Unmatch run on real PostgreSQL (the db_conn and client fixtures).
pytestmark = pytest.mark.integration

QUEUE = "/api/v1/matching/queue"
REJECTED = pytest.mark.parametrize(
    "name_status", [MatchStatus.AUTO_REJECTED, MatchStatus.MANUAL_REJECTED]
)


def _queue(client: Any, *, include_unlikely: bool) -> dict[str, Any]:
    resp = client.get(QUEUE, params={"include_unlikely": str(include_unlikely).lower()})
    assert resp.status_code == 200
    body: dict[str, Any] = resp.json()
    return body


def _items(body: dict[str, Any], name_id: str) -> list[dict[str, Any]]:
    return [item for item in body["items"] if item["id"] == name_id]


def _held_song(
    db_conn: Any, name_status: MatchStatus, name: str = "Review Artist"
) -> tuple[str, str, str]:
    """*name* with *name_status* and one song song matching held for review (needs_review /
    NAME_REJECTED), with its file at 100: the name's last song in review."""
    artist = _insert_artist(db_conn, name, name_status)
    song = _insert_identity(db_conn, artist, "First Light", MatchStatus.NEEDS_REVIEW)
    db_conn.execute(
        "UPDATE track_identities SET match_tier = %s, reason_code = %s WHERE id = %s",
        (MatchTier.LOCAL_FILE_FUZZY.value, ReasonCode.NAME_REJECTED.value, song.id),
    )
    held_file = _insert_library_file(db_conn, track_title="First Light")
    _insert_match_row(
        db_conn, song, 100.0, library_file_id=held_file.id, match_tier="local_file_fuzzy"
    )
    db_conn.commit()
    return str(artist.id), str(song.id), str(held_file.id)


def _approve(client: Any, song_id: str, file_id: str) -> None:
    resp = client.post(
        f"/api/v1/matching/identities/{song_id}/resolve",
        json={"match_status": "manual_matched", "library_file_id": file_id},
    )
    assert resp.status_code == 200, resp.text


def _status(db_conn: Any, table: str, row_id: str) -> str:
    row = db_conn.execute(
        f"SELECT match_status FROM {table} WHERE id = %s",  # noqa: S608 - a fixed table name
        (row_id,),
    ).fetchone()
    assert row is not None
    return str(row["match_status"])


@REJECTED
def test_approving_the_last_held_song_leaves_the_name_behind_the_no_likely_match_toggle(
    client: Any, db_conn: Any, name_status: MatchStatus
) -> None:
    name_id, song_id, file_id = _held_song(db_conn, name_status)

    _approve(client, song_id, file_id)

    assert _status(db_conn, "broadcast_artists", name_id) == name_status.value
    default = _queue(client, include_unlikely=False)
    assert _items(default, name_id) == []
    assert default["unlikely_total"] == 1
    everything = _queue(client, include_unlikely=True)
    [item] = _items(everything, name_id)
    assert item["match_status"] == name_status.value
    [song] = item["identities"]
    assert (song["id"], song["match_status"]) == (song_id, "manual_matched")
    assert everything["unlikely_total"] == 1


@REJECTED
def test_unmatch_then_parks_the_song_and_the_name_leaves_the_queue(
    client: Any, db_conn: Any, name_status: MatchStatus
) -> None:
    """A control: this passes before the change too, and must still pass after it."""
    name_id, song_id, file_id = _held_song(db_conn, name_status)
    _approve(client, song_id, file_id)

    resp = client.post(f"/api/v1/matching/identities/{song_id}/unmatch")

    assert resp.status_code == 200, resp.text
    assert _status(db_conn, "track_identities", song_id) == "manual_rejected"
    everything = _queue(client, include_unlikely=True)
    assert _items(everything, name_id) == []
    assert everything["unlikely_total"] == 0


@REJECTED
def test_a_song_the_matcher_matched_does_not_keep_a_rejected_name_listed(
    client: Any, db_conn: Any, name_status: MatchStatus
) -> None:
    """A control: this passes before the change too, and must still pass after it."""
    artist = _insert_artist(db_conn, "Matched Under A Rejected Name", name_status)
    _insert_identity(db_conn, artist, "On Air Song", MatchStatus.AUTO_MATCHED)
    db_conn.commit()

    everything = _queue(client, include_unlikely=True)

    assert _items(everything, str(artist.id)) == []
    assert everything["unlikely_total"] == 0


def test_a_listed_name_stays_hidden_with_a_song_matched_by_hand(client: Any, db_conn: Any) -> None:
    """A control: this passes before the change too, and must still pass after it."""
    name_id, song_id, file_id = _held_song(db_conn, MatchStatus.AUTO_REJECTED, "Station ID")
    _approve(client, song_id, file_id)
    db_conn.execute(
        "INSERT INTO log_name_placeholders (normalized_name, added_by)"
        " SELECT normalized_name, 'migration' FROM broadcast_artists WHERE id = %s",
        (name_id,),
    )
    db_conn.commit()

    everything = _queue(client, include_unlikely=True)

    assert _items(everything, name_id) == []
    assert everything["unlikely_total"] == 0
