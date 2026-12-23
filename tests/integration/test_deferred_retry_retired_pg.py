"""DEFERRED_RETRY is no longer an artist reason (artist model phase 4.3 PR 1, SPEC S9 as D8
redefines it; AUD-R116, AUD-R038's 4.3 marker).

The old artist stage deferred a name it found nothing for, and its cascade deferred the name's
pending lines with it (``bulk_defer_by_artist``). The linker never defers: a name it finds
nothing for waits for its search or has no candidate, and its lines stay as they were. So:

- a name and its lines left ``DEFERRED_RETRY`` by the old stage are reset by the task, as
  before, and the linker decides the name in the same run, whether the gate holds or fails;
- after a run, no name and no line holds ``DEFERRED_RETRY``, except a listed name the old
  stage deferred, which the reset never takes (phase 1c, C7) and which stays as it was;
- no artist-stage module writes ``ReasonCode.DEFERRED_RETRY``, ``format_deferred_retry`` or
  ``bulk_defer_by_artist``; the task only reads the reason, to reset it;
- the enum value, the resets and ``bulk_defer_by_artist`` itself stay (D8; their cleanup is
  later).
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import DictRow, dict_row

from backend.config import get_settings
from backend.db.repositories.broadcast_artists import PgBroadcastArtistRepository
from backend.db.repositories.broadcast_track_identities import PgBroadcastTrackIdentityRepository
from backend.domain.enums import ReasonCode
from backend.services.normalization import normalize_artist
from tests.linker_rig import (
    cache_search,
    credit_file,
    pin_link_gate,
    refuse_network,
    task_thresholds,
)

type Conn = psycopg.Connection[DictRow]

ROOT = Path(__file__).resolve().parents[2]
PRINCE = "0a000000-0000-4000-8000-0000000000b1"
DEFERRED = ("needs_review", "DEFERRED_RETRY")
ARTIST_STAGE = (
    "backend/services/artist_matching_service.py",
    "backend/services/linker_service.py",
    "backend/tasks/artist_matching_tasks.py",
)
DEFER_WRITES = ("format_deferred_retry", "bulk_defer_by_artist")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    refuse_network(monkeypatch)


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row, autocommit=True) as connection:
        yield connection


@pytest.fixture
def task(migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[MagicMock]:
    """``artist_matching_task`` on the test database; its hand-off recorded, not queued."""
    monkeypatch.setenv("DATABASE_URL", migrated_db)
    get_settings.cache_clear()
    identity = MagicMock()
    monkeypatch.setattr("backend.tasks.identity_matching_tasks.identity_matching_task", identity)
    yield identity
    get_settings.cache_clear()


class _Seed:
    def __init__(self, conn: Conn) -> None:
        self.conn = conn
        station = conn.execute(
            "INSERT INTO stations (call_letters, format_name) VALUES ('KDEF', 'AOR') RETURNING id"
        ).fetchone()
        assert station is not None
        playlist = conn.execute(
            """INSERT INTO playlists (name, content_hash, station_id)
               VALUES ('log.csv', %s, %s) RETURNING id""",
            (uuid4().hex, station["id"]),
        ).fetchone()
        assert playlist is not None
        self.playlist_id = UUID(str(playlist["id"]))

    def name(self, spelling: str, title: str, *, deferred: bool = False) -> UUID:
        """A log name with one line of *title* played once on the playlist: both pending, or
        both left deferred by the old stage."""
        status, reason, detail = (
            ("needs_review", "DEFERRED_RETRY", "deferred") if deferred else ("pending", None, None)
        )
        row = self.conn.execute(
            """INSERT INTO broadcast_artists
                   (original_name, normalized_name, match_status, reason_code, reason_detail)
               VALUES (%s, %s, %s, %s, %s) RETURNING id""",
            (spelling, normalize_artist(spelling), status, reason, detail),
        ).fetchone()
        assert row is not None
        name_id = UUID(str(row["id"]))
        line = self.conn.execute(
            """INSERT INTO track_identities
                   (broadcast_artist_id, original_title, normalized_title, normalized_signature,
                    match_status, reason_code, reason_detail)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (name_id, title, title.lower(), uuid4().hex, status, reason, detail),
        ).fetchone()
        assert line is not None
        self.conn.execute(
            """INSERT INTO play_events (identity_id, playlist_id, played_at)
               VALUES (%s, %s, '2026-11-01T08:00:00Z')""",
            (line["id"], self.playlist_id),
        )
        return name_id

    def prince(self, *, deferred: bool = False) -> UUID:
        """PRINCE, which the anchor links to Prince: his file holds the played title."""
        prince = self.conn.execute(
            """INSERT INTO artists (id, name, sort_name, normalized_name, mbid)
               VALUES (%s, 'Prince', 'Prince', 'prince', %s) RETURNING id""",
            (f"artist-{uuid4()}", PRINCE),
        ).fetchone()
        assert prince is not None
        credit_file(self.conn, "Purple Rain", prince["id"])
        return self.name("PRINCE", "Purple Rain", deferred=deferred)

    def listed(self, spelling: str) -> None:
        self.conn.execute(
            """INSERT INTO log_name_placeholders (normalized_name, added_by)
               VALUES (%s, 'curator') ON CONFLICT DO NOTHING""",
            (normalize_artist(spelling),),
        )

    def status(self, name_id: UUID) -> tuple[str, str | None]:
        row = self.conn.execute(
            "SELECT match_status, reason_code FROM broadcast_artists WHERE id = %s", (name_id,)
        ).fetchone()
        assert row is not None
        return row["match_status"], row["reason_code"]

    def line(self, name_id: UUID) -> tuple[str, str | None]:
        row = self.conn.execute(
            """SELECT match_status, reason_code FROM track_identities
               WHERE broadcast_artist_id = %s""",
            (name_id,),
        ).fetchone()
        assert row is not None
        return row["match_status"], row["reason_code"]

    def evidence_versions(self, name_id: UUID) -> list[int]:
        """Each link's evidence version: 1 is the linker's (4.2 S4), 0 the old stage's (C50)."""
        rows = self.conn.execute(
            """SELECT (evidence ->> 'version')::int AS version FROM log_name_links
               WHERE broadcast_artist_id = %s ORDER BY artist_id""",
            (name_id,),
        ).fetchall()
        return [r["version"] for r in rows]

    def decisions(self, name_id: UUID) -> list[str]:
        rows = self.conn.execute(
            "SELECT decision FROM linker_decisions WHERE broadcast_artist_id = %s",
            (name_id,),
        ).fetchall()
        return [r["decision"] for r in rows]

    def deferred(self, table: str) -> set[UUID]:
        column = "id" if table == "broadcast_artists" else "broadcast_artist_id"
        rows = self.conn.execute(
            f"SELECT {column} AS name_id FROM {table} WHERE reason_code = 'DEFERRED_RETRY'"  # noqa: S608
        ).fetchall()
        return {UUID(str(r["name_id"])) for r in rows}


@pytest.fixture
def seed(conn: Conn) -> _Seed:
    return _Seed(conn)


def _run_task(seed: _Seed) -> None:
    from backend.tasks.artist_matching_tasks import artist_matching_task

    artist_matching_task.call_local(str(seed.playlist_id))


@pytest.mark.integration
@pytest.mark.parametrize("passed", [True, False], ids=["gate-holds", "gate-fails"])
def test_a_name_left_deferred_is_reset_and_decided_in_one_run(
    seed: _Seed, task: MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, passed: bool
) -> None:
    """The old stage deferred PRINCE and his line. The task resets both to pending, and the
    linker decides PRINCE in the same run: linked while the gate holds, left pending with its
    decision recorded while it fails. The line is pending for the identity stage either way."""
    pin_link_gate(monkeypatch, tmp_path / "link-harness", task_thresholds(), passed=passed)
    name_id = seed.prince(deferred=True)

    _run_task(seed)

    assert seed.status(name_id) == (("auto_matched", None) if passed else ("pending", None))
    assert seed.evidence_versions(name_id) == ([1] if passed else [])  # the linker's link
    assert seed.line(name_id) == ("pending", None)
    assert seed.decisions(name_id) == ["link"]


@pytest.mark.integration
@pytest.mark.parametrize("passed", [True, False], ids=["gate-holds", "gate-fails"])
def test_no_name_or_line_is_deferred_after_a_run(
    seed: _Seed, task: MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, passed: bool
) -> None:
    """D8: a name the linker links (PRINCE; written only while the gate holds), one it leaves
    waiting (BLUE OYSTER CULT: its title has no cached search) and one it finds nothing for
    (ZZZYX QWERTY, deferred from before: its cached search found no recording): none is
    deferred after the run, nor any of their lines. The one exception is a listed name the old
    stage deferred: the reset never takes it (1c, C7), so it stays as it was."""
    pin_link_gate(monkeypatch, tmp_path / "link-harness", task_thresholds(), passed=passed)
    seed.prince()
    seed.name("BLUE OYSTER CULT", "Burnin' for You")
    seed.name("ZZZYX QWERTY", "Nothing Here", deferred=True)
    cache_search(seed.conn, "ZZZYX QWERTY", "Nothing Here", None)
    seed.listed("SPOT BREAK")
    listed = seed.name("SPOT BREAK", "Jingle", deferred=True)

    _run_task(seed)

    assert seed.deferred("broadcast_artists") == {listed}
    assert seed.deferred("track_identities") == {listed}


# --- the code ------------------------------------------------------------------------------------


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


@pytest.mark.parametrize("path", ARTIST_STAGE)
def test_no_artist_stage_module_writes_deferred_retry(path: str) -> None:
    """D8: the stage names neither defer writer, and reads ``ReasonCode.DEFERRED_RETRY`` only
    in a comparison (the task's reset)."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    parents = _parents(tree)
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    names |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    names |= {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}

    assert names.isdisjoint(DEFER_WRITES)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "DEFERRED_RETRY":
            assert isinstance(parents[node], ast.Compare), f"{path}:{node.lineno}"


def test_the_reason_and_the_resets_stay() -> None:
    """D8: the enum value stays, with both resets and the song-side defer writer."""
    assert ReasonCode.DEFERRED_RETRY.value == "DEFERRED_RETRY"
    assert callable(PgBroadcastArtistRepository.reset_deferred_by_ids)
    assert callable(PgBroadcastTrackIdentityRepository.reset_deferred_by_artist_ids)
    assert callable(PgBroadcastTrackIdentityRepository.bulk_defer_by_artist)
