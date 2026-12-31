"""The review queue shows a link-reached proposal (artist model phase 4.3 PR 2a, SPEC S1, D9;
R7; AUD-R121).

``GET /matching/queue`` masks a proposal (``proposed_match``) whose file is not the line's: until
2a, a file under another artist name was always masked (the locked-artist invariant, locked
``tests/routers/test_matching.py``). From 2a a song's candidates include the files an ACTIVE
link of its name reaches (S1), so the queue shows a proposal whose file is same-name, as
today, or in the line's candidate set by the link part. A file outside both stays masked (fail
closed).

The mask reads links at request time: a link demoted, or a merge undone, after the proposal was
made masks it again (D9, accepted until 4.4). It follows the name's active links whatever the
song's or the name's status: a song rewound to pending under a name the gate left pending keeps
its link-reached proposal visible (showing more only widens Lance's review window).

Every case of ``tests/song_candidate_cases.py`` is seeded, one song per present file, each with
a match row naming that file: a file the case lists as a candidate shows, any other is masked.
A missing file is left out there: the candidate read's same-name part is present-only, while
the mask has never read presence (a missing same-name file's proposal shows today). The
mask's own cases pin the rest: a second name's active link is not the line's (masked), a
missing file the line's link reaches shows (no status filter), and a same-name file past the
candidate read's cap shows (no cap).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from backend.services import matching_constants
from backend.services.normalization import compute_normalized_signature
from tests.song_candidate_cases import (
    ANOTHER_NAMES_LINK,
    CANDIDATE_CASES,
    NAME,
    OTHER_NAME,
    ArtistSpec,
    CandidateCase,
    FileSpec,
)
from tests.song_candidate_cases import LinkSpec as Link
from tests.song_candidate_world_pg import CaseWorld, build_case_world

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration

SCORE = 90.0  # in the "quick review" bucket: never blocked


def _song(
    conn: Conn,
    world: CaseWorld,
    file_id: UUID,
    status: str = "needs_review",
    *,
    other_name: bool = False,
) -> UUID:
    """A song of NAME (or of OTHER_NAME) whose match row proposes *file_id*."""
    name_id = world.other_name() if other_name else world.name_id
    row = conn.execute(
        """INSERT INTO track_identities
               (broadcast_artist_id, original_title, normalized_title, normalized_signature,
                match_status)
           VALUES (%s, %s, 'lovesong', %s, %s) RETURNING id""",
        (
            name_id,
            f"Lovesong {file_id}",
            compute_normalized_signature(OTHER_NAME if other_name else NAME, f"lovesong {file_id}"),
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


def _proposed_file(shown: dict[str, Any], song: object) -> str | None:
    """The file a queued song's proposal shows, or None when the proposal is masked."""
    proposal = shown[str(song)]
    return None if proposal is None else str(proposal["library_file_id"])


# A case with no present file seeds no song here (its missing files are the next test's).
SEEDED = {
    key: case
    for key, case in CANDIDATE_CASES.items()
    if any(not spec.missing for spec in case.files.values())
}


@pytest.mark.parametrize("case", list(SEEDED.values()), ids=list(SEEDED))
def test_a_proposal_shows_when_its_file_is_a_candidate(
    client: TestClient, db_conn: Conn, case: CandidateCase
) -> None:
    world = build_case_world(db_conn, case)
    present = {label for label, spec in case.files.items() if not spec.missing}
    by_label = {label: file_id for file_id, label in world.labels.items() if label in present}
    songs = {label: _song(db_conn, world, file_id) for label, file_id in by_label.items()}
    db_conn.commit()

    shown = _shown(client)

    expected = set(case.expected) & present
    assert {label for label, song in songs.items() if shown[str(song)] is not None} == expected
    for label in expected:
        assert _proposed_file(shown, songs[label]) == str(by_label[label])


def test_another_names_link_masks_a_proposal_to_this_name(
    client: TestClient, db_conn: Conn
) -> None:
    """The mask follows the links of the line's own name. OTHER_NAME's active link reaches
    "theirs" (by tag) and "their_credit" (by credit): proposed to a song of NAME they stay
    masked, proposed to a song of OTHER_NAME they show."""
    world = build_case_world(db_conn, CANDIDATE_CASES[ANOTHER_NAMES_LINK])
    by_label = {label: file_id for file_id, label in world.labels.items()}
    to_this_name = {
        label: _song(db_conn, world, by_label[label]) for label in ("theirs", "their_credit")
    }
    to_their_name = {
        label: _song(db_conn, world, by_label[label], other_name=True)
        for label in ("theirs", "their_credit")
    }
    db_conn.commit()

    shown = _shown(client)

    assert {label: shown[str(song)] for label, song in to_this_name.items()} == {
        "theirs": None,
        "their_credit": None,
    }
    for label, song in to_their_name.items():
        assert _proposed_file(shown, song) == str(by_label[label])


def test_a_missing_link_reached_file_keeps_its_proposal(client: TestClient, db_conn: Conn) -> None:
    """No status filter: a MISSING file the name's active link reaches, by tag or by credit,
    shows as a proposal (the mask reads the link part whatever the file's status)."""
    case = CANDIDATE_CASES["a_link_reaches_missing_files_too"]
    world = build_case_world(db_conn, case)
    by_label = {label: file_id for file_id, label in world.labels.items()}
    assert all(spec.missing for spec in case.files.values())
    songs = {label: _song(db_conn, world, file_id) for label, file_id in by_label.items()}
    db_conn.commit()

    shown = _shown(client)

    assert set(songs) == set(case.expected)
    for label, song in songs.items():
        assert shown[str(song)] is not None, label
        assert _proposed_file(shown, song) == str(by_label[label])


@pytest.mark.slow
def test_a_same_name_file_beyond_the_lookup_cap_keeps_its_proposal(
    client: TestClient, db_conn: Conn
) -> None:
    """Guard (holds today). No cap: the mask is not the candidate read's capped same-name part.
    With one more same-name file than ``SONG_NAME_LOOKUP_LIMIT``, a proposal of the last file
    by id (outside the first ``SONG_NAME_LOOKUP_LIMIT`` by id) still shows."""
    world = CaseWorld(db_conn)
    db_conn.execute(
        """INSERT INTO library_files
               (file_path, file_status, format, artist_name, normalized_artist_name,
                track_title, normalized_title, duration_ms)
           SELECT 'D:/bulk/' || n || '.flac', 'present', 'flac', %s, %s,
                  'lovesong', 'lovesong', 200000
             FROM generate_series(1, %s) AS n""",
        (NAME, NAME, matching_constants.SONG_NAME_LOOKUP_LIMIT + 1),
    )
    row = db_conn.execute(
        """SELECT id FROM library_files WHERE normalized_artist_name = %s
           ORDER BY id DESC LIMIT 1""",
        (NAME,),
    ).fetchone()
    assert row is not None
    last = UUID(str(row["id"]))
    song = _song(db_conn, world, last)
    db_conn.commit()

    assert _proposed_file(_shown(client), song) == str(last)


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


def test_an_unmerge_masks_a_proposal_the_link_reached_through_the_merge(
    client: TestClient, db_conn: Conn
) -> None:
    """D9 through merges (contract.md:364-366, :370-371): the mask reads the merge group at
    request time. The name's link is to "member", merged into "root": "by_root" (tagged
    mb-root) is reached only through the merge, "by_member" (tagged mb-member) by the link's
    own artist. Once the merge row is removed, the next request masks by_root's standing
    proposal and still shows by_member's."""
    world = build_case_world(
        db_conn, CANDIDATE_CASES["a_merged_artist_reaches_through_every_member_and_names_the_root"]
    )
    by_label = {label: file_id for file_id, label in world.labels.items()}
    songs = {label: _song(db_conn, world, by_label[label]) for label in ("by_root", "by_member")}
    db_conn.commit()
    shown = _shown(client)
    for label, song in songs.items():
        assert _proposed_file(shown, song) == str(by_label[label]), label

    db_conn.execute("DELETE FROM artist_merges WHERE artist_id = %s", (world.artist_ids["member"],))
    db_conn.commit()

    shown = _shown(client)
    assert shown[str(songs["by_root"])] is None
    assert _proposed_file(shown, songs["by_member"]) == str(by_label["by_member"])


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

    assert _proposed_file(_shown(client), song) == str(reached)
