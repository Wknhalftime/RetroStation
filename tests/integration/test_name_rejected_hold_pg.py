"""Acceptance on PostgreSQL: a rejected name's song is held for review, and the hold is sticky
(artist model phase 4.3 R-1; AUD-R120; Lance 2026-12-24: "Hold for review", then "Do the
recommended").

The identity task runs here for real on the test database, with a MusicBrainz client that
fails on any call, and the re-check's rewind (``rewind_wave``) runs on the Pg repositories,
in both scopes (Re-run Matching's, which is every name, and a changed wave naming the name):

- under an auto_rejected or a manual_rejected name, a line the run would auto-match is held
  for review with its file and score, and stays so through a re-check and the run after it:
  the re-check does not rewind it and song matching does not decide it again. The name's other
  lines are rewound and decided as before. An auto_rejected name itself still rewinds to
  pending; a manual_rejected name never does;
- once the name is auto_matched or manual_matched, the next re-check rewinds the held song to
  pending, its reason cleared, for Tier 1;
- whole-name Reject's same-name auto-match stays on air under the manual_rejected name, through
  a re-check and a run: the hold only stops new auto-matches (phase 1b);
- whole-name Reject auto-rejects a held song, which is not a decision on the song: a re-check
  rewinds it and the run holds it again, under the now manual_rejected name;
- deleting a held song's missing file keeps it held, without its file, through a re-check and
  the run after it (Lance 2026-12-24: "Keep the hold (Recommended)");
- the rewind's held test is NULL-safe: a song in review with no reason is still rewound.

Matching the name by hand releases the held song at once (``test_queue_held_songs.py``). That
rollback_0061 clears the reason is tested with the other rollback_0061 cases, in the file
AUD-R109 allows to name it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import nullcontext
from typing import Any, NoReturn
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import DictRow, dict_row

from backend.config import get_settings
from backend.db.repositories.broadcast_artists import PgBroadcastArtistRepository
from backend.db.repositories.broadcast_track_identities import PgBroadcastTrackIdentityRepository
from backend.domain.library import MissingFileDeletion, MissingFileSelection
from backend.services.artist_resolution_service import reject_by_hand
from backend.services.matching_recheck_service import rewind_wave
from backend.services.missing_file_reconciliation_service import delete_missing_files
from backend.services.normalization import normalize_artist
from backend.services.repository_factory import (
    RepositoryFactory,
    artist_resolution_repos,
    reconciliation_repos,
)
from tests.linker_rig import refuse_network

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration

HELD = ("needs_review", "NAME_REJECTED")
SCOPES = {"all": None, "changed": {"gone band"}}


class _NoMusicBrainz:
    """A MusicBrainz client no stage may call: any call fails the test."""

    live_fetches = 0
    cache_hits = 0

    def __getattr__(self, name: str) -> NoReturn:
        raise AssertionError(f"a stage reached MusicBrainz ({name})")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    refuse_network(monkeypatch)


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row, autocommit=True) as connection:
        yield connection


@pytest.fixture
def identity_task(migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The real identity task on the test database, its MusicBrainz client failing on any call."""
    monkeypatch.setenv("DATABASE_URL", migrated_db)
    get_settings.cache_clear()
    from backend.tasks import identity_matching_tasks

    monkeypatch.setattr(
        identity_matching_tasks,
        "MusicBrainzApiClient",
        lambda *_a, **_k: nullcontext(_NoMusicBrainz()),
    )
    yield identity_matching_tasks.identity_matching_task
    get_settings.cache_clear()


class _Seed:
    def __init__(self, conn: Conn) -> None:
        self.conn = conn
        station = conn.execute(
            "INSERT INTO stations (call_letters, format_name) VALUES ('KHLD', 'AOR') RETURNING id"
        ).fetchone()
        assert station is not None
        playlist = conn.execute(
            """INSERT INTO playlists (name, content_hash, station_id)
               VALUES ('log.csv', %s, %s) RETURNING id""",
            (uuid4().hex, station["id"]),
        ).fetchone()
        assert playlist is not None
        self.playlist_id = UUID(str(playlist["id"]))

    def tagged_file(self, artist_name: str, title: str) -> None:
        """A present file tagged *artist_name* / *title*, credited to no catalog artist."""
        self.conn.execute(
            """INSERT INTO library_files
                   (file_path, file_status, track_title, normalized_title, artist_name,
                    normalized_artist_name, format, duration_ms)
               VALUES (%s, 'present', %s, %s, %s, %s, 'flac', 200000)""",
            (
                f"D:/music/{uuid4()}.flac",
                title,
                title.lower(),
                artist_name,
                normalize_artist(artist_name),
            ),
        )

    def name(self, spelling: str, status: str, *titles: str) -> UUID:
        """A log name with *status* that played each of *titles* once, each a pending line."""
        row = self.conn.execute(
            """INSERT INTO broadcast_artists (original_name, normalized_name, match_status)
               VALUES (%s, %s, %s) RETURNING id""",
            (spelling, normalize_artist(spelling), status),
        ).fetchone()
        assert row is not None
        name_id = UUID(str(row["id"]))
        for title in titles:
            line = self.conn.execute(
                """INSERT INTO track_identities
                       (broadcast_artist_id, original_title, normalized_title,
                        normalized_signature)
                   VALUES (%s, %s, %s, %s) RETURNING id""",
                (name_id, title, title.lower(), uuid4().hex),
            ).fetchone()
            assert line is not None
            self.conn.execute(
                """INSERT INTO play_events (identity_id, playlist_id, played_at)
                   VALUES (%s, %s, '2026-11-01T08:00:00Z')""",
                (line["id"], self.playlist_id),
            )
        return name_id

    def decide_line(self, name_id: UUID, title: str, status: str, reason: str | None) -> None:
        self.conn.execute(
            """UPDATE track_identities SET match_status = %s, reason_code = %s
               WHERE broadcast_artist_id = %s AND original_title = %s""",
            (status, reason, name_id, title),
        )

    def decide_name(self, name_id: UUID, status: str) -> None:
        self.conn.execute(
            "UPDATE broadcast_artists SET match_status = %s WHERE id = %s", (status, name_id)
        )

    def delete_missing_file(self, title: str) -> MissingFileDeletion:
        """Library › Missing Files' delete of the file tagged *title*, once a scan found it gone."""
        row = self.conn.execute(
            """UPDATE library_files SET file_status = 'missing'
               WHERE track_title = %s RETURNING id""",
            (title,),
        ).fetchone()
        assert row is not None
        repos = RepositoryFactory(self.conn)
        return delete_missing_files(
            MissingFileSelection(ids=(UUID(str(row["id"])),)),
            reconciliation_repos(repos),
            repos.broadcast_identities,
        )

    def re_check(self, scope: str) -> None:
        """The re-check's rewind, as Re-run Matching (every name) or a changed wave runs it."""
        rewind_wave(
            SCOPES[scope],
            PgBroadcastArtistRepository(self.conn),
            PgBroadcastTrackIdentityRepository(self.conn),
        )

    # --- reading ------------------------------------------------------------------------------

    def status(self, name_id: UUID) -> str:
        row = self.conn.execute(
            "SELECT match_status FROM broadcast_artists WHERE id = %s", (name_id,)
        ).fetchone()
        assert row is not None
        return str(row["match_status"])

    def lines(self, name_id: UUID) -> dict[str, tuple[str, str | None]]:
        rows = self.conn.execute(
            """SELECT original_title, match_status, reason_code FROM track_identities
               WHERE broadcast_artist_id = %s""",
            (name_id,),
        ).fetchall()
        return {r["original_title"]: (r["match_status"], r["reason_code"]) for r in rows}

    def tier(self, name_id: UUID, title: str) -> str | None:
        row = self.conn.execute(
            """SELECT match_tier FROM track_identities
               WHERE broadcast_artist_id = %s AND original_title = %s""",
            (name_id, title),
        ).fetchone()
        assert row is not None
        return None if row["match_tier"] is None else str(row["match_tier"])

    def suggested(self, name_id: UUID, title: str) -> list[tuple[str, float]]:
        rows = self.conn.execute(
            """SELECT lf.track_title, m.confidence_score FROM matches m
               JOIN track_identities ti ON ti.id = m.identity_id
               JOIN library_files lf ON lf.id = m.library_file_id
               WHERE ti.broadcast_artist_id = %s AND ti.original_title = %s""",
            (name_id, title),
        ).fetchall()
        return [(r["track_title"], float(r["confidence_score"])) for r in rows]


@pytest.fixture
def seed(conn: Conn) -> _Seed:
    return _Seed(conn)


def _gone_band(seed: _Seed, status: str) -> UUID:
    """GONE BAND with *status*: its tagged file holds First Light, which song matching would
    auto-match; Quartz Mountain Waltz shares no word with any of its titles, so it is rejected
    under the floor."""
    seed.tagged_file("Gone Band", "First Light")
    return seed.name("GONE BAND", status, "First Light", "Quartz Mountain Waltz")


@pytest.mark.parametrize("scope", list(SCOPES))
@pytest.mark.parametrize(
    ("status", "after"),
    [("auto_rejected", "pending"), ("manual_rejected", "manual_rejected")],
)
def test_a_held_song_stays_in_review_through_a_re_check_and_the_run_after_it(
    seed: _Seed, identity_task: Any, status: str, after: str, scope: str
) -> None:
    name_id = _gone_band(seed, status)

    identity_task.call_local(str(seed.playlist_id))

    assert seed.lines(name_id)["First Light"] == HELD
    assert seed.tier(name_id, "First Light") == "local_file_fuzzy"
    assert seed.suggested(name_id, "First Light") == [("First Light", 100.0)]
    assert seed.lines(name_id)["Quartz Mountain Waltz"][0] == "auto_rejected"

    seed.re_check(scope)

    assert seed.lines(name_id) == {
        "First Light": HELD,
        "Quartz Mountain Waltz": ("pending", None),
    }
    assert seed.suggested(name_id, "First Light") == [("First Light", 100.0)]
    assert seed.status(name_id) == after

    identity_task.call_local(str(seed.playlist_id))

    lines = seed.lines(name_id)
    assert lines["First Light"] == HELD
    assert seed.suggested(name_id, "First Light") == [("First Light", 100.0)]
    assert lines["Quartz Mountain Waltz"][0] == "auto_rejected"
    assert seed.status(name_id) == after


@pytest.mark.parametrize("scope", list(SCOPES))
@pytest.mark.parametrize("matched", ["auto_matched", "manual_matched"])
def test_once_its_name_is_matched_the_re_check_releases_the_held_song(
    seed: _Seed, identity_task: Any, matched: str, scope: str
) -> None:
    """The name was linked (or matched by hand) after the hold: the next re-check whose wave
    includes it rewinds the held song as any undecided song, its reason and tier cleared, for
    Tier 1 to decide under the matched name."""
    name_id = _gone_band(seed, "auto_rejected")
    identity_task.call_local(str(seed.playlist_id))
    assert seed.lines(name_id)["First Light"] == HELD

    seed.decide_name(name_id, matched)
    seed.re_check(scope)

    assert seed.lines(name_id)["First Light"] == ("pending", None)
    assert seed.tier(name_id, "First Light") is None
    assert seed.status(name_id) == matched


def test_a_manual_rejected_names_same_name_match_stays_on_air(
    seed: _Seed, identity_task: Any
) -> None:
    """Ruling (2): whole-name Reject keeps First Light on air, auto-matched to the name's own
    file (phase 1b's same-name keep, through ``reject_by_hand``). It stays so through a
    re-check and a run. Second Light, whose file arrives after the Reject, is one song
    matching would now auto-match, so it is held instead."""
    seed.tagged_file("Gone Band", "First Light")
    name_id = seed.name("GONE BAND", "needs_review", "First Light", "Second Light")
    identity_task.call_local(str(seed.playlist_id))
    assert seed.lines(name_id)["First Light"] == ("auto_matched", None)

    reject_by_hand(name_id, artist_resolution_repos(RepositoryFactory(seed.conn)))

    assert seed.status(name_id) == "manual_rejected"
    assert seed.lines(name_id)["First Light"] == ("auto_matched", None)

    seed.tagged_file("Gone Band", "Second Light")
    seed.re_check("all")
    identity_task.call_local(str(seed.playlist_id))

    assert seed.lines(name_id) == {
        "First Light": ("auto_matched", None),
        "Second Light": HELD,
    }
    assert seed.status(name_id) == "manual_rejected"


def test_rejecting_the_name_by_hand_takes_a_held_song_out_and_a_re_check_holds_it_again(
    seed: _Seed, identity_task: Any
) -> None:
    """Reject on the whole name (phase 1b) auto-rejects the held song, its reason kept: that is
    not a decision on the song, so a re-check rewinds it as any undecided song, and the run
    holds it again under the now manual_rejected name, back in review."""
    name_id = _gone_band(seed, "auto_rejected")
    identity_task.call_local(str(seed.playlist_id))
    assert seed.lines(name_id)["First Light"] == HELD

    reject_by_hand(name_id, artist_resolution_repos(RepositoryFactory(seed.conn)))

    assert seed.status(name_id) == "manual_rejected"
    assert seed.lines(name_id)["First Light"] == ("auto_rejected", "NAME_REJECTED")

    seed.re_check("all")

    assert seed.lines(name_id)["First Light"] == ("pending", None)

    identity_task.call_local(str(seed.playlist_id))

    assert seed.lines(name_id)["First Light"] == HELD
    assert seed.suggested(name_id, "First Light") == [("First Light", 100.0)]
    assert seed.status(name_id) == "manual_rejected"


@pytest.mark.parametrize("scope", list(SCOPES))
@pytest.mark.parametrize(
    ("status", "after"),
    [("auto_rejected", "pending"), ("manual_rejected", "manual_rejected")],
)
def test_deleting_a_held_songs_missing_file_keeps_it_held_through_a_re_check_and_a_run(
    seed: _Seed, identity_task: Any, status: str, after: str, scope: str
) -> None:
    """Ruling 3a (Lance 2026-12-24: "Keep the hold (Recommended)"): deleting the held song's
    missing file (Library › Missing Files) decides nothing about the song. The delete releases
    its match, and the song stays held, needs_review / NAME_REJECTED without a file or tier,
    through a re-check and the run after it, under an auto_rejected name and a manual_rejected
    one. Without the hold the song would be back in review as LIBRARY_FILE_REMOVED, which the
    re-check rewinds and the run decides unheld."""
    name_id = _gone_band(seed, status)
    identity_task.call_local(str(seed.playlist_id))
    assert seed.lines(name_id)["First Light"] == HELD

    deletion = seed.delete_missing_file("First Light")

    assert (deletion.deleted, deletion.matches_released) == (1, 1)
    assert seed.lines(name_id)["First Light"] == HELD
    assert seed.tier(name_id, "First Light") is None
    assert seed.suggested(name_id, "First Light") == []

    seed.re_check(scope)

    assert seed.lines(name_id)["First Light"] == HELD
    assert seed.status(name_id) == after

    identity_task.call_local(str(seed.playlist_id))

    assert seed.lines(name_id)["First Light"] == HELD
    assert seed.suggested(name_id, "First Light") == []
    assert seed.status(name_id) == after


def test_the_rewind_rewinds_every_undecided_song_but_the_held_one(seed: _Seed) -> None:
    """The rewind's held test is NULL-safe: a song in review with no reason is still rewound,
    as are one in review for another reason and one Reject Artist rejected (its reason kept)."""
    name_id = seed.name(
        "GONE BAND", "auto_rejected", "Held", "No Reason", "Low Confidence", "Rejected"
    )
    seed.decide_line(name_id, "Held", "needs_review", "NAME_REJECTED")
    seed.decide_line(name_id, "No Reason", "needs_review", None)
    seed.decide_line(name_id, "Low Confidence", "needs_review", "LOW_CONFIDENCE")
    seed.decide_line(name_id, "Rejected", "auto_rejected", "NAME_REJECTED")

    rewound = PgBroadcastTrackIdentityRepository(seed.conn).rewind_undecided([name_id])

    assert rewound == 3
    assert seed.lines(name_id) == {
        "Held": HELD,
        "No Reason": ("pending", None),
        "Low Confidence": ("pending", None),
        "Rejected": ("pending", None),
    }
