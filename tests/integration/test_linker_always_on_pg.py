"""The artist task is the linker, always, on PostgreSQL (artist model phase 4.3 PR 1, SPEC D1,
S8; AUD-R117, AUD-R120).

``artist_matching_task`` runs here for real on the test database, its one hand-off (identity
matching) recorded instead of queued. Each case pins the harness gate with its own report at
the task's thresholds (``build_thresholds``):

- a passing report: the linker links, and makes the artist a cached credit names;
- a failing report: the linker records its decisions in ``linker_decisions`` (each row with
  its target's name, the run and its evidence) and writes nothing else: no ``log_name_links``
  row, no artist (though the same seed makes one while the gate holds), and every name and line
  stays pending;
- a stored ``artist_linker`` row, of any value, changes nothing: the setting is retired (S8),
  though ``PUT /settings/{key}`` can still store the row;
- the task opens no MusicBrainz client: the linker reads only the cache;
- a linker link reopens the name's undecided lines (phase 4.3 PR 2a, D13; AUD-R121): a line
  the matcher rejected or put in review goes back to pending, while a line Lance rejected
  (manual_rejected) and a pending one are as they were (D15, Lance 2026-12-27: "Ask me first").
  In PR 1 no linker write rewound songs (correction 1, AUD-R120); this case pinned that and
  is turned around;
- an unnamed stub (phase 1a S15: its name is its MBID) is no candidate for a log name spelled
  like its MBID, through the real evidence port;
- a name that waits for its search, and one whose search found nothing, leave their lines
  pending, the gate holding (no cascade; the unit cases' worlds hold no song store);
- then the identity stage (correction 2 to ask 1, option A): after a failing-gate run the
  names are pending, so song matching's Tier 2 decides their lines by name and title, as it
  did before the old stage deferred them. A line whose name holds a file of its title
  auto-matches; a line whose name holds no file at all is rejected. The names stay pending,
  with no link;
- a name an earlier run left AUTO_REJECTED: the old stage's cascade bulk-rejected its pending
  lines (AUD-R116, retired by SPEC D7). Now the artist stage leaves the name
  and its lines as they are, and the identity stage's Tier 2 decides the lines by name and
  title (lock request section 3, row 6). While the name is auto_rejected, a line the run would
  auto-match is held for review with its file (needs_review / NAME_REJECTED; R-1, Lance
  2026-12-24: "Hold for review").
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import DictRow, dict_row

from backend.config import get_settings
from backend.services import mb_client
from backend.services.normalization import normalize_artist
from tests.linker_rig import (
    cache_search,
    credit_file,
    pin_link_gate,
    refuse_network,
    task_thresholds,
)

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration

PRINCE = "0a000000-0000-4000-8000-0000000000b1"
CCR = "0a000000-0000-4000-8000-0000000000c1"
STUB = "0a000000-0000-4000-8000-0000000000e1"
CCR_TITLES = ("Proud Mary", "Fortunate Son", "Bad Moon Rising")


class _NoMusicBrainz:
    """A MusicBrainz client no stage may call: any call fails the test."""

    live_fetches = 0
    cache_hits = 0

    def __getattr__(self, name: str) -> NoReturn:
        raise AssertionError(f"a stage reached MusicBrainz ({name})")


def _no_client(*_args: object, **_kwargs: object) -> NoReturn:
    raise AssertionError("the artist task opened a MusicBrainz client")


@dataclass(frozen=True)
class _Tasks:
    """The artist task's hand-off (recorded) and the real identity task, to run after it."""

    handoff: MagicMock
    identity: Any


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    refuse_network(monkeypatch)


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row, autocommit=True) as connection:
        yield connection


@pytest.fixture
def tasks(migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Tasks]:
    """Both tasks on the test database; the artist task's hand-off recorded, not queued, and
    the identity task given a MusicBrainz client that fails on any call."""
    monkeypatch.setenv("DATABASE_URL", migrated_db)
    get_settings.cache_clear()
    from backend.tasks import identity_matching_tasks

    identity = identity_matching_tasks.identity_matching_task
    handoff = MagicMock()
    monkeypatch.setattr(identity_matching_tasks, "identity_matching_task", handoff)
    monkeypatch.setattr(
        identity_matching_tasks,
        "MusicBrainzApiClient",
        lambda *_a, **_k: nullcontext(_NoMusicBrainz()),
    )
    yield _Tasks(handoff=handoff, identity=identity)
    get_settings.cache_clear()


@pytest.fixture
def gate(tmp_path: Path) -> Path:
    return tmp_path / "link-harness"


class _Seed:
    def __init__(self, conn: Conn) -> None:
        self.conn = conn
        station = conn.execute(
            "INSERT INTO stations (call_letters, format_name) VALUES ('KLNK', 'AOR') RETURNING id"
        ).fetchone()
        assert station is not None
        playlist = conn.execute(
            """INSERT INTO playlists (name, content_hash, station_id)
               VALUES ('log.csv', %s, %s) RETURNING id""",
            (uuid4().hex, station["id"]),
        ).fetchone()
        assert playlist is not None
        self.playlist_id = UUID(str(playlist["id"]))

    def artist(self, name: str, mbid: str | None = None) -> str:
        artist_id = f"artist-{uuid4()}"
        self.conn.execute(
            """INSERT INTO artists (id, name, sort_name, normalized_name, mbid)
               VALUES (%s, %s, %s, %s, %s)""",
            (artist_id, name, name, normalize_artist(name), mbid),
        )
        return artist_id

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

    def name(self, spelling: str, *titles: str) -> UUID:
        """A pending log name that played each of *titles* once on the playlist, each a
        pending line."""
        row = self.conn.execute(
            """INSERT INTO broadcast_artists (original_name, normalized_name, match_status)
               VALUES (%s, %s, 'pending') RETURNING id""",
            (spelling, normalize_artist(spelling)),
        ).fetchone()
        assert row is not None
        name_id = UUID(str(row["id"]))
        for title in titles or ("Song",):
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

    def stub(self, mbid: str) -> str:
        """An unnamed stub, as ``create_stub`` writes it (its name and sort name are its MBID),
        here with its normalized name set too, so only the stub rule keeps it from the name."""
        artist_id = f"artist-{uuid4()}"
        self.conn.execute(
            """INSERT INTO artists
                   (id, name, sort_name, normalized_name, mbid, origin, needs_enhancement)
               VALUES (%s, %s, %s, %s, %s, 'musicbrainz', TRUE)""",
            (artist_id, mbid, mbid, normalize_artist(mbid), mbid),
        )
        return artist_id

    def decide_line(self, name_id: UUID, title: str, status: str, reason: str | None) -> None:
        """Song matching's decision on the line of *title*, as an earlier run left it."""
        self.conn.execute(
            """UPDATE track_identities SET match_status = %s, reason_code = %s
               WHERE broadcast_artist_id = %s AND original_title = %s""",
            (status, reason, name_id, title),
        )

    def decide_name(self, name_id: UUID, status: str, reason: str | None) -> None:
        """The artist stage's decision on the name, as an earlier run left it."""
        self.conn.execute(
            "UPDATE broadcast_artists SET match_status = %s, reason_code = %s WHERE id = %s",
            (status, reason, name_id),
        )

    def setting(self, value: str) -> None:
        """A stored ``artist_linker`` row, as ``PUT /settings/artist_linker`` would write."""
        self.conn.execute(
            """INSERT INTO user_settings (key, value, updated_at)
               VALUES ('artist_linker', %s, now())""",
            (value,),
        )

    # --- reading ------------------------------------------------------------------------------

    def status(self, name_id: UUID) -> tuple[str, str | None]:
        row = self.conn.execute(
            "SELECT match_status, reason_code FROM broadcast_artists WHERE id = %s", (name_id,)
        ).fetchone()
        assert row is not None
        return row["match_status"], row["reason_code"]

    def links(self, name_id: UUID) -> list[tuple[str, str]]:
        rows = self.conn.execute(
            """SELECT artist_id, state FROM log_name_links
               WHERE broadcast_artist_id = %s ORDER BY artist_id""",
            (name_id,),
        ).fetchall()
        return [(r["artist_id"], r["state"]) for r in rows]

    def evidence_versions(self, name_id: UUID) -> list[int]:
        """Each link's evidence version: 1 is the linker's (4.2 S4), 0 the old stage's (C50)."""
        rows = self.conn.execute(
            """SELECT (evidence ->> 'version')::int AS version FROM log_name_links
               WHERE broadcast_artist_id = %s ORDER BY artist_id""",
            (name_id,),
        ).fetchall()
        return [r["version"] for r in rows]

    def decisions(self, name_id: UUID) -> list[tuple[str, str | None]]:
        rows = self.conn.execute(
            """SELECT decision, target_key FROM linker_decisions
               WHERE broadcast_artist_id = %s ORDER BY decided_at""",
            (name_id,),
        ).fetchall()
        return [(r["decision"], r["target_key"]) for r in rows]

    def decision_rows(self, name_id: UUID) -> list[tuple[str, str | None, str | None, Any, int]]:
        """Each decision as ``PgLinkerDecisionRepository`` stored it: the decision, its
        target's key and name, the run and the evidence's version."""
        rows = self.conn.execute(
            """SELECT decision, target_key, target_name, run_id,
                      (evidence ->> 'version')::int AS version
               FROM linker_decisions WHERE broadcast_artist_id = %s ORDER BY decided_at""",
            (name_id,),
        ).fetchall()
        return [
            (r["decision"], r["target_key"], r["target_name"], r["run_id"], r["version"])
            for r in rows
        ]

    def artist_of(self, mbid: str) -> str | None:
        row = self.conn.execute("SELECT name FROM artists WHERE mbid = %s", (mbid,)).fetchone()
        return None if row is None else str(row["name"])

    def lines(self, name_id: UUID) -> dict[str, tuple[str, str | None]]:
        rows = self.conn.execute(
            """SELECT original_title, match_status, reason_code FROM track_identities
               WHERE broadcast_artist_id = %s""",
            (name_id,),
        ).fetchall()
        return {r["original_title"]: (r["match_status"], r["reason_code"]) for r in rows}

    def tier(self, name_id: UUID, title: str) -> str | None:
        """The tier that decided the name's line of this title (Tier 2 is local_file_fuzzy)."""
        row = self.conn.execute(
            """SELECT match_tier FROM track_identities
               WHERE broadcast_artist_id = %s AND original_title = %s""",
            (name_id, title),
        ).fetchone()
        assert row is not None
        return None if row["match_tier"] is None else str(row["match_tier"])

    def suggested(self, name_id: UUID, title: str) -> list[tuple[str, float]]:
        """The file (its title) and score stored for the name's line of this title (its match
        row, which the review queue reads)."""
        rows = self.conn.execute(
            """SELECT lf.track_title, m.confidence_score FROM matches m
               JOIN track_identities ti ON ti.id = m.identity_id
               JOIN library_files lf ON lf.id = m.library_file_id
               WHERE ti.broadcast_artist_id = %s AND ti.original_title = %s""",
            (name_id, title),
        ).fetchall()
        return [(r["track_title"], float(r["confidence_score"])) for r in rows]

    def count(self, table: str) -> int:
        row = self.conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()  # noqa: S608
        assert row is not None
        return int(row["n"])


@pytest.fixture
def seed(conn: Conn) -> _Seed:
    return _Seed(conn)


def _prince(seed: _Seed) -> tuple[UUID, str]:
    """PRINCE, which the anchor links to Prince: his file holds the played title."""
    prince = seed.artist("Prince", PRINCE)
    credit_file(seed.conn, "Purple Rain", prince)
    return seed.name("PRINCE", "Purple Rain"), prince


def _creedence(seed: _Seed) -> UUID:
    """CREEDENCE CLEARWATER, with no artist in the catalog: each of its played titles' cached
    searches credits Creedence Clearwater Revival, an MBID the catalog doesn't hold, so a
    written target makes that artist from the credit."""
    for title in CCR_TITLES:
        cache_search(seed.conn, "CREEDENCE CLEARWATER", title, CCR, "Creedence Clearwater Revival")
    return seed.name("CREEDENCE CLEARWATER", *CCR_TITLES)


def _run_artist_task(seed: _Seed) -> None:
    from backend.tasks.artist_matching_tasks import artist_matching_task

    artist_matching_task.call_local(str(seed.playlist_id))


def test_a_passing_report_links(
    seed: _Seed, tasks: _Tasks, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D1: the linker links PRINCE, recording the decision with its target's name and its
    evidence (an upload's matching has no run), and makes Creedence Clearwater Revival from
    the cached credit (the failing-gate case below runs the same seed)."""
    pin_link_gate(monkeypatch, gate, task_thresholds())
    name_id, prince = _prince(seed)
    creedence = _creedence(seed)
    artists_before = seed.count("artists")

    _run_artist_task(seed)

    assert seed.links(name_id) == [(prince, "active")]
    assert seed.evidence_versions(name_id) == [1]  # the linker wrote it, not the old stage
    assert seed.status(name_id) == ("auto_matched", None)
    assert seed.decision_rows(name_id) == [("link", f"mbid:{PRINCE}", "Prince", None, 1)]
    assert seed.artist_of(CCR) == "Creedence Clearwater Revival"
    assert seed.count("artists") == artists_before + 1
    assert seed.links(creedence) != []
    tasks.handoff.assert_called_once_with(str(seed.playlist_id))


def test_a_failing_report_records_the_decisions_and_writes_nothing_else(
    seed: _Seed, tasks: _Tasks, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D1, S8: the decisions are recorded, each with its target's name and its evidence; no
    link, no artist (the passing case's seed makes Creedence Clearwater Revival), and the names
    and their lines stay pending. The stage still hands off to identity matching."""
    pin_link_gate(monkeypatch, gate, task_thresholds(), passed=False)
    name_id, _ = _prince(seed)
    creedence = _creedence(seed)
    waiting = seed.name("BLUE OYSTER CULT", "Burnin' for You")
    artists_before = seed.count("artists")

    _run_artist_task(seed)

    assert seed.decision_rows(name_id) == [("link", f"mbid:{PRINCE}", "Prince", None, 1)]
    assert {key for _, key in seed.decisions(creedence)} == {f"mbid:{CCR}"}
    assert seed.decisions(waiting) == [("wait", None)]
    assert seed.count("log_name_links") == 0
    assert seed.count("artists") == artists_before
    assert seed.artist_of(CCR) is None
    for each in (name_id, creedence, waiting):
        assert seed.status(each) == ("pending", None)
        assert set(seed.lines(each).values()) == {("pending", None)}
    tasks.handoff.assert_called_once_with(str(seed.playlist_id))


@pytest.mark.parametrize("value", ["off", "dry_run", "linker"])
@pytest.mark.parametrize("passed", [True, False], ids=["gate-holds", "gate-fails"])
def test_a_stored_artist_linker_row_changes_nothing(
    seed: _Seed,
    tasks: _Tasks,
    gate: Path,
    monkeypatch: pytest.MonkeyPatch,
    value: str,
    passed: bool,
) -> None:
    """S8, AUD-R117: the setting is retired; the gate alone decides whether the linker
    writes, whatever the stored row says."""
    pin_link_gate(monkeypatch, gate, task_thresholds(), passed=passed)
    seed.setting(value)
    name_id, prince = _prince(seed)

    _run_artist_task(seed)

    assert seed.links(name_id) == ([(prince, "active")] if passed else [])
    assert seed.evidence_versions(name_id) == ([1] if passed else [])
    assert seed.status(name_id) == (("auto_matched", None) if passed else ("pending", None))
    assert seed.decisions(name_id) == [("link", f"mbid:{PRINCE}")]


def test_the_artist_task_opens_no_musicbrainz_client(
    seed: _Seed, tasks: _Tasks, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The linker reads only the cache, so the task makes no client, whether a name links or
    waits for its search."""
    monkeypatch.setattr(mb_client.MusicBrainzApiClient, "__init__", _no_client)
    pin_link_gate(monkeypatch, gate, task_thresholds())
    name_id, prince = _prince(seed)
    waiting = seed.name("BLUE OYSTER CULT", "Burnin' for You")

    _run_artist_task(seed)

    assert seed.links(name_id) == [(prince, "active")]
    assert seed.status(waiting) == ("needs_review", "WAITING_FOR_MUSICBRAINZ")


def test_a_link_reopens_the_names_undecided_lines(
    seed: _Seed, tasks: _Tasks, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D13, AUD-R121: once the linker links PRINCE, his lines an earlier run rejected
    (auto_rejected) or put in review (needs_review) are pending again, their tier and reason
    cleared, so song matching decides them through the link. The line Lance rejected stays
    manual_rejected (D15: a new link doesn't re-open it), and the pending line stays pending.
    The playlist's own hand-off is the stage's one: no other playlist plays PRINCE.
    (In PR 1 this case pinned the opposite, correction 1 to AUD-R120.)"""
    pin_link_gate(monkeypatch, gate, task_thresholds())
    prince = seed.artist("Prince", PRINCE)
    credit_file(seed.conn, "Purple Rain", prince)
    name_id = seed.name("PRINCE", "Purple Rain", "Kiss", "1999", "When Doves Cry")
    seed.decide_line(name_id, "Kiss", "auto_rejected", "NO_CANDIDATES")
    seed.decide_line(name_id, "1999", "needs_review", "LOW_CONFIDENCE")
    seed.decide_line(name_id, "When Doves Cry", "manual_rejected", None)
    before = seed.lines(name_id)

    _run_artist_task(seed)

    assert seed.links(name_id) == [(prince, "active")]
    assert seed.status(name_id) == ("auto_matched", None)
    assert before["Kiss"] == ("auto_rejected", "NO_CANDIDATES")
    assert before["1999"] == ("needs_review", "LOW_CONFIDENCE")
    assert seed.lines(name_id) == {
        "Purple Rain": ("pending", None),
        "Kiss": ("pending", None),
        "1999": ("pending", None),
        "When Doves Cry": before["When Doves Cry"],
    }
    assert before["When Doves Cry"][0] == "manual_rejected"
    tasks.handoff.assert_called_once_with(str(seed.playlist_id))


def test_an_unnamed_stub_is_no_candidate_for_a_name_spelled_like_its_mbid(
    seed: _Seed, tasks: _Tasks, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Phase 1a S15 (test_unnamed_stubs_not_matched.py's case, on the linker): a stub's name is
    its MBID until enrichment names it, so the evidence port leaves it out of a name's exact
    candidates. A log name spelled like the stub's MBID gets no link to it: with no candidate,
    it waits for its played title's search, which isn't cached."""
    pin_link_gate(monkeypatch, gate, task_thresholds())
    seed.stub(STUB)
    name_id = seed.name(STUB)

    _run_artist_task(seed)

    assert seed.links(name_id) == []
    assert seed.decisions(name_id) == [("wait", None)]
    assert seed.status(name_id) == ("needs_review", "WAITING_FOR_MUSICBRAINZ")


def test_a_waiting_name_and_a_name_with_no_candidate_leave_their_lines_pending(
    seed: _Seed, tasks: _Tasks, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E1 and NO_CANDIDATES with the gate holding, through the real task (the unit cases'
    worlds hold no song store, so the lines are read here). BLUE OYSTER CULT's played title has
    no cached search, so it waits; ZZZYX QWERTY's search is cached and found nothing, so it has
    no candidate. Neither gets a link, and no cascade defers or rejects their lines: both stay
    pending for the identity stage."""
    pin_link_gate(monkeypatch, gate, task_thresholds())
    waiting = seed.name("BLUE OYSTER CULT", "Burnin' for You")
    cache_search(seed.conn, "ZZZYX QWERTY", "Nothing Here", None)
    nothing = seed.name("ZZZYX QWERTY", "Nothing Here")

    _run_artist_task(seed)

    assert seed.status(waiting) == ("needs_review", "WAITING_FOR_MUSICBRAINZ")
    assert seed.status(nothing) == ("needs_review", "NO_CANDIDATES")
    assert seed.links(waiting) == seed.links(nothing) == []
    assert seed.lines(waiting) == {"Burnin' for You": ("pending", None)}
    assert seed.lines(nothing) == {"Nothing Here": ("pending", None)}


def test_after_a_failing_gate_song_matching_decides_the_lines_by_name(
    seed: _Seed, tasks: _Tasks, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plan check's ask 1, option A (correction 2): the artist stage leaves ACME BAND and
    ZZZYX QWERTY
    pending, so the identity stage's Tier 2 decides their lines. ACME BAND holds a tagged file
    of First Song, which auto-matches; its other line, Quartz Mountain Waltz, shares no word with
    any title of the name's files, so every scorer puts it under the floor and it is rejected.
    ZZZYX QWERTY holds no file at all, so its line is rejected too. Both names stay pending, with
    no link."""
    pin_link_gate(monkeypatch, gate, task_thresholds(), passed=False)
    seed.tagged_file("Acme Band", "First Song")
    acme = seed.name("ACME BAND", "First Song", "Quartz Mountain Waltz")
    nobody = seed.name("ZZZYX QWERTY", "Nothing Here")

    _run_artist_task(seed)
    tasks.identity.call_local(str(seed.playlist_id))

    acme_lines = seed.lines(acme)
    assert acme_lines["First Song"] == ("auto_matched", None)
    assert seed.tier(acme, "First Song") == "local_file_fuzzy"
    assert acme_lines["Quartz Mountain Waltz"][0] == "auto_rejected"
    assert seed.lines(nobody) == {"Nothing Here": ("auto_rejected", "NO_CANDIDATES")}
    for name_id in (acme, nobody):
        assert seed.status(name_id) == ("pending", None)
        assert seed.links(name_id) == []


@pytest.mark.parametrize("passed", [True, False], ids=["gate-holds", "gate-fails"])
def test_a_rejected_names_pending_lines_go_to_song_matching(
    seed: _Seed, tasks: _Tasks, gate: Path, monkeypatch: pytest.MonkeyPatch, passed: bool
) -> None:
    """SPEC D7, D13 (the lock review's U2): GONE BAND was left AUTO_REJECTED by an earlier run,
    and two of its lines are pending. The old stage's cascade rejected them in bulk at the end
    of the artist stage. Now the artist stage leaves the name, which isn't pending, and its
    lines as they are, whether the gate holds or fails: no decision, no link, no cascade. The
    identity stage's Tier 2 then decides each line by name and title: First Light, which the
    name's tagged file holds, would auto-match (the cascade would have rejected it), so it is
    held for review with that file and its score (R-1, "Hold for review"): not matched, not
    rejected. Quartz Mountain Waltz shares no word with any title of the name's files, so it is
    rejected, as any line under the floor. The name keeps its status throughout."""
    pin_link_gate(monkeypatch, gate, task_thresholds(), passed=passed)
    seed.tagged_file("Gone Band", "First Light")
    name_id = seed.name("GONE BAND", "First Light", "Quartz Mountain Waltz")
    seed.decide_name(name_id, "auto_rejected", "NO_CANDIDATES")

    _run_artist_task(seed)

    assert seed.status(name_id) == ("auto_rejected", "NO_CANDIDATES")
    assert seed.lines(name_id) == {
        "First Light": ("pending", None),
        "Quartz Mountain Waltz": ("pending", None),
    }
    assert seed.links(name_id) == []
    assert seed.decisions(name_id) == []

    tasks.identity.call_local(str(seed.playlist_id))

    lines = seed.lines(name_id)
    assert lines["First Light"] == ("needs_review", "NAME_REJECTED")
    assert seed.tier(name_id, "First Light") == "local_file_fuzzy"
    assert seed.suggested(name_id, "First Light") == [("First Light", 100.0)]
    assert lines["Quartz Mountain Waltz"][0] == "auto_rejected"
    assert seed.status(name_id) == ("auto_rejected", "NO_CANDIDATES")
