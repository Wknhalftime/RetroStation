"""The fill driver's retry alternation (``scripts/gate_fill.py``; 4.2 D28, 4.1 D23) through live
runs on the bench database: the fill's real tasks and the real ``MusicBrainzApiClient``, its
``_fetch`` and tenacity policy untouched, with only the network a stand-in behind
``httpx.HTTPTransport`` (the rig's ``MbServer``), as ``test_gate_fill_pace_pg.py`` runs the
driver. ``test_gate_fill_retry.py`` is the half with no database.

The clocks are stand-ins: the machine-wide clock's turns are noted at their pace and wait for
nothing; tenacity's own waits (its policy's 2 s, then 2 s) and the fill's 10 s pause after a
failed call are noted and step the rig's clock instead of sleeping; and the run's wall clock
(``cache_fill_tasks.utc_now``) reads the rig's clock, at 30 s a request, so the batch rows'
minutes are known. Each batch makes one call here (the driver's limits leaked to
``batch_calls=1``), so a run's payoff, tail and alias calls are three batches: 1 try, 3 tries,
1 try.

- **T1:** with ``--alternate-retry`` the tail's batch, the second, makes the client's own 3
  tries: a refused try is asked again after tenacity's 2 s, and no 10 s pause follows the call
  it answers. Without it every batch makes one try, and the refused call takes D10's 10 s. Both
  sides take their turns at the clock's 1.1 s, and the app's ``FILL_LIMITS`` is put back after.
- **T2:** each outcome record holds the tries of its batch.
- **T5:** the tries lines follow the pace line: the keep rule's line, then a line a side.
- **T6:** the caps line names the alternation of tries.
- **S9 under 3 tries:** a call whose 3 tries are all refused is one failed call, and D10's 10 s
  pause follows it.
- **The tail's ledger (4.2 D23; 4.1 D23, "Count 3-try songs"):** the tail's call answered on its
  third try counts 3 of D23's 4,100, one answered on its second counts 1, the report naming
  their requests beside them, and a later run's ``--tail`` is held to what is left
  (``test_gate_fill_requests.py``: L1-L4).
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
from backend.services.mb_client import MusicBrainzApiClient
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

T0 = datetime(2026, 12, 6, 22, 0, tzinfo=UTC)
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
    """MusicBrainz, behind the transport every real client sends through, 30 s a request on its
    clock; the run's wall clock reads that clock, and D10's pause steps it."""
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
def turns(
    process_env: None,
    queue_in_memory: MemoryStorage,
    no_rate_limit: None,
    monkeypatch: pytest.MonkeyPatch,
) -> list[float]:
    """Huey's queue in memory and empty, and the machine-wide clock's turns noted at their pace,
    waiting for nothing."""
    queue_in_memory.flush_queue()
    queue_in_memory.flush_schedule()
    taken: list[float] = []
    monkeypatch.setattr(mb_clock, "wait_turn", lambda: taken.append(mb_clock.pace()))
    return taken


@pytest.fixture
def waits(server: MbServer, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """tenacity's own waits, its policy untouched: noted, and stepping the rig's clock instead
    of sleeping. A view of the client copies the policy, its sleep included."""
    waited: list[float] = []
    retry = MusicBrainzApiClient._fetch.retry  # type: ignore[attr-defined]

    def nap(seconds: float) -> None:
        waited.append(seconds)
        server.clock += seconds

    monkeypatch.setattr(retry, "sleep", nap)
    return waited


def after(out: str, first: str, count: int) -> list[str]:
    """The *count* lines after the output's line *first*."""
    lines = out.splitlines()
    at = lines.index(first)
    return lines[at + 1 : at + 1 + count]


def caps_line(out: str) -> str:
    [found] = [text for text in out.splitlines() if text.startswith("caps: ")]
    return found


def records_of(path: Path) -> list[dict[str, Any]]:
    return [json.loads(text) for text in path.read_text(encoding="utf-8").splitlines()]


TRIES_LINES = ("answers a minute", "1 try", "3 tries", "by tries")


# --- T1, T2, T6: each batch's tries and each record's ------------------------------------------


def test_an_alternating_run_makes_the_clients_own_tries_every_other_batch(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: MbServer,
    turns: list[float],
    waits: list[float],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    seed(conn)
    server.script = [None, "503", None, None]  # the tail's first try refused, its second answered
    path = tmp_path / "outcomes.jsonl"

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--alternate-retry", "--outcomes", str(path))

    written = path.read_text(encoding="utf-8")
    no_password_in(bench, outcomes_file=written)
    assert code == 0
    assert server.requests == [PAYOFF, TAIL, TAIL, ALIASES]  # every other rule as D4 sets it
    assert waits == [2.0]  # tenacity's own wait, before the tail's second try
    assert server.pauses == []  # the call was answered: no 10 s pause
    assert turns == [1.1] * 4  # both sides at the clock's 1.1 s, each try a turn
    records = records_of(path)
    assert [r["attempts"] for r in records] == [1, 3, 3, 1]
    assert [r["pace"] for r in records] == [1.1] * 4
    assert caps_line(out).endswith(
        ", alternating 1 try / 3 tries by batch, a 10 s pause, a 1.1 s pace, 120 minutes a run"
    )
    assert cache_fill_tasks.FILL_LIMITS is FILL_LIMITS  # the app's limits put back


def test_a_run_without_the_option_makes_one_try_a_call(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: MbServer,
    turns: list[float],
    waits: list[float],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    seed(conn)
    server.script = [None, "503", None]
    path = tmp_path / "outcomes.jsonl"

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--outcomes", str(path))

    assert code == 0
    assert server.requests == [PAYOFF, TAIL, ALIASES]  # the refused tail call is not asked again
    assert waits == []
    assert server.pauses == [(2, 10.0)]  # D10's 10 s after the refused call
    assert turns == [1.1] * 3
    assert [r["attempts"] for r in records_of(path)] == [1, 1, 1]
    assert caps_line(out).endswith(", 1 attempt, a 10 s pause, a 1.1 s pace, 120 minutes a run")
    assert not any(text.startswith(TRIES_LINES) for text in out.splitlines())
    assert cache_fill_tasks.FILL_LIMITS is FILL_LIMITS


# --- S9 under 3 tries ---------------------------------------------------------------------------


def test_a_call_whose_three_tries_are_refused_fails_once_then_pauses_10_s(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: MbServer,
    turns: list[float],
    waits: list[float],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    seed(conn)
    server.script = [None, "503", "503", "503", None]
    path = tmp_path / "outcomes.jsonl"

    code, _out = drive(
        gate_fill, capsys, bench, *LIVE, "--alternate-retry", "--outcomes", str(path)
    )

    assert code == 0
    assert server.requests == [PAYOFF, TAIL, TAIL, TAIL, ALIASES]
    assert waits == [2.0, 2.0]  # tenacity's 2 s, then 2 s
    assert server.pauses == [(4, 10.0)]  # D10's 10 s, once, after the call's third refusal
    assert [r["attempts"] for r in records_of(path)] == [1, 3, 3, 3, 1]
    last = server.seen[-1].progress  # the alias batch's row, as its request went out
    assert last is not None
    assert (nonzero(last["failed"]), last["requests"]) == ({"tail": 1}, 4)  # 1 call, 4 tries


# --- T5: the tries lines ------------------------------------------------------------------------


def test_the_tries_lines_follow_the_pace_line(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: MbServer,
    turns: list[float],
    waits: list[float],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """At 30 s a request: the payoff's batch ends at 0.5 minutes, the tail's (60 s, tenacity's
    2 s, 30 s) at 92 s, 1.5 minutes, and the aliases' at 122 s, 2.0 minutes."""
    seed(conn)
    server.script = [None, "503", None, None]

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--alternate-retry")

    assert code == 0
    assert after(out, "the guard let through: 1 aliases, 3 name_title", 6) == [
        "outcomes: 200 × 3, 503 × 1",
        "Retry-After seen: none",
        "pace 1.1 s: 4 requests, 3 answered, 1 refused, 0 skipped; right after an answer: 2,"
        " of them refused 1 (50%); D14: 1.33 requests an answer (line 1.6), 25% refused"
        " (line 40%)",
        "answers a minute (4.1 D23's keep rule: more): 1 try 2.00, 3 tries 1.00",
        "1 try: 2 requests, 2 answered, 0 refused, 0 skipped; 2 calls, 0 failed (every try"
        " refused); 1.0 batch minutes, 2.00 answers a minute; right after a refusal (the next"
        " key's request, after the 10 s pause): 0, of them refused 0",
        "3 tries: 2 requests, 1 answered, 1 refused, 0 skipped; 1 call, 0 failed (every try"
        " refused); 1.0 batch minutes, 1.00 answers a minute; right after a refusal (the same"
        " key's next try, after 2 s): 1, of them refused 0 (0%)",
    ]


def refused_in(records: list[dict[str, Any]]) -> int:
    """The records the fill counts as refused: a 429 or a 5xx, or anything raised."""
    return sum(
        1
        for r in records
        if r["error"] is not None or r["status"] == 429 or (r["status"] or 0) >= 500
    )


def test_the_d14_run_line_counts_every_refused_try(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: MbServer,
    turns: list[float],
    waits: list[float],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """D14's answer is a request neither refused nor skipped. With retries a call's requests
    outnumber it, so the run line's refused is the requests less the calls, plus the failed
    calls: 7 requests (payoff 1 try refused; the tail's 3 tries, the third answered; a second
    tail answered; the alias search refused, then answered), 4 calls, 1 failed: 4 refused, as
    the outcome records count them. And the run's "from cache" can't be told: "?"."""
    seed(conn)
    line(conn, log_name(conn, "BOSTON"), "More Than a Feeling", plays=40)  # a second tail pair
    conn.commit()
    server.script = ["503", "503", "503", None, None, "503", None]
    path = tmp_path / "outcomes.jsonl"

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--alternate-retry", "--outcomes", str(path))

    assert code == 0
    records = records_of(path)
    assert [r["attempts"] for r in records] == [1, 3, 3, 3, 1, 3, 3]
    assert refused_in(records) == 4
    assert (
        "D14 run: 7 requests, 3 answered, 2.33 requests an answer (line 1.6), 57% refused"
        " (line 40%): needs a look"
    ) in out.splitlines()
    assert "run: 7 requests, ? from cache" in out.splitlines()


def test_the_tails_ledger_counts_a_call_of_3_tries_as_3(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: MbServer,
    turns: list[float],
    waits: list[float],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The tail's call refused twice, then answered on its third try: it counts 3 of the tail's
    4,100, its 3 requests beside them, and a later run's ``--tail`` is held to what is left."""
    seed(conn)
    server.script = [None, "503", "503", None, None]

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--alternate-retry")

    assert code == 0
    assert server.requests == [PAYOFF, TAIL, TAIL, TAIL, ALIASES]
    last = server.seen[-1].progress  # the alias batch's row, as its request went out
    assert last is not None
    assert (nonzero(last["calls"]), nonzero(last["counted"]), nonzero(last["requested"])) == (
        {"payoff": 1, "tail": 1},
        {"payoff": 1, "tail": 3},
        {"payoff": 1, "tail": 3},
    )
    assert (
        "the tail (D23): 3 of 4,100 used on this copy, 4,097 left (3 requests; a call counts 1,"
        " or 3 if it took 3 tries)"
    ) in out.splitlines()
    with pytest.raises(SystemExit) as refused:
        drive(gate_fill, capsys, bench, "--live", "--payoff", "0", "--tail", "4098")
    message = str(refused.value)
    no_password_in(bench, message=message)
    assert message == (
        "--tail 4,098 is over what is left of the tail (D23): 3 of 4,100 used on this copy, 4,097"
        " left"
    )


def test_the_tails_ledger_counts_a_call_of_2_tries_as_1(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: MbServer,
    turns: list[float],
    waits: list[float],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The tail's call refused once, then answered on its second try: 1 of the tail's 4,100,
    its 2 requests beside it."""
    seed(conn)
    server.script = [None, "503", None, None]

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--alternate-retry")

    assert code == 0
    assert server.requests == [PAYOFF, TAIL, TAIL, ALIASES]
    assert (
        "the tail (D23): 1 of 4,100 used on this copy, 4,099 left (2 requests; a call counts 1,"
        " or 3 if it took 3 tries)"
    ) in out.splitlines()


def test_the_smoke_prints_no_tries_lines(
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
    assert not any(text.startswith(TRIES_LINES) for text in out.splitlines())
