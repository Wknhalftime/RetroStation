"""A linker decision is recorded once per matching run (artist model phase 4.3, the costs PR,
COST-2 option B; Lance 2026-12-24: "Follow-up PR"; AUD-R120), on PostgreSQL.

A re-check hands every playlist that plays a pending name to the artist stage, and each stage
decides every pending name it reads, so a name played in k playlists was recorded k times in
one run (phase-4-3-pr1-build-check.md, COST-2). Migration 0062 keeps the first of a name's
copies of one decision under one run (its kind and its target), and a unique index keeps it so:
``PgLinkerDecisionRepository.record`` skips a decision its run already holds. A decision with
no run (ingestion's own stage) is kept every time, as before, and so is one made in another run.

- 0062 dedupes the rows recorded before it, keeping the earliest copy (by ``decided_at``).
- Its rollback, ``backend/db/rollback_0062_linker_decisions_once_per_run.sql``, drops the index
  and forgets 0062. The copies 0062 removed stay removed.
- 0062 runs again after the rollback.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend.db.repositories.artists import PgArtistRepository
from backend.db.repositories.broadcast_artists import PgBroadcastArtistRepository
from backend.db.repositories.linker_decisions import PgLinkerDecisionRepository
from backend.db.repositories.log_name_links import PgLogNameLinkRepository
from backend.db.repositories.log_name_placeholders import PgLogNamePlaceholderRepository
from backend.domain.enums import LinkKind
from backend.domain.linking import LinkerDecisionRow
from backend.services.artist_matching_service import (
    ArtistMatchingRepos,
    match_artists_for_playlist,
)
from tests.integration.cache_fill_rig import Name, catalog_artist, line, log_name
from tests.linker_rig import (
    cache_search,
    credit_file,
    pg_linker_inputs,
    pin_link_gate,
    task_thresholds,
)

Conn = psycopg.Connection[Any]

pytestmark = pytest.mark.integration

_DB = Path(__file__).resolve().parents[2] / "backend" / "db"
MIGRATION = _DB / "migrations" / "0062_linker_decisions_once_per_run.sql"
ROLLBACK = _DB / "rollback_0062_linker_decisions_once_per_run.sql"
INDEX = "idx_linker_decisions_once_per_run"
VERSION = "0062_linker_decisions_once_per_run"

STYX = "0a000000-0000-4000-8000-0000000000d1"
RUN = "run-costs-1"
T0 = datetime(2026, 12, 26, 9, tzinfo=UTC)


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    """One connection on the test database; what a test leaves uncommitted is rolled back."""
    connection = psycopg.connect(migrated_db, row_factory=dict_row)
    try:
        yield connection
    finally:
        connection.rollback()
        connection.close()


# --- the artist stage, run by playlist -----------------------------------------------------


def _played_twice(conn: Conn) -> tuple[Name, list[UUID]]:
    """STYX, pending, played in two playlists (one a song), with the searches the linker reads
    cached and a library file crediting the catalog's Styx. Committed."""
    styx = log_name(conn, "STYX", "pending")
    first = line(conn, styx, "Renegade", plays=3, status="pending")
    second = line(conn, styx, "Come Sail Away", plays=2, status="pending")
    artist_id = catalog_artist(conn, "Styx", STYX)
    for title in ("Renegade", "Come Sail Away"):
        cache_search(conn, "STYX", title, STYX, "Styx")
    credit_file(conn, "Renegade", artist_id)
    playlists = [_one_playlist(conn, identity) for identity in (first, second)]
    conn.commit()
    return styx, playlists


def _one_playlist(conn: Conn, identity: Any) -> UUID:
    [row] = conn.execute(
        "SELECT DISTINCT playlist_id FROM play_events WHERE identity_id = %s", (identity,)
    ).fetchall()
    return UUID(str(row["playlist_id"]))


def _stage(conn: Conn, playlist_id: UUID, run_id: str | None) -> None:
    """The artist stage for one playlist of run *run_id*, as the task builds it, committed."""
    match_artists_for_playlist(
        playlist_id=playlist_id,
        repos=ArtistMatchingRepos(
            broadcast_artist_repo=PgBroadcastArtistRepository(conn),
            artist_repo=PgArtistRepository(conn),
            link_repo=PgLogNameLinkRepository(conn),
            placeholders=PgLogNamePlaceholderRepository(conn),
            linker=pg_linker_inputs(conn, run_id=run_id),
        ),
    )
    conn.commit()


def _decisions(conn: Conn, name: Name) -> list[tuple[str | None, str, str | None]]:
    rows = conn.execute(
        """SELECT run_id, decision, target_key FROM linker_decisions
           WHERE broadcast_artist_id = %s ORDER BY run_id NULLS FIRST, decision, target_key""",
        (name.id,),
    ).fetchall()
    return [(r["run_id"], r["decision"], r["target_key"]) for r in rows]


@pytest.fixture
def gate_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The harness gate fails, so the stage records its decisions and writes nothing else,
    and the name stays pending for the next playlist's stage (AUD-R120)."""
    pin_link_gate(monkeypatch, tmp_path / "reports", task_thresholds(), passed=False)


@pytest.mark.usefixtures("gate_fails")
def test_a_name_played_in_two_playlists_is_recorded_once_in_a_run(conn: Conn) -> None:
    styx, (first, second) = _played_twice(conn)
    _stage(conn, first, RUN)
    once = _decisions(conn, styx)
    assert once, "the linker decided nothing for STYX: the seed needs a candidate"

    _stage(conn, second, RUN)

    assert _decisions(conn, styx) == once


@pytest.mark.usefixtures("gate_fails")
def test_another_run_records_its_own_decisions(conn: Conn) -> None:
    """A control: this passes before the change too, and must still pass after it."""
    styx, (first, _second) = _played_twice(conn)
    _stage(conn, first, RUN)
    once = _decisions(conn, styx)

    _stage(conn, first, "run-costs-2")

    assert _decisions(conn, styx) == sorted(
        once + [("run-costs-2", decision, target) for _run, decision, target in once],
        key=lambda d: (d[0] or "", d[1], d[2] or ""),
    )


@pytest.mark.usefixtures("gate_fails")
def test_a_decision_with_no_run_is_recorded_every_time(conn: Conn) -> None:
    """A control: ingestion's own stage has no run, and each of its stages keeps its rows."""
    styx, (first, second) = _played_twice(conn)
    _stage(conn, first, None)
    once = _decisions(conn, styx)

    _stage(conn, second, None)

    assert _decisions(conn, styx) == sorted(once + once, key=lambda d: (d[1], d[2] or ""))


# --- the repository ------------------------------------------------------------------------


def _row(name: Name, run_id: str | None, kind: LinkKind, target: str | None) -> LinkerDecisionRow:
    return LinkerDecisionRow(
        broadcast_artist_id=name.id,
        run_id=run_id,
        kind=kind,
        target_key=target,
        target_name=None if target is None else "Styx",
        evidence={"version": 1},
    )


def test_record_skips_a_decision_its_run_already_holds(conn: Conn) -> None:
    styx = log_name(conn, "STYX", "pending")
    repo = PgLinkerDecisionRepository(conn)
    link = _row(styx, RUN, LinkKind.LINK, f"mbid:{STYX}")
    wait = _row(styx, RUN, LinkKind.WAIT, None)
    repo.record([link, wait])

    repo.record([link, wait, _row(styx, RUN, LinkKind.SUGGEST, f"mbid:{STYX}")])
    repo.record([_row(styx, None, LinkKind.LINK, f"mbid:{STYX}")] * 2)

    assert _decisions(conn, styx) == [
        (None, "link", f"mbid:{STYX}"),
        (None, "link", f"mbid:{STYX}"),
        (RUN, "link", f"mbid:{STYX}"),
        (RUN, "suggest", f"mbid:{STYX}"),
        (RUN, "wait", None),
    ]


# --- migration 0062 and its rollback -------------------------------------------------------


def _exists(conn: Conn, relation: str) -> bool:
    row = conn.execute("SELECT to_regclass(%s) IS NOT NULL AS found", (relation,)).fetchone()
    assert row is not None
    return bool(row["found"])


def _applied(conn: Conn) -> bool:
    row = conn.execute(
        "SELECT count(*) AS n FROM schema_migrations WHERE version = %s", (VERSION,)
    ).fetchone()
    assert row is not None
    return bool(row["n"])


def _insert(
    conn: Conn, name: Name, run_id: str | None, decision: str, target: str | None, n: int
) -> None:
    """A decision recorded at T0 + *n* minutes, its evidence numbered *n*."""
    conn.execute(
        """INSERT INTO linker_decisions
               (broadcast_artist_id, run_id, decided_at, decision, target_key, target_name,
                evidence)
           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        (
            name.id,
            run_id,
            T0 + timedelta(minutes=n),
            decision,
            target,
            None if target is None else "Styx",
            Jsonb({"version": 1, "n": n}),
        ),
    )


def _kept(conn: Conn, name: Name) -> list[tuple[str | None, str, str | None, int]]:
    rows = conn.execute(
        """SELECT run_id, decision, target_key, (evidence ->> 'n')::int AS n
           FROM linker_decisions WHERE broadcast_artist_id = %s ORDER BY n""",
        (name.id,),
    ).fetchall()
    return [(r["run_id"], r["decision"], r["target_key"], r["n"]) for r in rows]


def test_0062_is_applied_and_its_index_refuses_a_second_copy_in_a_run(conn: Conn) -> None:
    styx = log_name(conn, "STYX", "pending")
    target = f"mbid:{STYX}"
    _insert(conn, styx, RUN, "link", target, 1)
    _insert(conn, styx, RUN, "wait", None, 2)
    _insert(conn, styx, None, "link", target, 3)
    _insert(conn, styx, None, "link", target, 4)  # no run: kept every time

    assert _applied(conn)
    assert _exists(conn, INDEX)
    for decision, key in (("link", target), ("wait", None)):
        with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
            _insert(conn, styx, RUN, decision, key, 5)


def test_the_rollback_drops_the_index_and_forgets_0062(conn: Conn) -> None:
    styx = log_name(conn, "STYX", "pending")

    conn.execute(ROLLBACK.read_text(encoding="utf-8"))

    assert not _exists(conn, INDEX)
    assert not _applied(conn)
    _insert(conn, styx, RUN, "wait", None, 1)
    _insert(conn, styx, RUN, "wait", None, 2)
    assert len(_kept(conn, styx)) == 2


def test_0062_runs_again_after_the_rollback_and_keeps_each_runs_first_copy(conn: Conn) -> None:
    """The copies recorded while the index was gone go, all but the earliest of each."""
    styx = log_name(conn, "STYX", "pending")
    target = f"mbid:{STYX}"
    conn.execute(ROLLBACK.read_text(encoding="utf-8"))
    for n in (2, 1, 3):  # one link, three copies: the one at T0 + 1 is the first
        _insert(conn, styx, RUN, "link", target, n)
    for n in (5, 4):  # one wait, two copies
        _insert(conn, styx, RUN, "wait", None, n)
    _insert(conn, styx, RUN, "suggest", target, 6)  # another kind: kept
    _insert(conn, styx, "run-costs-2", "link", target, 7)  # another run: kept
    _insert(conn, styx, None, "link", target, 8)  # no run: both kept
    _insert(conn, styx, None, "link", target, 9)

    conn.execute(MIGRATION.read_text(encoding="utf-8"))

    assert _kept(conn, styx) == [
        (RUN, "link", target, 1),
        (RUN, "wait", None, 4),
        (RUN, "suggest", target, 6),
        ("run-costs-2", "link", target, 7),
        (None, "link", target, 8),
        (None, "link", target, 9),
    ]
    assert _exists(conn, INDEX)
