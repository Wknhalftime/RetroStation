"""The fill under the client's own retry (phase 4.1 D23; 4.2 D28; AUD-R093), on PostgreSQL
through ``cache_fill_rig``.

D23 tests ``with_attempts(3)``, ``_fetch``'s own policy (3 tries; tenacity waits 2 s, then 2 s,
and retries a 429 or a 5xx only), against D10's one try. The driver alternates them by batch
through the run's ``FillLimits.attempts``; every other rule stands as D10 sets it:

- **S8:** a call makes up to its batch's tries, every one a request the run counts (D9); a call
  answered on a later try is one answered call, with no pause after it.
- **S9:** D10's 10 s pause follows only a call whose tries all failed. A timeout or a network
  error is not retried, so that call fails on its one request and takes the pause.
- **The cut-off** counts failed calls, not refused tries: five failed calls in a row end the run.
- **The 110 s:** tenacity's waits pass on the batch's clock, so they count in the batch's seconds
  as the pace and D10's pause do.

The rig steps its clock 1 s a request; it zeroes tenacity's waits unless a test puts the policy's
own back (stepping the rig's clock instead of sleeping).
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from tenacity import wait_exponential

from backend.services.mb_client import MusicBrainzApiClient
from tests.integration.cache_fill_rig import (
    Conn,
    Fill,
    library_file,
    limits,
    line,
    log_name,
    nonzero,
)

pytestmark = pytest.mark.integration

NATO = ("ALPHA", "BRAVO", "CHARLIE", "DELTA", "ECHO", "FOXTROT", "GOLF", "HOTEL", "INDIA", "JULIET")
PAUSE = 10.0
THREE_TRIES = limits(attempts=3)


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row) as connection:
        yield connection


@pytest.fixture
def fill(conn: Conn, migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Fill]:
    rig = Fill(conn, migrated_db, monkeypatch)
    yield rig
    rig.close()


def payoffs(conn: Conn, count: int) -> None:
    """*count* payoff pairs, the first the most played."""
    for n in range(count):
        name = log_name(conn, f"{NATO[n % 10]} {n}")
        line(conn, name, f"Song {n + 1}", plays=1_000 - n)
        library_file(conn, f"Song {n + 1}", mbids=[str(uuid4())])
    conn.commit()


# --- S8: a call's tries -------------------------------------------------------------------------


def test_a_call_answered_on_a_later_try_is_one_answered_call(conn: Conn, fill: Fill) -> None:
    payoffs(conn, 2)
    fill.use(THREE_TRIES)
    fill.server.script = ["503", "503", None, None]

    fill.run()

    last = fill.last()
    assert len(fill.server.requests) == 4  # the first call's 3 tries, the second's 1
    assert fill.server.pauses == []
    assert (nonzero(last["calls"]), nonzero(last["failed"]), last["requests"]) == (
        {"payoff": 2},
        {},
        4,
    )
    assert last["ended"] == "done"


def test_one_try_is_still_d10s(conn: Conn, fill: Fill) -> None:
    """The run's limits as they stand: one try, and the refused call waits for a later run."""
    payoffs(conn, 2)
    fill.server.script = ["503", None]

    fill.run()

    last = fill.last()
    assert len(fill.server.requests) == 2
    assert fill.server.pauses == [(1, PAUSE)]
    assert (nonzero(last["calls"]), nonzero(last["failed"]), last["requests"]) == (
        {"payoff": 2},
        {"payoff": 1},
        2,
    )


# --- S9: the 10 s pause -------------------------------------------------------------------------


def test_a_call_whose_three_tries_all_fail_is_one_failed_call_then_the_pause(
    conn: Conn, fill: Fill
) -> None:
    payoffs(conn, 2)
    fill.use(THREE_TRIES)
    fill.server.script = ["503", "503", "503", None]

    fill.run()

    last = fill.last()
    assert len(fill.server.requests) == 4
    assert fill.server.pauses == [(3, PAUSE)]  # once, after the third refused try
    assert (nonzero(last["failed"]), last["requests"]) == ({"payoff": 1}, 4)
    assert last["warning"] == "mb_fill_calls_failed"
    assert last["failed_calls"] == 1


@pytest.mark.parametrize("failure", ["timeout", "connect"])
def test_a_failure_tenacity_does_not_retry_fails_on_one_request(
    conn: Conn, fill: Fill, failure: str
) -> None:
    payoffs(conn, 2)
    fill.use(THREE_TRIES)
    fill.server.script = [failure, None]

    fill.run()

    last = fill.last()
    assert len(fill.server.requests) == 2
    assert fill.server.pauses == [(1, PAUSE)]
    assert (nonzero(last["failed"]), last["requests"]) == ({"payoff": 1}, 2)


# --- the cut-off --------------------------------------------------------------------------------


def test_the_cut_off_counts_failed_calls_not_refused_tries(conn: Conn, fill: Fill) -> None:
    payoffs(conn, 7)
    fill.use(THREE_TRIES)
    fill.server.down = "503"

    fill.run()

    last = fill.last()
    assert len(fill.server.requests) == 15  # five failed calls, 3 tries each
    assert fill.server.pauses == [(n, PAUSE) for n in (3, 6, 9, 12)]
    assert (last["ended"], nonzero(last["failed"]), last["requests"]) == (
        "cut_off",
        {"payoff": 5},
        15,
    )


# --- the 110 s ----------------------------------------------------------------------------------


def test_tenacitys_waits_count_in_the_batchs_seconds(
    conn: Conn, fill: Fill, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A batch of 10 s here (110 s in the app), 1 s a request, each call refused once then
    answered after tenacity's own 2 s: calls start at 0, 4 and 8 s, and a fourth would start at
    12 s, so the batch makes 3 (without the waits, 5: at 0, 2, 4, 6 and 8 s)."""
    payoffs(conn, 6)
    fill.use(limits(attempts=3, batch_seconds=10.0))
    fill.server.script = ["503", None] * 6
    retry = MusicBrainzApiClient._fetch.retry  # type: ignore[attr-defined]
    waited: list[float] = []

    def nap(seconds: float) -> None:
        waited.append(seconds)
        fill.server.clock += seconds

    monkeypatch.setattr(retry, "wait", wait_exponential(multiplier=1, min=2, max=30))
    monkeypatch.setattr(retry, "sleep", nap)

    fill.start()
    fill.batch()

    assert waited == [2.0, 2.0, 2.0]
    assert len(fill.server.requests) == 6
    assert nonzero(fill.last()["calls"]) == {"payoff": 3}
    assert len(fill.batches_waiting()) == 1


def test_the_policys_waits_are_2_s_then_2_s() -> None:
    """``_fetch``'s own policy, which ``with_attempts(3)`` copies: 3 tries, 2 s before the
    second and 2 s before the third."""
    retry = MusicBrainzApiClient._fetch.retry  # type: ignore[attr-defined]
    policy = retry.wait

    class _Attempt:
        def __init__(self, number: int) -> None:
            self.attempt_number = number

    assert [policy(_Attempt(n)) for n in (1, 2)] == [2.0, 2.0]
    assert retry.stop.max_attempt_number == 3
