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
  their playlist (``playlists_with_pending_work`` runs even on an empty wave). That holds in a
  run too (the run's row is untouched), and for each of several other playlists.
- On an upload the start set includes the names the stage's own D8 reset made pending; a name
  the stage leaves manual_matched (a manual link it already holds, section (j)) counts like an
  auto_matched one; a name the stage leaves unmatched queues nothing.
- Both reads run on the stage's connection before its commit: a failing read fails the stage,
  rolled back, with no hand-off at all.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, call
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import DictRow, dict_row

from backend.config import get_settings
from backend.db.repositories.broadcast_artists import PgBroadcastArtistRepository
from backend.db.repositories.broadcast_track_identities import PgBroadcastTrackIdentityRepository
from backend.domain.broadcast import BroadcastArtist, BroadcastStorageError
from backend.domain.enums import LogCategory, TaskStatus, TaskType
from backend.services import mb_client
from backend.services.artist_matching_service import ArtistMatchingRepos
from backend.services.matching_progress import NO_PROGRESS, MatchingProgress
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

    def link(self, name_id: UUID, artist_id: str, *, origin: str = "automatic") -> None:
        """An active link the name already holds: an earlier run's (``automatic``), or one
        made by hand (``manual``, its evidence as the Resolution Center stores it)."""
        evidence: dict[str, object] = (
            {"version": 0, "tier": "manual", "score": 1.0}
            if origin == "manual"
            else {"version": 0, "tier": "evidence"}
        )
        self.conn.execute(
            """INSERT INTO log_name_links
                   (id, broadcast_artist_id, artist_id, state, origin, strength, evidence,
                    created_at, updated_at)
               VALUES (%s, %s, %s, 'active', %s, 100, %s,
                       '2026-11-01T08:00:00Z', '2026-11-01T08:00:00Z')""",
            (uuid4(), name_id, artist_id, origin, json.dumps(evidence)),
        )

    def links_of(self, name_id: UUID) -> int:
        """How many log_name_links rows the name holds, any state."""
        row = self.conn.execute(
            "SELECT count(*) AS n FROM log_name_links WHERE broadcast_artist_id = %s", (name_id,)
        ).fetchone()
        assert row is not None
        return int(row["n"])

    def enqueue_failures(self) -> list[tuple[str, str | None]]:
        """Each ``identity_matching_task_enqueue_failed`` system log: its level and trace id."""
        rows = self.conn.execute(
            """SELECT level, trace_id FROM system_logs
                WHERE message = 'identity_matching_task_enqueue_failed'"""
        ).fetchall()
        return [(str(row["level"]), row["trace_id"]) for row in rows]

    def matching_rows(self) -> list[str]:
        """The status of each matching progress_tracking row."""
        rows = self.conn.execute(
            "SELECT status FROM progress_tracking WHERE task_type = %s",
            (TaskType.MATCHING.value,),
        ).fetchall()
        return [str(row["status"]) for row in rows]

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


def test_a_refused_extra_enqueue_in_a_run_leaves_the_run_row_untouched(
    seed: _Seed, handoff: MagicMock
) -> None:
    """contract.md:131-137 (D13, AUD-R121): an extra enqueue goes through enqueue_or_log with
    no on_failure, so a refused one refuses nothing. In a run, PRINCE (an older run's
    DEFERRED_RETRY, reset by A's stage) is linked and his Kiss on B reopened; B's extra
    enqueue is refused and logged, A's own hand-off with the run id still runs, and the run's
    row is as a handed-on stage leaves it: nothing finished, nothing failed."""
    name_id = _prince(seed, status="needs_review", reason="DEFERRED_RETRY")
    seed.line(name_id, "Kiss", "B", status="auto_rejected", reason="NO_CANDIDATES")
    run_id = seed.open_run(stages=1)
    handoff.side_effect = [sqlite3.OperationalError("database is locked"), None]

    _artist_stage(seed, run_id)

    assert handoff.call_args_list == [
        call(str(seed.playlist("B"))),
        call(str(seed.playlist("A")), run_id),
    ]
    assert seed.run_row(run_id) == (TaskStatus.RUNNING.value, 1, 0)
    assert [level for level, _trace in seed.enqueue_failures()] == ["ERROR"]
    assert seed.status("Kiss") == ("pending", None)


def test_a_refused_extra_enqueue_doesnt_stop_the_next_playlists(
    seed: _Seed, handoff: MagicMock
) -> None:
    """contract.md:86-90, :132-135 (D13, AUD-R121): each other playlist that plays a reopened
    song is queued on its own, once. PRINCE's Kiss is on B and his 1999 on C; the first extra
    enqueue is refused, and the other playlist is still queued, each call for its own playlist
    (the order of B and C follows their ids), then A's own hand-off."""
    prince = _prince(seed)
    seed.line(prince, "Kiss", "B", status="auto_rejected", reason="NO_CANDIDATES")
    seed.line(prince, "1999", "C", status="needs_review", reason="LOW_CONFIDENCE")
    handoff.side_effect = [sqlite3.OperationalError("database is locked"), None, None]

    _artist_stage(seed)

    calls = handoff.call_args_list
    assert len(calls) == 3
    assert {c.args for c in calls[:2]} == {
        (str(seed.playlist("B")),),
        (str(seed.playlist("C")),),
    }
    assert calls[2] == call(str(seed.playlist("A")))
    assert [level for level, _trace in seed.enqueue_failures()] == ["ERROR"]
    assert (seed.status("Kiss"), seed.status("1999")) == (("pending", None),) * 2


def test_an_upload_counts_a_name_its_own_reset_made_pending(
    seed: _Seed, handoff: MagicMock
) -> None:
    """contract.md:92-94, :118-119 (D13, D8, AUD-R121): on an upload the start set is every
    name pending when the stage began, after the D8 reset. PRINCE was an older run's
    DEFERRED_RETRY; A's stage resets him, the linker links him, his Kiss on B is reopened, and
    B is queued ahead of A's own hand-off."""
    name_id = _prince(seed, status="needs_review", reason="DEFERRED_RETRY")
    seed.line(name_id, "Kiss", "B", status="auto_rejected", reason="NO_CANDIDATES")

    _artist_stage(seed)

    assert seed.name_status(name_id) == "auto_matched"
    assert seed.status("Kiss") == ("pending", None)
    assert handoff.call_args_list == [
        call(str(seed.playlist("B"))),
        call(str(seed.playlist("A"))),
    ]


def test_a_name_left_manual_matched_queues_its_other_playlists(
    seed: _Seed, handoff: MagicMock
) -> None:
    """contract.md:26-28, :92-94, :124-126 and section (j) (D13, AUD-R121): "matched" is
    NAME_MATCHED_STATUSES, manual_matched included. PRINCE is pending but already holds an
    active manual link to Prince: the linker writes no link (C18), the name is written
    manual_matched, and that reopens his held Kiss on B, so B is queued."""
    artist_id = seed.act("Prince", PRINCE, "Purple Rain")
    name_id = seed.name("PRINCE")
    seed.line(name_id, "Purple Rain", "A")
    seed.link(name_id, artist_id, origin="manual")
    seed.line(name_id, "Kiss", "B", status="needs_review", reason="NAME_REJECTED")

    _artist_stage(seed)

    assert seed.name_status(name_id) == "manual_matched"
    assert seed.status("Kiss") == ("pending", None)
    assert handoff.call_args_list == [
        call(str(seed.playlist("B"))),
        call(str(seed.playlist("A"))),
    ]


def test_a_name_the_stage_leaves_unmatched_queues_nothing(seed: _Seed, handoff: MagicMock) -> None:
    """contract.md:89-94, :124-126 (D13, AUD-R121): only the start set's names that are matched
    once the stage has written are asked for their playlists. ZZZYX QWERTY, pending beside
    PRINCE, has no cached search and waits (needs_review); its pending Elsewhere on C queues
    nothing. PRINCE, linked, queues B."""
    prince = _prince(seed)
    seed.line(prince, "Kiss", "B", status="auto_rejected", reason="NO_CANDIDATES")
    nothing = seed.name("ZZZYX QWERTY")
    seed.line(nothing, "Nothing Here", "A")
    seed.line(nothing, "Elsewhere", "C")

    _artist_stage(seed)

    assert seed.name_status(nothing) == "needs_review"
    assert handoff.call_args_list == [
        call(str(seed.playlist("B"))),
        call(str(seed.playlist("A"))),
    ]


_PRE_COMMIT_READS = ("get_by_ids", "playlists_with_pending_songs")


def _fail_reads_after_matching(monkeypatch: pytest.MonkeyPatch, read: str) -> None:
    """Make *read* raise BroadcastStorageError once the stage's ``match_artists_for_playlist``
    has returned (contract.md:124-130). Before that, ``get_by_ids`` answers as usual, so a build
    that also reads it earlier still reaches the read-back, and only the read-back fails."""
    import backend.tasks.artist_matching_tasks as artist_matching_tasks

    real_match = artist_matching_tasks.match_artists_for_playlist
    real_get_by_ids = PgBroadcastArtistRepository.get_by_ids
    stage_matched: list[UUID] = []

    def match_then_note(
        playlist_id: UUID, repos: ArtistMatchingRepos, progress: MatchingProgress = NO_PROGRESS
    ) -> None:
        real_match(playlist_id=playlist_id, repos=repos, progress=progress)
        stage_matched.append(playlist_id)

    def get_by_ids(self: PgBroadcastArtistRepository, ids: list[UUID]) -> list[BroadcastArtist]:
        if stage_matched:
            raise BroadcastStorageError("boom")
        return real_get_by_ids(self, ids)

    def playlists_with_pending_songs(
        _self: PgBroadcastTrackIdentityRepository, _broadcast_artist_ids: Collection[UUID]
    ) -> set[UUID]:
        raise BroadcastStorageError("boom")

    monkeypatch.setattr(artist_matching_tasks, "match_artists_for_playlist", match_then_note)
    if read == "get_by_ids":
        monkeypatch.setattr(PgBroadcastArtistRepository, "get_by_ids", get_by_ids)
    else:
        monkeypatch.setattr(
            PgBroadcastTrackIdentityRepository,
            "playlists_with_pending_songs",
            playlists_with_pending_songs,
        )


@pytest.mark.parametrize("read", _PRE_COMMIT_READS)
def test_a_failing_playlists_read_fails_the_stage_and_rolls_it_back(
    seed: _Seed, handoff: MagicMock, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    """contract.md:26-30, :124-130 (D13, AUD-R121): the rewind and both reads (the
    ``get_by_ids`` read-back of the start set, then playlists_with_pending_songs) run on the
    stage's connection after ``match_artists_for_playlist`` and before its single commit, and
    a failing read fails the stage like any stage error. Each read in turn raises once the
    stage has matched: the stage fails (a FAILED matching row), its transaction is rolled back
    (PRINCE pending, no link, Kiss as it was), and no hand-off at all is made."""
    name_id = _prince(seed)
    seed.line(name_id, "Kiss", "B", status="auto_rejected", reason="NO_CANDIDATES")
    _fail_reads_after_matching(monkeypatch, read)

    with pytest.raises(BroadcastStorageError):
        _artist_stage(seed)

    assert seed.name_status(name_id) == "pending"
    assert seed.links_of(name_id) == 0
    assert seed.status("Kiss") == ("auto_rejected", "NO_CANDIDATES")
    assert handoff.call_args_list == []
    assert seed.matching_rows() == [TaskStatus.FAILED.value]


def test_a_refused_extra_enqueue_is_logged_on_the_stages_task_id(
    seed: _Seed, handoff: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """contract.md:134-135 (D13, AUD-R121): a refused extra enqueue is logged on the stage's
    task id, the one its task_failure_telemetry envelope yields (recorded as
    test_task_handoffs_r014.py does). B's extra enqueue is refused; A's own hand-off runs."""
    import backend.tasks.artist_matching_tasks as artist_matching_tasks

    real_envelope = artist_matching_tasks.task_failure_telemetry
    task_ids: list[str] = []

    @contextmanager
    def recording_envelope(
        task_type: TaskType, log_category: LogCategory, **kwargs: str | None
    ) -> Iterator[str]:
        with real_envelope(task_type, log_category, **kwargs) as task_id:
            task_ids.append(task_id)
            yield task_id

    monkeypatch.setattr(artist_matching_tasks, "task_failure_telemetry", recording_envelope)
    name_id = _prince(seed)
    seed.line(name_id, "Kiss", "B", status="auto_rejected", reason="NO_CANDIDATES")
    handoff.side_effect = [sqlite3.OperationalError("database is locked"), None]

    _artist_stage(seed)

    assert handoff.call_args_list == [
        call(str(seed.playlist("B"))),
        call(str(seed.playlist("A"))),
    ]
    assert len(task_ids) == 1
    assert seed.enqueue_failures() == [("ERROR", task_ids[0])]
