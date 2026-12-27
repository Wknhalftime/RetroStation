"""A link reopens the name's songs everywhere, and song matching is queued for the playlists
that play them (artist model phase 4.3 PR 2a, SPEC D13; AUD-R121; the coordinator's ruling on
ask 5, 2026-12-27, overruling the builder's per-playlist pick).

``artist_matching_task`` runs here for real on the test database. Its hand-offs to identity
matching are recorded, not queued: one ``(playlist,)`` per other playlist that plays a
pending song of a name the stage linked, and then the stage's own (``(playlist,)`` on an upload,
``(playlist, run_id)`` in a run), so inside a run the extras run ahead of the stage's own
identity stage, within the run's span. Every log name the stage links here is linked by the
anchor (a credit names the artist on a file of a rare played title), as in
test_linker_always_on_pg.py.

- On an upload (no run), every other playlist that plays a reopened song is queued, once,
  however many names it plays; the playlist's own stage is not queued twice. Only names that
  were pending when the stage began count: a name matched before it queues nothing.
- The extras are queued after the stage's commit: when one is made, a session apart from the
  stage's already reads the reopened song as pending.
- In a re-check run, a name that was pending when the stage began was pending at the fan-out,
  so every playlist playing it is already in the run (``playlists_with_pending_work``): the
  stage queues none of them (the work can't grow as names times playlists). A name the stage's
  own D8 reset made pending (an older run's DEFERRED_RETRY) was not, so its other playlists are
  queued.
- An extra stage carries no run id, so it reports to no run, and the run's row is as the
  stage's own hand-off leaves it.
- A refused extra enqueue is logged on the stage's task id (``identity_matching_task_enqueue_
  failed``) and refuses nothing: the reopened songs stay pending, and the next re-check finds
  their playlist (``playlists_with_pending_work`` runs even on an empty wave).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock, call
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import DictRow, dict_row

from backend.config import get_settings
from backend.db.repositories.broadcast_artists import PgBroadcastArtistRepository
from backend.db.repositories.broadcast_track_identities import PgBroadcastTrackIdentityRepository
from backend.domain.enums import TaskStatus, TaskType
from backend.services import mb_client
from backend.services.matching_recheck_service import playlists_with_pending_work
from backend.services.normalization import normalize_artist
from tests.linker_rig import credit_file, pin_link_gate, refuse_network, task_thresholds

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration

PRINCE = "0a000000-0000-4000-8000-0000000000b1"
CCR = "0a000000-0000-4000-8000-0000000000c1"


def _no_client(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("the artist task opened a MusicBrainz client")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    refuse_network(monkeypatch)
    monkeypatch.setattr(mb_client, "MusicBrainzApiClient", _no_client)


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row, autocommit=True) as connection:
        yield connection


@pytest.fixture
def handoff(migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[MagicMock]:
    """The artist task on the test database, its hand-offs recorded instead of queued."""
    monkeypatch.setenv("DATABASE_URL", migrated_db)
    get_settings.cache_clear()
    from backend.tasks import identity_matching_tasks

    recorded = MagicMock()
    monkeypatch.setattr(identity_matching_tasks, "identity_matching_task", recorded)
    yield recorded
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pin_link_gate(monkeypatch, tmp_path / "link-harness", task_thresholds())


class _Seed:
    def __init__(self, conn: Conn) -> None:
        self.conn = conn
        station = conn.execute(
            "INSERT INTO stations (call_letters, format_name) VALUES ('KQUE', 'AOR') RETURNING id"
        ).fetchone()
        assert station is not None
        self.station_id = station["id"]
        self.playlists: dict[str, UUID] = {}
        self.songs: dict[str, UUID] = {}

    def playlist(self, label: str) -> UUID:
        if label not in self.playlists:
            row = self.conn.execute(
                """INSERT INTO playlists (name, content_hash, station_id)
                   VALUES (%s, %s, %s) RETURNING id""",
                (f"{label}.csv", uuid4().hex, self.station_id),
            ).fetchone()
            assert row is not None
            self.playlists[label] = UUID(str(row["id"]))
        return self.playlists[label]

    def act(self, name: str, mbid: str, anchor_title: str) -> str:
        """A catalog artist and a file of *anchor_title* crediting it: the anchor's evidence.
        The artist's id."""
        artist_id = f"artist-{uuid4()}"
        self.conn.execute(
            """INSERT INTO artists (id, name, sort_name, normalized_name, mbid)
               VALUES (%s, %s, %s, %s, %s)""",
            (artist_id, name, name, normalize_artist(name), mbid),
        )
        credit_file(self.conn, anchor_title, artist_id)
        return artist_id

    def link(self, name_id: UUID, artist_id: str) -> None:
        """An active automatic link the name already holds (an earlier run's)."""
        self.conn.execute(
            """INSERT INTO log_name_links
                   (id, broadcast_artist_id, artist_id, state, origin, strength, evidence,
                    created_at, updated_at)
               VALUES (%s, %s, %s, 'active', 'automatic', 100, %s,
                       '2026-11-01T08:00:00Z', '2026-11-01T08:00:00Z')""",
            (uuid4(), name_id, artist_id, json.dumps({"version": 0, "tier": "evidence"})),
        )

    def name(self, spelling: str, status: str = "pending", reason: str | None = None) -> UUID:
        row = self.conn.execute(
            """INSERT INTO broadcast_artists
                   (original_name, normalized_name, match_status, reason_code)
               VALUES (%s, %s, %s, %s) RETURNING id""",
            (spelling, normalize_artist(spelling), status, reason),
        ).fetchone()
        assert row is not None
        return UUID(str(row["id"]))

    def line(
        self,
        name_id: UUID,
        title: str,
        *playlists: str,
        status: str = "pending",
        reason: str | None = None,
    ) -> UUID:
        """The name's line of *title*, played once on each of *playlists*."""
        row = self.conn.execute(
            """INSERT INTO track_identities
                   (broadcast_artist_id, original_title, normalized_title, normalized_signature,
                    match_status, reason_code)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
            (name_id, title, title.lower(), uuid4().hex, status, reason),
        ).fetchone()
        assert row is not None
        line_id = UUID(str(row["id"]))
        for label in playlists:
            self.conn.execute(
                """INSERT INTO play_events (identity_id, playlist_id, played_at)
                   VALUES (%s, %s, '2026-11-01T08:00:00Z')""",
                (line_id, self.playlist(label)),
            )
        self.songs[title] = line_id
        return line_id

    def status(self, title: str) -> tuple[str, str | None]:
        row = self.conn.execute(
            "SELECT match_status, reason_code FROM track_identities WHERE id = %s",
            (self.songs[title],),
        ).fetchone()
        assert row is not None
        return row["match_status"], row["reason_code"]

    def name_status(self, name_id: UUID) -> str:
        row = self.conn.execute(
            "SELECT match_status FROM broadcast_artists WHERE id = %s", (name_id,)
        ).fetchone()
        assert row is not None
        return str(row["match_status"])

    def open_run(self, stages: int) -> str:
        run_id = uuid4().hex
        data = {"processed": 0, "total": 0, "stages_left": stages, "stages_failed": 0}
        self.conn.execute(
            """INSERT INTO progress_tracking
                   (task_id, task_type, status, progress_data, started_at, updated_at)
               VALUES (%s, %s, %s, %s, now(), now())""",
            (run_id, TaskType.MATCHING.value, TaskStatus.RUNNING.value, json.dumps(data)),
        )
        return run_id

    def run_row(self, run_id: str) -> tuple[str, int, int]:
        row = self.conn.execute(
            """SELECT status, (progress_data->>'stages_left')::int AS stages_left,
                      (progress_data->>'stages_failed')::int AS stages_failed
                 FROM progress_tracking WHERE task_id = %s""",
            (run_id,),
        ).fetchone()
        assert row is not None
        return str(row["status"]), int(row["stages_left"]), int(row["stages_failed"])

    def fan_out(self) -> set[UUID]:
        """What a re-check would fan out to now, even on an empty wave."""
        return playlists_with_pending_work(
            PgBroadcastArtistRepository(self.conn), PgBroadcastTrackIdentityRepository(self.conn)
        )


@pytest.fixture
def seed(conn: Conn) -> _Seed:
    return _Seed(conn)


def _prince(seed: _Seed, status: str = "pending", reason: str | None = None) -> UUID:
    """PRINCE, linked by the anchor: Purple Rain, played on A, is on a file crediting Prince."""
    seed.act("Prince", PRINCE, "Purple Rain")
    name_id = seed.name("PRINCE", status, reason)
    seed.line(name_id, "Purple Rain", "A")
    return name_id


def _artist_stage(seed: _Seed, run_id: str | None = None) -> None:
    from backend.tasks.artist_matching_tasks import artist_matching_task

    args = (str(seed.playlist("A")),) if run_id is None else (str(seed.playlist("A")), run_id)
    artist_matching_task.call_local(*args)


def test_an_upload_queues_the_other_playlists_that_play_a_reopened_song(
    seed: _Seed, handoff: MagicMock
) -> None:
    """PRINCE's Kiss, rejected earlier and played only on B, is reopened by the link on A's
    upload, so song matching is queued for B too (no run id), ahead of A's own hand-off,
    which is not repeated."""
    name_id = _prince(seed)
    seed.line(name_id, "Kiss", "B", status="auto_rejected", reason="NO_CANDIDATES")

    _artist_stage(seed)

    assert seed.name_status(name_id) == "auto_matched"
    assert seed.status("Kiss") == ("pending", None)
    assert handoff.call_args_list == [
        call(str(seed.playlist("B"))),
        call(str(seed.playlist("A"))),
    ]


def test_the_extra_enqueue_comes_after_the_stages_commit(seed: _Seed, handoff: MagicMock) -> None:
    """The coordinator's ruling on ask 5 (2026-12-27): song matching for the other
    playlists is queued after the stage's
    commit. When B's hand-off is made, the test's own session (autocommit, apart from the
    stage's connection) already reads PRINCE's reopened Kiss as pending, so B's identity stage
    will find it."""
    name_id = _prince(seed)
    seed.line(name_id, "Kiss", "B", status="auto_rejected", reason="NO_CANDIDATES")
    for_b = (str(seed.playlist("B")),)
    seen_at_enqueue: list[tuple[str, str | None]] = []

    def read_kiss(*args: object) -> None:
        if args == for_b:
            seen_at_enqueue.append(seed.status("Kiss"))

    handoff.side_effect = read_kiss

    _artist_stage(seed)

    assert seen_at_enqueue == [("pending", None)]


def test_a_playlist_playing_two_reopened_names_is_queued_once(
    seed: _Seed, handoff: MagicMock
) -> None:
    """PRINCE and CREEDENCE CLEARWATER REVIVAL are both linked on A's upload, and both have a
    reopened song on B: B is queued once."""
    prince = _prince(seed)
    seed.line(prince, "Kiss", "B", status="needs_review", reason="LOW_CONFIDENCE")
    seed.act("Creedence Clearwater Revival", CCR, "Proud Mary")
    ccr = seed.name("CREEDENCE CLEARWATER REVIVAL")
    seed.line(ccr, "Proud Mary", "A")
    seed.line(ccr, "Fortunate Son", "B", status="auto_rejected", reason="NO_CANDIDATES")

    _artist_stage(seed)

    assert seed.name_status(ccr) == "auto_matched"
    assert (seed.status("Kiss"), seed.status("Fortunate Son")) == (("pending", None),) * 2
    assert handoff.call_args_list == [
        call(str(seed.playlist("B"))),
        call(str(seed.playlist("A"))),
    ]


def test_an_upload_doesnt_queue_for_a_name_matched_before_the_stage(
    seed: _Seed, handoff: MagicMock
) -> None:
    """Only names pending when the stage began count. CREEDENCE CLEARWATER REVIVAL was linked
    by an earlier run; its new Proud Mary on A and its pending Fortunate Son on C are not the
    stage's doing, so C isn't queued. PRINCE, linked now, queues B for his reopened Kiss."""
    prince = _prince(seed)
    seed.line(prince, "Kiss", "B", status="auto_rejected", reason="NO_CANDIDATES")
    ccr_artist = seed.act("Creedence Clearwater Revival", CCR, "Proud Mary")
    ccr = seed.name("CREEDENCE CLEARWATER REVIVAL", status="auto_matched")
    seed.link(ccr, ccr_artist)
    seed.line(ccr, "Proud Mary", "A")
    seed.line(ccr, "Fortunate Son", "C")

    _artist_stage(seed)

    assert seed.name_status(prince) == "auto_matched"
    assert seed.status("Fortunate Son") == ("pending", None)
    assert handoff.call_args_list == [
        call(str(seed.playlist("B"))),
        call(str(seed.playlist("A"))),
    ]


def test_a_song_lance_rejected_queues_nothing(seed: _Seed, handoff: MagicMock) -> None:
    """D15(a): the link leaves PRINCE's manual_rejected Kiss as it is, so B, which plays only
    that song, has no pending work and isn't queued. Guard (holds today): the gate links
    PRINCE, today's stage rewinds nothing and makes only its own hand-off."""
    name_id = _prince(seed)
    seed.line(name_id, "Kiss", "B", status="manual_rejected", reason="USER_UNMATCHED")

    _artist_stage(seed)

    assert seed.name_status(name_id) == "auto_matched"
    assert seed.status("Kiss") == ("manual_rejected", "USER_UNMATCHED")
    assert handoff.call_args_list == [call(str(seed.playlist("A")))]


def test_a_run_doesnt_queue_a_playlist_already_in_its_fan_out(
    seed: _Seed, handoff: MagicMock
) -> None:
    """PRINCE was pending when the re-check fanned out, so B, which plays his Kiss, is in the
    run already. A's stage reopens Kiss but queues only its own hand-off, with the run id."""
    name_id = _prince(seed)
    seed.line(name_id, "Kiss", "B", status="auto_rejected", reason="NO_CANDIDATES")
    assert seed.fan_out() >= {seed.playlist("A"), seed.playlist("B")}
    run_id = seed.open_run(stages=2)

    _artist_stage(seed, run_id)

    assert seed.status("Kiss") == ("pending", None)
    assert handoff.call_args_list == [call(str(seed.playlist("A")), run_id)]


def test_a_run_queues_the_other_playlists_of_a_name_its_own_reset_made_pending(
    seed: _Seed, handoff: MagicMock
) -> None:
    """D8: PRINCE was left needs_review / DEFERRED_RETRY by an older run, so the re-check didn't
    fan out to B for him. A's stage resets him, the linker links him, his Kiss on B is
    reopened, and B is queued with no run id. The run's row is as the stage's own hand-off
    leaves it: the stage is handed on, nothing failed, and the extra stage reports to no run."""
    name_id = _prince(seed, status="needs_review", reason="DEFERRED_RETRY")
    seed.line(name_id, "Kiss", "B", status="auto_rejected", reason="NO_CANDIDATES")
    run_id = seed.open_run(stages=1)

    _artist_stage(seed, run_id)

    assert seed.name_status(name_id) == "auto_matched"
    assert seed.status("Kiss") == ("pending", None)
    assert handoff.call_args_list == [
        call(str(seed.playlist("B"))),
        call(str(seed.playlist("A")), run_id),
    ]
    assert seed.run_row(run_id) == (TaskStatus.RUNNING.value, 1, 0)


def test_a_refused_extra_enqueue_is_logged_and_the_next_recheck_finds_the_songs(
    seed: _Seed, handoff: MagicMock
) -> None:
    """The extra enqueue for B is refused (the queue's storage fails): it is logged on the
    stage's task id, the stage's own hand-off stands, Kiss stays pending, and a re-check with
    an empty wave fans out to B."""
    name_id = _prince(seed)
    seed.line(name_id, "Kiss", "B", status="auto_rejected", reason="NO_CANDIDATES")
    handoff.side_effect = [sqlite3.OperationalError("database is locked"), None]

    _artist_stage(seed)

    assert handoff.call_args_list == [
        call(str(seed.playlist("B"))),
        call(str(seed.playlist("A"))),
    ]
    assert seed.status("Kiss") == ("pending", None)
    logged = seed.conn.execute(
        "SELECT level FROM system_logs WHERE message = 'identity_matching_task_enqueue_failed'"
    ).fetchall()
    assert [row["level"] for row in logged] == ["ERROR"]
    assert seed.playlist("B") in seed.fan_out()
