"""The cache fill under MusicBrainz's Retry-After (AUD-R105; phase 4.1 D10, D11; AUD-R093), on
PostgreSQL through ``cache_fill_rig``.

Lance, 2026-12-07: "if it says wait a day or 30 seconds or whatever, I want to obey that ...
I don't really care about timeliness at this point."

- **A long hold ends the run.** A refusal asking for more than ``mb_clock.HOLD_LIMIT_S`` (110 s)
  ends the batch and the run there, cleanly: the call is one failed call (its request made and
  counted), no pause follows, no batch is queued, and the run's last row is COMPLETED with
  ``ended`` "held", ``held_until`` the time (ISO, UTC) and the detail "payoff, stopped
  (MusicBrainz asked us to wait until 2026-12-09 14:00:01 UTC)". A hold ends a run before a
  cut-off does: the time is what the next run needs.
- **A hold met at the turn** (another caller heard it) ends the run the same way, the call not
  made: no request, nothing counted.
- **No run starts before the time.** While a hold longer than the limit is in force, the start
  task refuses and logs ``mb_cache_fill_refused`` with ``held_until``, queuing nothing. A shorter
  hold, or none, starts as before.
- **A shorter hold is waited out** by the next call's turn, and the run goes on. D10's 10 s pause
  stands whatever the header says, and so does the pace.
- **Run 6's guard:** Retry-After 1, the only value 4.2's runs 3-5 saw (725 refusals), changes no
  wait on either side of run 6's retry trial: the fill's 1.1 s, tenacity's 2 s then 2 s on the
  three-try side, and D10's 10 s all stand.

The rig's client is built here as production builds it, on the machine-wide clock's own code
(a clock file of the test's own, ``tests/conftest.py``), so the hold is the real one. The clock
module's time is the rig's clock from 2026-12-08 14:00 UTC, and its sleeps step that clock.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row
from structlog.testing import capture_logs
from tenacity import wait_exponential

from backend.services import mb_clock
from backend.services.mb_client import MusicBrainzApiClient
from backend.tasks import cache_fill_tasks
from tests.integration import cache_fill_rig
from tests.integration.cache_fill_rig import (
    Conn,
    Fill,
    MbServer,
    library_file,
    limits,
    line,
    log_name,
    nonzero,
)

pytestmark = pytest.mark.integration

EPOCH = datetime(2026, 12, 8, 14, 0, tzinfo=UTC)
NATO = ("ALPHA", "BRAVO", "CHARLIE", "DELTA", "ECHO", "FOXTROT", "GOLF", "HOTEL", "INDIA", "JULIET")
PAUSE = 10.0


def _refused_for(seconds: str) -> Any:
    return lambda r: httpx.Response(503, headers={"Retry-After": seconds}, request=r)


@dataclass
class RigTime:
    """The clock module's ``time``: the rig's clock, from EPOCH; a sleep steps it."""

    server: MbServer
    slept: list[float] = field(default_factory=list)

    def time(self) -> float:
        return EPOCH.timestamp() + self.server.clock

    def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 6))
        self.server.clock += seconds


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row) as connection:
        yield connection


@pytest.fixture
def fill(conn: Conn, migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Fill]:
    rig = Fill(conn, migrated_db, monkeypatch)
    yield rig
    rig.close()


@pytest.fixture
def sent(fill: Fill, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Each request's time, seconds from EPOCH, with the client on the machine-wide clock."""
    times: list[float] = []
    monkeypatch.setattr(mb_clock, "time", RigTime(fill.server))
    for name, seconds in (("for a day", "86400"), ("for 30 s", "30"), ("for 1 s", "1")):
        monkeypatch.setitem(cache_fill_rig.OUTCOMES, name, _refused_for(seconds))

    def timed(request: httpx.Request) -> httpx.Response:
        times.append(round(fill.server.clock, 6))
        return fill.server(request)

    def client(cache_repo: Any, *args: Any, **kwargs: Any) -> MusicBrainzApiClient:
        ttl_days = kwargs.get("ttl_days", args[0] if args else 30)
        return MusicBrainzApiClient(
            cache_repo, ttl_days=ttl_days, transport=httpx.MockTransport(timed)
        )

    monkeypatch.setattr(cache_fill_tasks, "MusicBrainzApiClient", client)
    return times


def payoffs(conn: Conn, count: int) -> None:
    """*count* payoff pairs, the first the most played."""
    for n in range(count):
        name = log_name(conn, f"{NATO[n % 10]} {n}")
        line(conn, name, f"Song {n + 1}", plays=1_000 - n)
        library_file(conn, f"Song {n + 1}", mbids=[str(uuid4())])
    conn.commit()


def at(seconds: float) -> datetime:
    return EPOCH + timedelta(seconds=seconds)


# --- a long hold ends the run -------------------------------------------------------------------


def test_a_long_hold_on_receipt_ends_the_run_held(
    conn: Conn, fill: Fill, sent: list[float]
) -> None:
    payoffs(conn, 3)
    fill.server.script = ["for a day"]

    batches = fill.run()

    last = fill.last()
    assert batches == 1
    assert sent == [0.0]  # the one refused request; the rig's clock steps 1 s a request
    assert fill.server.pauses == []
    assert fill.batches_waiting() == []
    assert (last["status"], last["ended"], last["next_batch"]) == ("completed", "held", False)
    assert last["held_until"] == "2026-12-09T14:00:01+00:00"
    assert last["detail"] == (
        "payoff, stopped (MusicBrainz asked us to wait until 2026-12-09 14:00:01 UTC)"
    )
    assert (nonzero(last["calls"]), nonzero(last["failed"]), last["requests"]) == (
        {"payoff": 1},
        {"payoff": 1},
        1,
    )


def test_a_hold_met_at_the_turn_ends_the_run_with_no_request(
    conn: Conn, fill: Fill, sent: list[float]
) -> None:
    """Another caller hears the hold after this run has started (the start would refuse it)."""
    payoffs(conn, 2)
    fill.start()
    mb_clock.hold(at(3_600))

    while fill.batch():
        pass

    last = fill.last()
    assert sent == []
    assert fill.batches_waiting() == []
    assert (last["status"], last["ended"], last["next_batch"]) == ("completed", "held", False)
    assert last["held_until"] == "2026-12-08T15:00:00+00:00"
    assert last["detail"] == (
        "payoff, stopped (MusicBrainz asked us to wait until 2026-12-08 15:00:00 UTC)"
    )
    assert (nonzero(last["calls"]), last["requests"]) == ({}, 0)


def test_a_hold_ends_the_run_before_a_cut_off_does(
    conn: Conn, fill: Fill, sent: list[float]
) -> None:
    """The fifth failed call in a row is the one held: the run ends held, the time named."""
    payoffs(conn, 6)
    fill.server.script = ["503", "503", "503", "503", "for a day"]

    fill.run()

    last = fill.last()
    assert len(sent) == 5
    assert (last["ended"], last["cut_off"], last["next_batch"]) == ("held", True, False)
    assert last["held_until"] is not None
    assert "MusicBrainz asked us to wait until" in last["detail"]


def test_a_run_that_was_not_held_names_no_time(conn: Conn, fill: Fill, sent: list[float]) -> None:
    payoffs(conn, 2)

    fill.run()

    last = fill.last()
    assert last["ended"] == "done"
    assert last.get("held_until") is None


# --- no run starts before the time --------------------------------------------------------------


def test_the_start_is_refused_while_a_long_hold_is_in_force(
    conn: Conn, fill: Fill, sent: list[float]
) -> None:
    payoffs(conn, 2)
    mb_clock.hold(at(3_600))

    with capture_logs() as logs:
        fill.start()

    assert fill.batches_queued() == []
    refused = [e for e in logs if e["event"] == "mb_cache_fill_refused"]
    assert [e["held_until"] for e in refused] == ["2026-12-08T15:00:00+00:00"]


def test_the_start_goes_ahead_once_the_time_has_passed(
    conn: Conn, fill: Fill, sent: list[float]
) -> None:
    payoffs(conn, 2)
    mb_clock.hold(at(3_600))
    fill.start()
    fill.server.clock = 3_600.0

    fill.start()

    assert len(fill.batches_queued()) == 1


def test_a_hold_within_the_limit_does_not_stop_the_start(
    conn: Conn, fill: Fill, sent: list[float]
) -> None:
    payoffs(conn, 2)
    mb_clock.hold(at(60))

    fill.start()

    assert len(fill.batches_queued()) == 1


def test_a_run_held_on_receipt_refuses_the_next_start(
    conn: Conn, fill: Fill, sent: list[float]
) -> None:
    payoffs(conn, 2)
    fill.server.script = ["for a day"]
    fill.run()

    fill.start()

    assert len(fill.batches_queued()) == 1  # the held run's own, and no other


# --- a shorter hold is waited out ---------------------------------------------------------------


def test_a_hold_within_the_limit_is_waited_out_and_the_run_goes_on(
    conn: Conn, fill: Fill, sent: list[float]
) -> None:
    """Refused at 0, back at 1 s asking 30 s: D10's pause to 11 s, then the turn waits to 31 s."""
    payoffs(conn, 2)
    fill.server.script = ["for 30 s", None]

    fill.run()

    last = fill.last()
    assert sent == [0.0, 31.0]
    assert fill.server.pauses == [(1, PAUSE)]
    assert (last["ended"], nonzero(last["failed"])) == ("done", {"payoff": 1})


# Run 6's two sides, alternated by batch (4.1 D23; 4.2 D28's --alternate-retry): the tries a
# call makes, the payoff pairs, what each request gets, when each request went (seconds from
# EPOCH), tenacity's waits, and D10's pauses (requests before, seconds).
RUN_6_SIDES = [
    pytest.param(
        1,
        3,
        ["for 1 s", None, None],
        [0.0, 11.0, 12.1],
        [],
        [(1, PAUSE)],
        id="d10-one-try",
    ),
    pytest.param(
        3,
        2,
        ["for 1 s", None, None],
        [0.0, 3.0, 4.1],
        [2.0],
        [],
        id="three-tries-answered-on-the-second",
    ),
    pytest.param(
        3,
        3,
        ["for 1 s", "for 1 s", "for 1 s", None, None],
        [0.0, 3.0, 6.0, 17.0, 18.1],
        [2.0, 2.0],
        [(3, PAUSE)],
        id="three-tries-all-refused",
    ),
]


@pytest.mark.parametrize(("attempts", "pairs", "script", "at", "backoffs", "pauses"), RUN_6_SIDES)
def test_retry_after_1_changes_no_wait_on_either_side_of_run_6(
    conn: Conn,
    fill: Fill,
    sent: list[float],
    monkeypatch: pytest.MonkeyPatch,
    attempts: int,
    pairs: int,
    script: list[str | None],
    at: list[float],
    backoffs: list[float],
    pauses: list[tuple[int, float]],
) -> None:
    """The regression guard for run 6. Staging measured 4.2's runs 3-5: all 725 refusals carried
    Retry-After 1, and no other value. With the header obeyed, every wait is as it was:

    - the fill's 1.1 s from one request's turn to the next after an answer (the rig steps 1 s a
      request, so that turn waits 0.1 s more);
    - on the three-try side, tenacity's own 2 s, then 2 s, from each refusal;
    - D10's 10 s after a call whose tries all failed.

    The hold each refusal records, 1 s from its answer, has passed before any of those waits
    ends. Tenacity's policy is put back here, its waits stepping the rig's clock."""
    payoffs(conn, pairs)
    fill.use(limits(attempts=attempts))
    fill.server.script = script
    waited: list[float] = []

    def nap(seconds: float) -> None:
        waited.append(round(seconds, 6))
        fill.server.clock += seconds

    retry = MusicBrainzApiClient._fetch.retry  # type: ignore[attr-defined]
    monkeypatch.setattr(retry, "wait", wait_exponential(multiplier=1, min=2, max=30))
    monkeypatch.setattr(retry, "sleep", nap)

    fill.run()

    assert sent == [pytest.approx(t) for t in at]
    assert waited == backoffs
    assert fill.server.pauses == pauses
    assert fill.last()["ended"] == "done"
