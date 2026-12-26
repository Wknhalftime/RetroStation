"""Acceptance: the Resolution Center reaches a song held for review because its name is
rejected (artist model phase 4.3 R-1; AUD-R120; Lance 2026-12-24: "Hold for review", then
"Do the recommended").

- The queue lists the held song's name in its default list, with the song as an ordinary
  review card: its reason (NAME_REJECTED) and detail, its score's bucket, and its file as the
  proposal, so TitlePanel can show Approve. That holds under every name a held song can sit
  under: auto_rejected or manual_rejected (as the run left it), and pending or in review (after
  a re-check rewound an auto_rejected name, the song still held).
- Matching the name by hand (Resolve) releases the held song at once: it goes back to
  pending, its reason cleared, for Tier 1 to decide under the matched name (#222's rewind).
- Deleting the held song's missing file (Library › Missing Files) keeps it held, and the
  default list still shows its name, though the song has no score now (Lance 2026-12-24:
  "Keep the hold (Recommended)").
"""

from __future__ import annotations

from typing import Any

import pytest

from backend.domain.enums import FileStatus, MatchStatus, MatchTier, ReasonCode
from tests.routers.test_matching import (
    _insert_artist,
    _insert_identity,
    _insert_library_file,
    _insert_match_row,
)

# The queue and Resolve run on real PostgreSQL (the db_conn and client fixtures).
pytestmark = pytest.mark.integration

QUEUE = "/api/v1/matching/queue"
MISSING_FILES = "/api/v1/library/missing-files"
HELD_DETAIL = "Score 100% — artist name rejected, held for your review"


def _held_song(db_conn: Any, name_status: MatchStatus) -> tuple[str, str, str]:
    """REVIEW ARTIST with *name_status* and one song that song matching held for review: its file,
    tagged with the same name, at 100."""
    name = _insert_artist(db_conn, "Review Artist", name_status)
    song = _insert_identity(db_conn, name, "First Light", MatchStatus.NEEDS_REVIEW)
    db_conn.execute(
        """UPDATE track_identities
           SET match_tier = %s, reason_code = %s, reason_detail = %s WHERE id = %s""",
        (
            MatchTier.LOCAL_FILE_FUZZY.value,
            ReasonCode.NAME_REJECTED.value,
            HELD_DETAIL,
            song.id,
        ),
    )
    held_file = _insert_library_file(db_conn, track_title="First Light")
    _insert_match_row(
        db_conn, song, 100.0, library_file_id=held_file.id, match_tier="local_file_fuzzy"
    )
    db_conn.commit()
    return str(name.id), str(song.id), str(held_file.id)


@pytest.mark.parametrize(
    "name_status",
    [
        MatchStatus.AUTO_REJECTED,
        MatchStatus.MANUAL_REJECTED,
        MatchStatus.PENDING,
        MatchStatus.NEEDS_REVIEW,
    ],
)
def test_the_queue_lists_a_held_song_as_a_review_card_with_its_file(
    client: Any, db_conn: Any, name_status: MatchStatus
) -> None:
    name_id, song_id, file_id = _held_song(db_conn, name_status)

    data = client.get(QUEUE, params={"include_unlikely": "false"}).json()

    [item] = [a for a in data["items"] if a["id"] == name_id]
    assert item["match_status"] == name_status.value
    [song] = item["identities"]
    assert song["id"] == song_id
    assert song["match_status"] == "needs_review"
    assert song["reason_code"] == "NAME_REJECTED"
    assert song["reason_detail"] == HELD_DETAIL
    assert song["confidence_score"] == pytest.approx(100.0)
    assert song["triage_bucket"] == "quick_review"
    assert song["proposed_match"]["library_file_id"] == file_id


@pytest.mark.parametrize("name_status", [MatchStatus.AUTO_REJECTED, MatchStatus.MANUAL_REJECTED])
def test_matching_the_name_by_hand_releases_the_held_song(
    client: Any, db_conn: Any, name_status: MatchStatus
) -> None:
    name_id, song_id, _file_id = _held_song(db_conn, name_status)

    resp = client.post(
        f"/api/v1/matching/artists/{name_id}/resolve",
        json={"match_status": "manual_matched", "target_artist_id": "artist-mbid-held-0001"},
    )

    assert resp.status_code == 200
    row = db_conn.execute(
        """SELECT match_status, match_tier, reason_code, reason_detail
           FROM track_identities WHERE id = %s""",
        (song_id,),
    ).fetchone()
    assert row is not None
    assert (row["match_status"], row["match_tier"], row["reason_code"], row["reason_detail"]) == (
        "pending",
        None,
        None,
        None,
    )
    name = db_conn.execute(
        "SELECT match_status FROM broadcast_artists WHERE id = %s", (name_id,)
    ).fetchone()
    assert name is not None
    assert name["match_status"] == "manual_matched"


@pytest.mark.parametrize("name_status", [MatchStatus.AUTO_REJECTED, MatchStatus.MANUAL_REJECTED])
def test_a_held_song_whose_missing_file_is_deleted_is_still_listed_as_held(
    client: Any, db_conn: Any, name_status: MatchStatus
) -> None:
    """Ruling 3a: the delete releases the song's only match and keeps the hold. The song has no
    score now, and the queue's likely test counts NAME_REJECTED as it counts
    LIBRARY_FILE_REMOVED, so the default list still shows its name."""
    name_id, song_id, file_id = _held_song(db_conn, name_status)
    db_conn.execute(
        "UPDATE library_files SET file_status = %s WHERE id = %s",
        (FileStatus.MISSING.value, file_id),
    )
    db_conn.commit()

    deleted = client.request("DELETE", MISSING_FILES, json={"ids": [file_id]})

    assert deleted.status_code == 200
    assert deleted.json()["matches_released"] == 1
    data = client.get(QUEUE, params={"include_unlikely": "false"}).json()
    [item] = [a for a in data["items"] if a["id"] == name_id]
    [song] = item["identities"]
    assert song["id"] == song_id
    assert (song["match_status"], song["reason_code"]) == ("needs_review", "NAME_REJECTED")
    assert song["reason_detail"] == "File removed — artist name rejected, held for your review"
    assert song["confidence_score"] is None
    assert song["proposed_match"] is None
    assert data["unlikely_total"] == 0
