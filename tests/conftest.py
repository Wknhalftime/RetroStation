from __future__ import annotations

import contextlib
import fnmatch
import os
import uuid
import warnings
from collections.abc import Generator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import sql as pg_sql

# Tables emptied before every DB test. Tables that reference any of these by foreign key are
# emptied too, as TRUNCATE ... CASCADE used to do (e.g. station_identity_plays, station_liners).
_RESET_TABLES: tuple[str, ...] = (
    "play_events", "track_identities", "broadcast_artists",
    "playlists", "broadcast_days", "stations",
    "matches", "mapping_rules",
    "artists", "works", "recordings",
    "library_files", "library_quarantine",
    "song_masters", "format_overrides",
    "mb_cache", "progress_tracking", "user_settings",
    "system_logs",
    "library_folder_staged_hashes", "library_folders",
    "stream_cues", "library_suggestions", "artist_names", "artist_merges",
)  # fmt: skip

# (child, parent, blocks): blocks is true for NO ACTION / RESTRICT keys, the only ones that
# refuse a parent delete. CASCADE / SET NULL / SET DEFAULT keys let the parent go first.
_FOREIGN_KEYS_SQL = """
    SELECT child.relname, parent.relname, k.confdeltype IN ('a', 'r')
    FROM pg_constraint k
    JOIN pg_class child ON child.oid = k.conrelid
    JOIN pg_class parent ON parent.oid = k.confrelid
    JOIN pg_namespace ns ON ns.oid = child.relnamespace
    WHERE k.contype = 'f' AND ns.nspname = 'public'
"""


def _reset_order(roots: tuple[str, ...], keys: list[tuple[str, str, bool]]) -> list[str]:
    """Return *roots* plus every table referencing them, in an order DELETE can empty them.

    *keys* are (child, parent, blocks) foreign keys. Every referencing table joins the set,
    as TRUNCATE ... CASCADE would empty it. A blocking key puts its child before its parent;
    a CASCADE or SET NULL key imposes no order, which is what lets a cycle such as
    library_files <-> performances (SET NULL one way) be emptied at all.
    """
    referenced_by: dict[str, set[str]] = {}
    blocked_by: dict[str, set[str]] = {}
    for child, parent, blocks in keys:
        if child == parent:
            continue  # one DELETE empties the table; a NO ACTION self-key checks at its end
        referenced_by.setdefault(parent, set()).add(child)
        if blocks:
            blocked_by.setdefault(parent, set()).add(child)
    tables = set(roots)
    pending = list(roots)
    while pending:
        for child in referenced_by.get(pending.pop(), set()):
            if child not in tables:
                tables.add(child)
                pending.append(child)
    order: list[str] = []
    left = set(tables)
    while left:
        ready = sorted(t for t in left if not (blocked_by.get(t, set()) & left))
        if not ready:
            raise RuntimeError(f"blocking foreign-key cycle among {sorted(left)}; cannot reset")
        order += ready
        left -= set(ready)
    return order


def _reset_statement(conn: psycopg.Connection[Any]) -> pg_sql.Composed:
    """Build the per-test reset: one DELETE per table, in one round trip.

    DELETE rather than TRUNCATE: on the dev machine a TRUNCATE of these tables takes about
    850 ms even when they are empty (it swaps every table's and index's files), against about
    1 ms for DELETE on the near-empty tables a test leaves behind (measured 2026-12-06).
    Row-level DELETE fires the station_identity_plays triggers, which only subtract; that
    table is itself emptied because it references stations.
    """
    keys = [(str(c), str(p), bool(b)) for c, p, b in conn.execute(_FOREIGN_KEYS_SQL).fetchall()]
    return pg_sql.SQL("; ").join(
        pg_sql.SQL("DELETE FROM {}").format(pg_sql.Identifier(table))
        for table in _reset_order(_RESET_TABLES, keys)
    )


# Test files that create and DROP whole databases (the gate tool's clone tests). A DROP DATABASE
# waits for a server-wide checkpoint, which under a 16-worker run outlasts the 60 s default
# timeout, and pytest-timeout then kills the worker ("node down: Not properly terminated").
# These tests share one xdist worker (`--dist loadgroup` in pyproject), so only one drop runs at
# a time while the rest of the suite stays parallel, and get a longer ceiling. Matched by path
# so the locked test files need no edit.
_ONE_WORKER_DB_FILES: tuple[str, ...] = ("tests/scripts/test_gate.py",)
_ONE_WORKER_GROUP = "whole-database"
_ONE_WORKER_TIMEOUT_S = 900


@pytest.hookimpl(tryfirst=True)  # before xdist reads xdist_group marks into the node ids
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Pin the whole-database test files to one xdist worker with a longer timeout."""
    for item in items:
        if not item.path.is_relative_to(config.rootpath):
            continue
        relative = item.path.relative_to(config.rootpath).as_posix()
        if any(fnmatch.fnmatch(relative, pattern) for pattern in _ONE_WORKER_DB_FILES):
            item.add_marker(pytest.mark.xdist_group(_ONE_WORKER_GROUP))
            if item.get_closest_marker("timeout") is None:
                item.add_marker(pytest.mark.timeout(_ONE_WORKER_TIMEOUT_S))


@pytest.fixture(scope="session")
def _musicbrainz_clock_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("musicbrainz-clock")


@pytest.fixture(autouse=True)
def _musicbrainz_clock_of_the_test(
    _musicbrainz_clock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Give each test a MusicBrainz clock (and so a hold file, AUD-R105) of its own.

    The machine-wide clock lives in the system temp folder, where the dev stack's API and
    worker read it too: a test that recorded a Retry-After hold there would hold the dev
    stack's real calls, and a test would wait out whatever the last one left. A test that
    passes its own ``clock`` path is unaffected.
    """
    from backend.services import mb_clock

    clock = _musicbrainz_clock_dir / f"{uuid.uuid4().hex}.clock"
    monkeypatch.setattr(mb_clock, "CLOCK_PATH", clock)


TEST_DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://retrostation:retrostation-dev@localhost:5432/retrostation_test",
)


@pytest.fixture(scope="session")
def db_url(worker_id: str) -> str:
    """Return a worker-specific DB URL to isolate parallel test workers.

    master  → retrostation_test          (sequential run or CI without -n)
    gw0     → retrostation_test_gw0
    gw1     → retrostation_test_gw1
    …
    """
    if worker_id == "master":
        return TEST_DATABASE_URL
    params = psycopg.conninfo.conninfo_to_dict(TEST_DATABASE_URL)
    params["dbname"] = f"{params['dbname']}_{worker_id}"
    return psycopg.conninfo.make_conninfo(**params)


_TEST_DB_SETTINGS: tuple[tuple[str, str], ...] = (
    # Performance: skip WAL fsync wait on commit. Safe because crash durability
    # doesn't matter for test DBs — the worker DB is rebuilt from scratch every
    # session. Never apply to production.
    ("synchronous_commit", "off"),
    # Safety: bound runaway queries. Top legitimate test query is ~4s (CSV E2E);
    # 15s leaves 3.75x headroom. Anything longer is a hang worth surfacing.
    ("statement_timeout", "15s"),
    # Safety: cap lock waits. The per-test reset is ~1 ms under no contention;
    # 5s means any real lock contention (e.g. a leaked ACCESS EXCLUSIVE from
    # another worker) surfaces as a test failure instead of a job-wide hang.
    ("lock_timeout", "5s"),
    # Safety: kill connections left idle-in-transaction by a test that forgot
    # to commit/rollback. Prevents ACCESS EXCLUSIVE / row locks from pinning
    # other workers. 30s is 6x the longest expected fixture setup.
    ("idle_in_transaction_session_timeout", "30s"),
)


_TEST_DB_PREFIX = "retrostation_test"

# Fast local tablespace for test databases, created by hand on dev machines
# that have one; falls back to the default tablespace when absent, so CI and
# other machines still work.
_TEST_TABLESPACE = "retrostation_test_ts"


def _assert_test_dbname(dbname: str) -> None:
    """Refuse to create or alter any database that isn't a test database.

    Rules out misconfiguration pointing tests at a prod URL.
    """
    if not dbname.startswith(_TEST_DB_PREFIX):
        raise RuntimeError(f"refusing to touch non-test database {dbname!r}")


def _test_tablespace_clause(admin_conn: psycopg.Connection[Any]) -> pg_sql.Composable:
    """Return a ``TABLESPACE`` clause for ``CREATE DATABASE`` when it exists.

    Checks `pg_tablespace` for `retrostation_test_ts` so a machine without the
    fast tablespace (CI, a fresh dev box) falls back to the default tablespace.
    """
    exists = admin_conn.execute(
        "SELECT 1 FROM pg_tablespace WHERE spcname = %s", (_TEST_TABLESPACE,)
    ).fetchone()
    if exists:
        return pg_sql.SQL(" TABLESPACE {}").format(pg_sql.Identifier(_TEST_TABLESPACE))
    return pg_sql.SQL("")


def _create_test_database(admin_conn: psycopg.Connection[Any], dbname: str) -> None:
    """CREATE DATABASE dbname, placing it in the fast test tablespace if present.

    Hard safety gate: refuses unless the dbname begins with the test prefix.
    An existing database is never moved here — `ALTER DATABASE ... SET
    TABLESPACE` needs no other connections and could disrupt other sessions,
    so that migration (if ever wanted) must be done by hand, not by this fixture.
    """
    _assert_test_dbname(dbname)
    admin_conn.execute(
        pg_sql.SQL("CREATE DATABASE {}{}").format(
            pg_sql.Identifier(dbname), _test_tablespace_clause(admin_conn)
        )
    )


def _apply_test_db_tuning(admin_conn: psycopg.Connection[Any], dbname: str) -> None:
    """Apply test-only, performance-and-safety settings to a test database.

    Scoped via `ALTER DATABASE`, inherited by every new connection to this DB
    (fixture conns, app pool, seed helpers). Takes effect only for connections
    opened AFTER this runs; clean_db runs first in the fixture chain, so all
    downstream conns inherit the settings.

    Hard safety gate: refuses unless the dbname begins with the test prefix.
    Rules out misconfiguration pointing tests at a prod URL.
    """
    _assert_test_dbname(dbname)
    for setting, value in _TEST_DB_SETTINGS:
        admin_conn.execute(
            pg_sql.SQL("ALTER DATABASE {} SET {} = {}").format(
                pg_sql.Identifier(dbname),
                pg_sql.Identifier(setting),
                pg_sql.Literal(value),
            )
        )


@pytest.fixture(scope="session")
def clean_db(db_url: str, worker_id: str) -> None:
    """Ensure the worker DB exists, then drop and recreate its public schema.

    A missing database is created in `retrostation_test_ts` when that
    tablespace exists (falling back to the default tablespace otherwise), for
    both the per-worker (`_gwN`) path and the `-n 0` / master path — the
    latter used to require the database to already exist, which was a
    recurring footgun. An existing database is never moved to the tablespace;
    see `_create_test_database`.

    The admin connection to the ``postgres`` maintenance DB is required when
    ``worker_id != "master"`` (to CREATE DATABASE for the per-worker suffix)
    and optional for ``"master"`` (used to CREATE DATABASE if missing and to
    ALTER DATABASE for tuning). If the test role lacks CONNECT privilege on
    ``postgres``, the master branch degrades gracefully: a warning is emitted
    and creation/tuning is skipped, so the suite still runs as long as the
    database already exists.
    """
    params = psycopg.conninfo.conninfo_to_dict(db_url)
    dbname = params["dbname"]
    admin_params = dict(params)
    admin_params["dbname"] = "postgres"
    admin_url = psycopg.conninfo.make_conninfo(**admin_params)

    try:
        admin_cm = psycopg.connect(admin_url, autocommit=True)
    except psycopg.OperationalError as exc:
        if worker_id != "master":
            # Per-worker DBs REQUIRE admin access; no safe fallback.
            raise
        warnings.warn(
            f"tests: could not connect to 'postgres' maintenance DB ({exc}); "
            "skipping database creation/tuning (synchronous_commit/statement_timeout/"
            "lock_timeout/idle_in_transaction_session_timeout). The suite will "
            "still run but slower and without the runaway-query safety nets, "
            "provided the database already exists.",
            stacklevel=1,
        )
    else:
        with admin_cm as admin_conn:
            exists = admin_conn.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (dbname,)
            ).fetchone()
            if not exists:
                _create_test_database(admin_conn, dbname)
            # Apply unsafe-but-fast settings scoped to this test DB only.
            # Takes effect for connections opened AFTER this runs (which is fine:
            # clean_db runs first in the fixture chain).
            _apply_test_db_tuning(admin_conn, dbname)

    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
        conn.execute("CREATE SCHEMA public")


@pytest.fixture(scope="session")
def _migrated_db_url(clean_db: None, db_url: str) -> str:
    from backend.db.migrations import run_migrations

    with psycopg.connect(db_url) as conn:
        run_migrations(conn)
        conn.commit()
    return db_url


class _SessionConnHolder:
    """Mutable holder so migrated_db can swap in a fresh connection on failure.

    The raw Connection object cannot be mutated in place; yielding a holder lets
    the per-test fixture replace a broken session connection without leaving the
    old one cached for subsequent tests (which would re-incur the reconnect
    cost and mask the underlying fault).
    """

    def __init__(self, db_url: str) -> None:
        self._db_url = db_url
        self.conn: psycopg.Connection[Any] = psycopg.connect(db_url, autocommit=True)

    def reconnect(self) -> None:
        # Broken conn may refuse close(); drop it regardless.
        with contextlib.suppress(psycopg.Error):
            self.conn.close()
        self.conn = psycopg.connect(self._db_url, autocommit=True)

    def close(self) -> None:
        with contextlib.suppress(psycopg.Error):
            self.conn.close()


@pytest.fixture(scope="session")
def _db_session_conn(
    _migrated_db_url: str,
) -> Generator[_SessionConnHolder]:
    """Session-scope autocommit connection reused across all migrated_db calls.

    Each xdist worker owns its own DB (db_url fixture), so one connection per
    worker. Reusing amortizes ~45 ms psycopg handshake across ~120 tests.
    Autocommit means no wrapping transaction — safe to share across tests for
    the reset statement. Do NOT open transactions on this connection.
    """
    holder = _SessionConnHolder(_migrated_db_url)
    try:
        yield holder
    finally:
        holder.close()


@pytest.fixture(scope="session")
def _reset_sql(_db_session_conn: _SessionConnHolder) -> pg_sql.Composed:
    """The per-test reset statement, built once per worker from the migrated schema."""
    return _reset_statement(_db_session_conn.conn)


@pytest.fixture
def migrated_db(
    _migrated_db_url: str,
    _db_session_conn: _SessionConnHolder,
    _reset_sql: pg_sql.Composed,
) -> str:
    """Per-test fixture: empties the reset tables then returns the DB URL."""
    try:
        _db_session_conn.conn.execute(_reset_sql)
    except psycopg.OperationalError:
        # Session conn dropped (idle timeout etc.); invalidate and reconnect so
        # later tests don't keep paying the exception+reconnect path.
        _db_session_conn.reconnect()
        _db_session_conn.conn.execute(_reset_sql)
    return _migrated_db_url
