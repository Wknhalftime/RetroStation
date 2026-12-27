"""The review queue shows a link-reached proposal (artist model phase 4.3 PR 2a, SPEC S1, D9;
R7; AUD-R121).

``GET /matching/queue`` masks a proposal (``proposed_match``) whose file is not the line's: until
2a, a file under another artist name was always masked (the locked-artist invariant, locked
``tests/routers/test_matching.py``). From 2a a song's candidates include the files an ACTIVE
link of its name reaches (S1), so the queue shows a proposal whose file is same-name, as
today, or in the line's candidate set by the link part. A file outside both stays masked (fail
closed).

The mask reads links at request time: a link demoted after the proposal was made masks it again
(D9, accepted until 4.4). It follows the name's active links whatever the song's or the name's
status: a song rewound to pending under a name the gate left pending keeps its link-reached
proposal visible (showing more only widens Lance's review window).

Every case of ``tests/song_candidate_cases.py`` is seeded, one song per present file, each with
a match row naming that file: a file the case lists as a candidate shows, any other is masked.
A missing file is left out (the mask has never read presence).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from backend.services.normalization import compute_normalized_signature
from tests.song_candidate_cases import CANDIDATE_CASES, NAME, ArtistSpec, CandidateCase, FileSpec
from tests.song_candidate_cases import LinkSpec as Link
from tests.song_candidate_world_pg import CaseWorld, build_case_world

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration

SCORE = 90.0  # in the "quick review" bucket: never blocked


def _song(conn: Conn, world: CaseWorld, file_id: UUID, status: str = "needs_review") -> UUID:
    row = conn.execute(
        """INSERT INTO track_identities
               (broadcast_artist_id, original_title, normalized_title, normalized_signature,
                match_status)
           VALUES (%s, %s, 'lovesong', %s, %s) RETURNING id""",
        (
            world.name_id,
            f"Lovesong {file_id}",
            compute_normalized_signature(NAME, f"lovesong {file_id}"),
            status,
        ),
    ).fetchone()
    assert row is not None
    song_id = UUID(str(row["id"]))
    conn.execute(
        """INSERT INTO matches (identity_id, library_file_id, target_type, confidence_score,
                                match_tier)
           VALUES (%s, %s, 'library_file', %s, 'musicbrainz_id_exact')""",
        (song_id, file_id, SCORE),
    )
    return song_id


def _shown(client: TestClient) -> dict[str, Any]:
    """Each queued song's proposal (None when masked), by song id."""
    resp = client.get("/api/v1/matching/queue?include_unlikely=true")
    assert resp.status_code == 200
    return {
        song["id"]: song["proposed_match"]
        for item in resp.json()["items"]
        for song in item["identities"]
    }


@pytest.mark.parametrize("case", list(CANDIDATE_CASES.values()), ids=list(CANDIDATE_CASES))
def test_a_proposal_shows_when_its_file_is_a_candidate(
    client: TestClient, db_conn: Conn, case: CandidateCase
) -> None:
    world = build_case_world(db_conn, case)
    present = {label for label, spec in case.files.items() if not spec.missing}
    by_label = {label: file_id for file_id, label in world.labels.items() if label in present}
    songs = {label: _song(db_conn, world, file_id) for label, file_id in by_label.items()}
    db_conn.commit()

    shown = _shown(client)

    assert {label for label, song in songs.items() if shown[str(song)] is not None} == set(
        case.expected
    )
    for label in case.expected:
        assert shown[str(songs[label])]["library_file_id"] == str(by_label[label])


def _cure_world(conn: Conn) -> tuple[CaseWorld, UUID]:
    world = CaseWorld(conn)
    world.artist("cure", ArtistSpec(mbid="mb-cure"))
    world.link(0, Link("cure"))
    return world, world.file("reached", FileSpec(artist_name="cure, the", artist_mbid="mb-cure"))


def test_a_demoted_link_masks_a_standing_proposal(client: TestClient, db_conn: Conn) -> None:
    """D9: the mask reads links at request time."""
    world, reached = _cure_world(db_conn)
    song = _song(db_conn, world, reached)
    db_conn.commit()
    assert _shown(client)[str(song)] is not None

    db_conn.execute(
        "UPDATE log_name_links SET state = 'suggested' WHERE broadcast_artist_id = %s",
        (world.name_id,),
    )
    db_conn.commit()

    assert _shown(client)[str(song)] is None


def test_a_rewound_song_of_a_pending_name_keeps_its_link_reached_proposal(
    client: TestClient, db_conn: Conn
) -> None:
    """A song D13 rewound to pending after a link-reached suggestion, under a name the gate
    left pending, still shows the proposal: the mask follows the active link, not a status."""
    world, reached = _cure_world(db_conn)
    db_conn.execute(
        "UPDATE broadcast_artists SET match_status = 'pending' WHERE id = %s", (world.name_id,)
    )
    song = _song(db_conn, world, reached, status="pending")
    db_conn.commit()

    assert _shown(client)[str(song)]["library_file_id"] == str(reached)
