"""The fill driver's pace (``scripts/gate_fill.py``; 4.2 D27, 4.1 D21, D22) through live runs on
the bench database: the fill's real tasks and the real ``MusicBrainzApiClient``, with only the
network a stand-in behind ``httpx.HTTPTransport`` (the rig's ``MbServer``), as
``test_gate_fill_pg.py`` runs the driver. ``test_gate_fill_pace.py`` is the half with no
database.

The machine-wide clock is a stand-in too: ``mb_clock.wait_turn`` notes the pace each turn was
taken at (``mb_clock.pace()``) and waits for nothing. Each batch makes one call here (the
driver's limits leaked to ``batch_calls=1``), so the run's three requests (payoff, tail,
aliases) are three batches, and the fill's 10 s wait after a refusal is not slept.

- **P1:** with ``--alternate-pace`` the batches take their turns at 1.1 s, 1.5 s, 1.1 s; without
  it, every batch at the fill's 1.1 s (4.1 D23). Either way the app's ``FILL_LIMITS`` is put
  back after.
- **P2:** each outcome record holds the pace its request's turn was taken at.
- **P4:** the pace lines follow the outcomes line and the Retry-After line, one a pace.
- **P5:** the caps line names the pace, or the alternation.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from dataclasses import replace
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
def gate_fill(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The driver, its live limits leaked to one call a batch: three batches a run here."""
    tool = load_tool("gate_fill")
    real = tool.fill_limits

    def one_call_a_batch(base: Any, *, payoff: int, tail: int) -> Any:
        return replace(real(base, payoff=payoff, tail=tail), batch_calls=1)

    monkeypatch.setattr(tool, "fill_limits", one_call_a_batch)
    return tool


@pytest.fixture
def server(bench: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[MbServer]:
    """MusicBrainz, behind the transport every real client sends through."""
    observer: Conn = psycopg.connect(bench, row_factory=dict_row, autocommit=True)
    stand_in = MbServer(observer)

    def network(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        return stand_in(request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", network)
    yield stand_in
    observer.close()


@pytest.fixture
def turns(
    process_env: None,
    queue_in_memory: MemoryStorage,
    no_rate_limit: None,
    monkeypatch: pytest.MonkeyPatch,
) -> list[float]:
    """Huey's queue in memory and empty, the fill's 10 s wait not slept, and the machine-wide
    clock's turns noted at their pace, waiting for nothing."""
    queue_in_memory.flush_queue()
    queue_in_memory.flush_schedule()
    monkeypatch.setattr(cache_fill_tasks, "sleep", lambda _seconds: None)
    taken: list[float] = []
    monkeypatch.setattr(mb_clock, "wait_turn", lambda: taken.append(mb_clock.pace()))
    return taken


def after(out: str, first: str, count: int) -> list[str]:
    """The *count* lines after the output's line *first*."""
    lines = out.splitlines()
    at = lines.index(first)
    return lines[at + 1 : at + 1 + count]


def caps_line(out: str) -> str:
    [found] = [text for text in out.splitlines() if text.startswith("caps: ")]
    return found


# --- P1, P2: the pace of each batch and each record ---------------------------------------------


def test_an_alternating_run_switches_the_pace_every_batch_from_11_s(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: MbServer,
    turns: list[float],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    seed(conn)
    path = tmp_path / "outcomes.jsonl"

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--alternate-pace", "--outcomes", str(path))

    written = path.read_text(encoding="utf-8")
    no_password_in(bench, outcomes_file=written)
    assert code == 0
    assert server.requests == [PAYOFF, TAIL, ALIASES]  # every other rule as D4 sets it
    assert turns == [1.1, 1.5, 1.1]
    records = [json.loads(text) for text in written.splitlines()]
    assert [r["pace"] for r in records] == turns  # each record holds its turn's pace
    assert caps_line(out).endswith(", alternating 1.1 s / 1.5 s by batch, 120 minutes a run")
    assert cache_fill_tasks.FILL_LIMITS is FILL_LIMITS  # the app's limits put back


def test_a_run_without_the_option_runs_every_batch_at_the_fills_pace(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: MbServer,
    turns: list[float],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    seed(conn)
    path = tmp_path / "outcomes.jsonl"

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--outcomes", str(path))

    assert code == 0
    assert server.requests == [PAYOFF, TAIL, ALIASES]
    assert turns == [1.1, 1.1, 1.1]
    records = [json.loads(text) for text in path.read_text(encoding="utf-8").splitlines()]
    assert [r["pace"] for r in records] == [1.1, 1.1, 1.1]
    assert caps_line(out).endswith(", a 10 s pause, a 1.1 s pace, 120 minutes a run")
    assert cache_fill_tasks.FILL_LIMITS is FILL_LIMITS


# --- P4: the pace lines -------------------------------------------------------------------------


def test_the_pace_lines_follow_the_retry_after_line(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: MbServer,
    turns: list[float],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The tail's search, at 1.5 s right after the payoff's answer, is refused; the alias
    search, at 1.1 s, follows that refusal."""
    seed(conn)
    server.fail = {"Magic Man": "503"}

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--alternate-pace")

    assert code == 0
    assert turns == [1.1, 1.5, 1.1]
    assert after(out, "the guard let through: 1 aliases, 2 name_title", 4) == [
        "outcomes: 200 × 2, 503 × 1",
        "Retry-After seen: none",
        "pace 1.1 s: 2 requests, 2 answered, 0 refused, 0 skipped; right after an answer: 0,"
        " of them refused 0; D14: 1.00 requests an answer (line 1.6), 0% refused (line 40%)",
        "pace 1.5 s: 1 request, 0 answered, 1 refused, 0 skipped; right after an answer: 1,"
        " of them refused 1 (100%); D14: no answer (line 1.6), 100% refused (line 40%)",
    ]


def test_the_smoke_prints_no_pace_lines(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: MbServer,
    turns: list[float],
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(conn)

    code, out = drive(gate_fill, capsys, bench, "--smoke")

    assert code == 0
    assert turns == []
    assert not any(text.startswith(("pace ", "by pace")) for text in out.splitlines())
