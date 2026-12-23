"""The artist task is the linker, always, on PostgreSQL (artist model phase 4.3 PR 1, SPEC D1,
S8; AUD-R117, AUD-R120).

``artist_matching_task`` runs here for real on the test database, its one hand-off (identity
matching) recorded instead of queued. Each case pins the harness gate with its own report at
the task's thresholds (``build_thresholds``):

- a passing report: the linker links;
- a failing report: the linker records its decisions in ``linker_decisions`` and writes
  nothing else: no ``log_name_links`` row, no artist, and every name and line stays pending;
- a stored ``artist_linker`` row, of any value, changes nothing: the setting is retired (S8),
  though ``PUT /settings/{key}`` can still store the row;
- the task opens no MusicBrainz client: the linker reads only the cache;
- then the identity stage (correction 2 to ask 1, option A): after a failing-gate run the
  names are pending, so song matching's Tier 2 decides their lines by name and title, as it
  did before the old stage deferred them. A line whose name holds a file of its title
  auto-matches; a line whose name holds no file at all is rejected. The names stay pending,
  with no link.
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
from tests.linker_rig import credit_file, pin_link_gate, task_thresholds

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration

PRINCE = "0a000000-0000-4000-8000-0000000000b1"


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

    def lines(self, name_id: UUID) -> dict[str, tuple[str, str | None]]:
        rows = self.conn.execute(
            """SELECT original_title, match_status, reason_code FROM track_identities
               WHERE broadcast_artist_id = %s""",
            (name_id,),
        ).fetchall()
        return {r["original_title"]: (r["match_status"], r["reason_code"]) for r in rows}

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


def _run_artist_task(seed: _Seed) -> None:
    from backend.tasks.artist_matching_tasks import artist_matching_task

    artist_matching_task.call_local(str(seed.playlist_id))


def test_a_passing_report_links(
    seed: _Seed, tasks: _Tasks, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_link_gate(monkeypatch, gate, task_thresholds())
    name_id, prince = _prince(seed)

    _run_artist_task(seed)

    assert seed.links(name_id) == [(prince, "active")]
    assert seed.evidence_versions(name_id) == [1]  # the linker wrote it, not the old stage
    assert seed.status(name_id) == ("auto_matched", None)
    assert seed.decisions(name_id) == [("link", f"mbid:{PRINCE}")]
    tasks.handoff.assert_called_once_with(str(seed.playlist_id))


def test_a_failing_report_records_the_decisions_and_writes_nothing_else(
    seed: _Seed, tasks: _Tasks, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D1, S8: the decisions are recorded; no link, no artist, and the names and their lines
    stay pending. The stage still hands off to identity matching."""
    pin_link_gate(monkeypatch, gate, task_thresholds(), passed=False)
    name_id, _ = _prince(seed)
    waiting = seed.name("BLUE OYSTER CULT", "Burnin' for You")
    artists_before = seed.count("artists")

    _run_artist_task(seed)

    assert seed.decisions(name_id) == [("link", f"mbid:{PRINCE}")]
    assert seed.decisions(waiting) == [("wait", None)]
    assert seed.count("log_name_links") == 0
    assert seed.count("artists") == artists_before
    for each in (name_id, waiting):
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


def test_after_a_failing_gate_song_matching_decides_the_lines_by_name(
    seed: _Seed, tasks: _Tasks, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ask 1, option A (correction 2): the artist stage leaves ACME BAND and ZZZYX QWERTY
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
    assert acme_lines["Quartz Mountain Waltz"][0] == "auto_rejected"
    assert seed.lines(nobody) == {"Nothing Here": ("auto_rejected", "NO_CANDIDATES")}
    for name_id in (acme, nobody):
        assert seed.status(name_id) == ("pending", None)
        assert seed.links(name_id) == []
