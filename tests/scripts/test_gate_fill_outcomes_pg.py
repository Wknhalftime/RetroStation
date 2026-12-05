"""The fill driver's outcome records (``scripts/gate_fill.py``) through a live run on the bench
database: the fill's real tasks and the real ``MusicBrainzApiClient``, with only the network a
stand-in behind ``httpx.HTTPTransport`` (the rig's ``MbServer``), as ``test_gate_fill_pg.py``
runs the driver. ``test_gate_fill_outcomes.py`` is the half with no database.

- **R1, R2, R4:** a live run named ``--outcomes`` writes one JSON Lines record a request: the
  payoff's 200, the tail's 503 with its Retry-After and its body's first 200 characters, and the
  alias search's 200 whose connection dropped mid-body, under its exception. The password is in
  neither the file nor the output.
- **R3:** the run's output counts them right after "the guard let through: …", then the
  Retry-After values seen; a live run with no ``--outcomes`` (optional, R4 as amended) prints
  them too.
- **R5:** the fill counts the run as before: the tail's call and the alias step's FAILED, the
  payoff's answered, the same requests in the same order.
- **R4:** a run refused before its first request (a run in progress, no room left in the tail)
  makes no file; a run that asks nothing leaves an empty one, and reads "outcomes: none".
- The smoke prints no outcomes.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from huey.storage import MemoryStorage
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from backend.tasks import cache_fill_tasks
from tests.integration.cache_fill_rig import (
    Asked,
    MbServer,
    catalog_artist,
    library_file,
    line,
    log_name,
    nonzero,
)
from tests.scripts.gate_world import load_tool

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 5, 9, tzinfo=UTC)
BUSY = "Your requests are exceeding the allowable rate limit. Please see the documentation. " * 4
DROPPED = "peer closed connection without sending complete message body (incomplete chunked read)"


def mbid(n: int) -> str:
    return f"{n:08x}-0000-4000-8000-000000000000"


PAYOFF = Asked("name_title", ("HEART",), "Barracuda")
TAIL = Asked("name_title", ("HEART",), "Magic Man")
ALIASES = Asked("aliases", mbids=frozenset({mbid(30)}))


def seed(conn: Conn) -> None:
    """A payoff pair, a tail pair and the catalog's one MBID, as the locked pg file seeds them."""
    heart = log_name(conn, "HEART")
    line(conn, heart, "Barracuda", plays=5)  # payoff: a present file holds the title
    library_file(conn, "Barracuda", mbids=[mbid(1)])
    line(conn, heart, "Magic Man", plays=50)  # tail: no file holds it
    catalog_artist(conn, "Santana", mbid(30))  # aliases
    conn.commit()


class Chunks(httpx.SyncByteStream):
    """A body as a connection gives it, with *drop* raised after the chunks when given."""

    def __init__(self, *chunks: bytes, drop: BaseException | None = None) -> None:
        self.chunks = chunks
        self.drop = drop

    def __iter__(self) -> Iterator[bytes]:
        yield from self.chunks
        if self.drop is not None:
            raise self.drop


def busy() -> httpx.Response:
    headers = {"Retry-After": "1", "Content-Type": "text/plain; charset=utf-8"}
    body = BUSY.encode()
    return httpx.Response(503, headers=headers, stream=Chunks(body[:50], body[50:]))


def dropped() -> httpx.Response:
    drop = httpx.RemoteProtocolError(DROPPED)
    stream = Chunks(b'{"artists": [{"id": "', drop=drop)
    return httpx.Response(200, headers={"Content-Type": "application/json"}, stream=stream)


@dataclass
class Network(MbServer):
    """The rig's MusicBrainz, with streamed answers of its own by title or alias MBID."""

    streamed: dict[str, Any] = field(default_factory=dict)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        answered = super().__call__(request)
        asked = self.requests[-1]
        for key in (asked.title, *sorted(asked.mbids)):
            if key and key in self.streamed:
                made: httpx.Response = self.streamed[key]()
                return made
        return answered


# --- the password kept out of what a failing test prints (as test_gate_fill_pg.py does) ---------


def password_of(dsn: str) -> str | None:
    password = psycopg.conninfo.conninfo_to_dict(dsn).get("password")
    return None if password is None else str(password)


def masked(text: str, dsn: str) -> str:
    password = password_of(dsn)
    return text.replace(password, "***") if password else text


class MaskedDsn(str):
    """A DSN whose repr masks its password."""

    __slots__ = ()

    def __repr__(self) -> str:
        return repr(masked(str(self), self))


@pytest.fixture
def bench(bench: str) -> MaskedDsn:
    return MaskedDsn(bench)


def no_password_in(bench: str, **shown: str) -> None:
    """The bench password is in none of the named texts; a failure names them, never their
    contents."""
    password = password_of(bench)
    if password:
        held = [name for name, text in shown.items() if password in text]
        assert not held, f"the password was shown in: {', '.join(held)}"


def drive(
    gate_fill: ModuleType, capsys: pytest.CaptureFixture[str], bench: str, *args: str
) -> tuple[int, str]:
    """``main(["--dsn", bench, *args])``: its exit code and stdout, checked for the password as
    soon as ``main`` ends, then shown again masked."""
    try:
        code: int = gate_fill.main(["--dsn", bench, *args])
    finally:
        shown = capsys.readouterr()
        no_password_in(bench, stdout=shown.out, stderr=shown.err)
        sys.stdout.write(masked(shown.out, bench))
        sys.stderr.write(masked(shown.err, bench))
    return code, shown.out


# --- fixtures -----------------------------------------------------------------------------------


@pytest.fixture
def gate_fill() -> ModuleType:
    return load_tool("gate_fill")


@pytest.fixture
def server(bench: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Network]:
    """MusicBrainz, behind the transport every real client sends through."""
    observer: Conn = psycopg.connect(bench, row_factory=dict_row, autocommit=True)
    stand_in = Network(observer)

    def network(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        return stand_in(request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", network)
    yield stand_in
    observer.close()


@pytest.fixture
def queue(
    process_env: None,
    queue_in_memory: MemoryStorage,
    no_rate_limit: None,
    monkeypatch: pytest.MonkeyPatch,
) -> MemoryStorage:
    """Huey's queue in memory and empty, and the fill's pause after a refusal not slept."""
    queue_in_memory.flush_queue()
    queue_in_memory.flush_schedule()
    monkeypatch.setattr(cache_fill_tasks, "sleep", lambda _seconds: None)
    return queue_in_memory


def fill_rows(conn: Conn) -> list[dict[str, Any]]:
    conn.rollback()
    rows = conn.execute(
        """SELECT status, progress_data FROM progress_tracking
           WHERE task_type = 'mb_cache_fill' ORDER BY started_at, updated_at"""
    ).fetchall()
    return [{"status": r["status"], **dict(r["progress_data"])} for r in rows]


def fill_row(conn: Conn, *, status: str, progress: dict[str, Any]) -> str:
    """An earlier run's batch row, committed. Returns its task id."""
    task_id = f"mb_cache_fill:{uuid4()}"
    conn.execute(
        """INSERT INTO progress_tracking
               (task_id, task_type, status, progress_data, started_at, updated_at)
           VALUES (%s, 'mb_cache_fill', %s, %s, %s, %s)""",
        (task_id, status, Jsonb({"run_started_at": T0.isoformat(), **progress}), T0, T0),
    )
    conn.commit()
    return task_id


def after(out: str, first: str) -> list[str]:
    """The two lines after the output's line *first*."""
    lines = out.splitlines()
    at = lines.index(first)
    return lines[at + 1 : at + 3]


# --- a live run ---------------------------------------------------------------------------------


def test_a_live_run_records_each_requests_outcome_and_prints_their_counts(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: Network,
    queue: MemoryStorage,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    seed(conn)
    server.streamed = {"Magic Man": busy, mbid(30): dropped}
    path = tmp_path / "run-3-outcomes.jsonl"

    code, out = drive(
        gate_fill,
        capsys,
        bench,
        "--live",
        "--payoff",
        "10",
        "--tail",
        "10",
        "--outcomes",
        str(path),
    )

    written = path.read_text(encoding="utf-8")
    no_password_in(bench, outcomes_file=written)
    assert code == 0
    assert after(out, "the guard let through: 1 aliases, 2 name_title") == [
        "outcomes: 200 × 1, 503 × 1, RemoteProtocolError × 1",
        "Retry-After seen: 1 × 1",
    ]
    records = [json.loads(text) for text in written.splitlines()]
    assert [(r["kind"], r["status"], r["error"], r["retry_after"], r["body"]) for r in records] == [
        ("name_title", 200, None, None, None),
        ("name_title", 503, None, "1", BUSY[:200]),
        ("aliases", 200, "RemoteProtocolError", None, None),
    ]
    assert [r["message"] for r in records] == [None, None, DROPPED]
    times = [datetime.fromisoformat(r["at"]) for r in records]
    assert all(t.utcoffset() == timedelta(0) for t in times)  # UTC
    assert times == sorted(times)
    # The fill counted the run as it would have with no records kept (R5).
    assert server.requests == [PAYOFF, TAIL, ALIASES]
    row = fill_rows(conn)[-1]
    assert (row["status"], row["requests"]) == ("completed", 3)
    assert nonzero(row["calls"]) == {"payoff": 1, "tail": 1, "aliases": 1}
    assert nonzero(row["failed"]) == {"tail": 1, "aliases": 1}


def test_a_live_run_with_no_outcomes_file_still_prints_the_counts(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: Network,
    queue: MemoryStorage,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``--outcomes`` is optional (R4 as amended 2026-12-05): a live run without it still prints
    the counts (R3)."""
    seed(conn)
    server.streamed = {"Magic Man": busy}

    code, out = drive(gate_fill, capsys, bench, "--live", "--payoff", "10", "--tail", "10")

    assert code == 0
    assert after(out, "the guard let through: 1 aliases, 2 name_title") == [
        "outcomes: 200 × 2, 503 × 1",
        "Retry-After seen: 1 × 1",
    ]


def test_a_refused_run_makes_no_outcomes_file_and_a_run_asking_nothing_an_empty_one(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: Network,
    queue: MemoryStorage,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    running = fill_row(conn, status="running", progress={"calls": {"tail": 40}})
    path = tmp_path / "outcomes.jsonl"
    live = ["--live", "--payoff", "0", "--tail", "0", "--outcomes", str(path)]

    code, out = drive(gate_fill, capsys, bench, *live)

    assert code == 1
    assert "did not start" in out
    assert not path.exists()  # the next try can name the same file

    conn.execute("UPDATE progress_tracking SET status = 'failed' WHERE task_id = %s", (running,))
    conn.commit()
    code, out = drive(gate_fill, capsys, bench, *live)

    assert code == 0
    assert server.requests == []
    assert path.read_text(encoding="utf-8") == ""
    assert after(out, "the guard let through: nothing") == [
        "outcomes: none",
        "Retry-After seen: none",
    ]


def test_a_run_with_no_room_left_in_the_tail_makes_no_outcomes_file(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: Network,
    queue: MemoryStorage,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    fill_row(conn, status="completed", progress={"calls": {"tail": 4_000}})
    path = tmp_path / "outcomes.jsonl"

    live = ["--live", "--payoff", "0", "--tail", "101", "--outcomes", str(path)]

    try:
        with pytest.raises(SystemExit, match="over what is left of the tail"):
            gate_fill.main(["--dsn", bench, *live])
    finally:
        shown = capsys.readouterr()
        no_password_in(bench, stdout=shown.out, stderr=shown.err)

    assert not path.exists()
    assert server.requests == []


def test_the_smoke_prints_no_outcomes(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: Network,
    queue: MemoryStorage,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(conn)

    code, out = drive(gate_fill, capsys, bench, "--smoke")

    assert code == 0
    assert "the guard let through: nothing" in out.splitlines()
    assert not any(text.startswith(("outcomes:", "Retry-After")) for text in out.splitlines())
