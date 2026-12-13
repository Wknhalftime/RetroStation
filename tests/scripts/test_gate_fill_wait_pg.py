"""The fill driver's wait alternation (``scripts/gate_fill.py``; 4.2 D30, 4.1 D26; AUD-R106)
through live runs on the bench database: the fill's real tasks and the real
``MusicBrainzApiClient``, with only the network a stand-in behind ``httpx.HTTPTransport`` (the
rig's ``MbServer``), as ``test_gate_fill_retry_pg.py`` runs the driver.
``test_gate_fill_wait.py`` is the half with no database.

The clocks are stand-ins: the machine-wide clock's turns wait for nothing; the fill's wait after
a failed call steps the rig's clock instead of sleeping (``MbServer.pauses``); the run's wall
clock (``cache_fill_tasks.utc_now``) and the guard's steady clock (``gate_fill.monotonic``) both
read the rig's clock, at 30 s a request. Each batch makes one call here (the driver's limits
leaked to ``batch_calls=1``), so a run's payoff, tail and alias calls are three batches: fixed,
growing, fixed.

- **W1:** with ``--alternate-wait`` the payoff's refusal, its batch's last call, waits D10's 10 s
  in place (AUD-R094 (3)); the tail's, in the growing batch and second in a row, picks 20 s,
  which no call of its batch follows, so the run is handed on with the wait's end and the alias
  batch waits out the 20 s before its request. Without it both waits are 10 s. The app's
  ``FILL_LIMITS`` is put back after.
- **W2:** each outcome record holds its batch's wait rule and the seconds waited before it.
- **W4:** the wait lines follow the pace line: the keep rule's line, then a line a side.
- **W5:** the caps line names the alternation of waits.
- **In process:** the start's guard reads the captured queue and an empty schedule, never
  Huey's own.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import psycopg
import pytest
from huey.storage import MemoryStorage
from psycopg.rows import DictRow, dict_row

from backend.services import mb_clock
from backend.services.cache_fill_constants import FILL_LIMITS
from backend.tasks import cache_fill_tasks
from backend.tasks.huey_app import huey
from tests.integration.cache_fill_rig import (
    Asked,
    MbServer,
    catalog_artist,
    library_file,
    line,
    log_name,
)
from tests.scripts.gate_world import load_tool

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 13, 22, 0, tzinfo=UTC)
SECONDS_A_REQUEST = 30.0


def mbid(n: int) -> str:
    return f"{n:08x}-0000-4000-8000-000000000000"


PAYOFF = Asked("name_title", ("HEART",), "Barracuda")
TAIL = Asked("name_title", ("HEART",), "Magic Man")
ALIASES = Asked("aliases", mbids=frozenset({mbid(30)}))
LIVE = ["--live", "--payoff", "10", "--tail", "10"]


def seed(conn: Conn) -> None:
    """A payoff pair, a tail pair and the catalog's one MBID, as the locked pg files seed them."""
    heart = log_name(conn, "HEART")
    line(conn, heart, "Barracuda", plays=5)  # payoff: a present file holds the title
    library_file(conn, "Barracuda", mbids=[mbid(1)])
    line(conn, heart, "Magic Man", plays=50)  # tail: no file holds it
    catalog_artist(conn, "Santana", mbid(30))  # aliases
    conn.commit()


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
def server(bench: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[MbServer]:
    """MusicBrainz, behind the transport every real client sends through, 30 s a request on its
    clock; the run's wall clock reads that clock, and the fill's wait steps it."""
    observer: Conn = psycopg.connect(bench, row_factory=dict_row, autocommit=True)
    stand_in = MbServer(observer, seconds_per_call=SECONDS_A_REQUEST)

    def network(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        return stand_in(request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", network)
    monkeypatch.setattr(cache_fill_tasks, "utc_now", lambda: T0 + timedelta(seconds=stand_in.clock))
    monkeypatch.setattr(cache_fill_tasks, "sleep", stand_in.pause)
    yield stand_in
    observer.close()


@pytest.fixture
def gate_fill(server: MbServer, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The driver, its live limits leaked to one call a batch (three batches a run here), and
    its steady clock the rig's."""
    tool = load_tool("gate_fill")
    real = tool.fill_limits

    def one_call_a_batch(base: Any, *, payoff: int, tail: int) -> Any:
        return replace(real(base, payoff=payoff, tail=tail), batch_calls=1)

    monkeypatch.setattr(tool, "fill_limits", one_call_a_batch)
    monkeypatch.setattr(tool, "monotonic", lambda: server.clock)
    return tool


@pytest.fixture
def turns(
    process_env: None,
    queue_in_memory: MemoryStorage,
    no_rate_limit: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Huey's queue in memory and empty, its schedule never read by the driver, and the
    machine-wide clock's turns waiting for nothing."""
    queue_in_memory.flush_queue()
    queue_in_memory.flush_schedule()

    def not_the_schedule(*_args: Any, **_kwargs: Any) -> list[Any]:
        raise AssertionError("the driver read Huey's own schedule")

    monkeypatch.setattr(huey, "scheduled", not_the_schedule)
    monkeypatch.setattr(mb_clock, "wait_turn", lambda: None)


def after(out: str, first: str, count: int) -> list[str]:
    """The *count* lines after the output's first line starting *first*."""
    lines = out.splitlines()
    at = next(n for n, text in enumerate(lines) if text.startswith(first))
    return lines[at + 1 : at + 1 + count]


def caps_line(out: str) -> str:
    [found] = [text for text in out.splitlines() if text.startswith("caps: ")]
    return found


def records_of(path: Path) -> list[dict[str, Any]]:
    return [json.loads(text) for text in path.read_text(encoding="utf-8").splitlines()]


WAIT_LINES = ("refused right after a refusal", "wait fixed", "wait growing", "by wait")


# --- W1, W2, W5: each batch's wait and each record's -------------------------------------------


def test_an_alternating_run_grows_the_wait_every_other_batch(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: MbServer,
    turns: None,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Payoff refused at 0-30 s (fixed: 10 s in place, to 40 s); the tail refused at 40-70 s
    (growing, second in a row: 20 s, handed on); the aliases batch waits 70-90 s, then asks."""
    seed(conn)
    server.script = ["503", "503", None]
    path = tmp_path / "outcomes.jsonl"

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--alternate-wait", "--outcomes", str(path))

    written = path.read_text(encoding="utf-8")
    no_password_in(bench, outcomes_file=written)
    assert code == 0
    assert server.requests == [PAYOFF, TAIL, ALIASES]  # every other rule as D4 sets it
    assert server.pauses == [(1, 10.0), (2, 20.0)]
    records = records_of(path)
    assert [r["wait"] for r in records] == ["fixed", "growing", "fixed"]
    assert [r["waited"] for r in records] == [None, 10.0, 20.0]
    assert [r["attempts"] for r in records] == [1, 1, 1]  # the tries stay frozen
    assert [r["agent"] for r in records] == ["new", "new", "new"]  # and the tag
    assert caps_line(out).endswith(
        ", alternating a fixed 10 s / a growing 10, 20, 40, 80 s pause by batch, a 1.1 s pace,"
        " 120 minutes a run"
    )
    assert cache_fill_tasks.FILL_LIMITS is FILL_LIMITS  # the app's limits put back


def test_a_run_without_the_option_waits_10_s_after_each_refusal(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: MbServer,
    turns: None,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    seed(conn)
    server.script = ["503", "503", None]
    path = tmp_path / "outcomes.jsonl"

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--outcomes", str(path))

    assert code == 0
    assert server.requests == [PAYOFF, TAIL, ALIASES]
    assert server.pauses == [(1, 10.0), (2, 10.0)]
    records = records_of(path)
    assert [r["wait"] for r in records] == ["fixed"] * 3
    assert [r["waited"] for r in records] == [None, 10.0, 10.0]
    assert caps_line(out).endswith(", a 10 s pause, a 1.1 s pace, 120 minutes a run")
    assert not any(text.startswith(WAIT_LINES) for text in out.splitlines())


# --- W4: the report -----------------------------------------------------------------------------


def test_the_wait_lines_follow_the_pace_line(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: MbServer,
    turns: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(conn)
    server.script = ["503", "503", None]

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--alternate-wait")

    assert code == 0
    assert after(out, "pace 1.1 s: ", 3) == [
        "refused right after a refusal (4.1 D26's keep rule: fewer): fixed 1 of 1 (100%),"
        " growing 0 of 1 (0%)",
        "wait fixed: 2 requests, 1 answered, 1 refused, 0 skipped; right after a refusal: 1, of"
        " them refused 1 (100%); after 2 or more in a row: 0, of them refused 0",
        "wait growing: 1 request, 0 answered, 1 refused, 0 skipped; right after a refusal: 1, of"
        " them refused 0 (0%); after 2 or more in a row: 1, of them refused 0 (0%)",
    ]
