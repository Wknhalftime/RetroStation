"""The fill's tasks under adaptive waits (phase 4.1 D26; AUD-R106), on PostgreSQL through
``cache_fill_rig``.

A grown wait that doesn't fit what is left of a batch's 110 s ends the batch at the refusal, and
the run is handed on with the wait's end (``not_before``). The worker doesn't sleep it out:

- **The hand-on** queues the next batch with Huey's ``eta`` at the wait's end (naive UTC, as
  Huey keeps it), at the batch's own priority (-10), so the worker is free in between and the
  consumer holds the batch back. A run handed on with no wait queues its batch as today, no eta.
- **The next batch** waits out whatever is left of the wait before its first request (it may run
  early: the eta is Huey's, the wait the fill's), on the batch's clock.
- **The start's guard** counts a batch in Huey's schedule as it counts one in the queue: the
  consumer moves a batch with an eta from the queue to the schedule, where ``pending()`` no
  longer shows it, and a run waiting there is in progress.

The rig steps its clock for a wait instead of sleeping (``MbServer.pauses``); the wall clock is
the task module's ``utc_now``, set here to follow the rig's clock from T0.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from structlog.testing import capture_logs

from backend.services.cache_fill_constants import FILL_BATCH_PRIORITY, FillLimits
from backend.tasks import cache_fill_tasks, huey_app
from tests.integration.cache_fill_rig import Conn, Fill, library_file, limits, line, log_name

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 13, 20, tzinfo=UTC)
NATO = ("ALPHA", "BRAVO", "CHARLIE", "DELTA", "ECHO", "FOXTROT", "GOLF", "HOTEL", "INDIA", "JULIET")


def growing() -> FillLimits:
    """Two calls a batch, the wait growing: built in each test, so the module collects before
    ``pause_grows`` exists."""
    return limits(pause_grows=True, batch_calls=2)


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row) as connection:
        yield connection


@pytest.fixture
def fill(conn: Conn, migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Fill]:
    rig = Fill(conn, migrated_db, monkeypatch)
    monkeypatch.setattr(
        cache_fill_tasks, "utc_now", lambda: T0 + timedelta(seconds=rig.server.clock)
    )
    yield rig
    rig.close()


def payoffs(conn: Conn, count: int) -> None:
    """*count* payoff pairs, "Song 1" the most played."""
    for n in range(count):
        name = log_name(conn, f"{NATO[n % 10]} {n}")
        line(conn, name, f"Song {n + 1}", plays=1_000 - n)
        library_file(conn, f"Song {n + 1}", mbids=[str(uuid4())])
    conn.commit()


def naive_utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None)


def test_a_grown_wait_queues_the_next_batch_for_the_waits_end(conn: Conn, fill: Fill) -> None:
    """Two calls a batch, growing: the first refusal's 10 s is slept (1 s a request: 0 to 11 s);
    the second, the batch's last call, refused at 12 s, picks 20 s, so the batch hands the run on
    with ``not_before`` at 32 s and queues the next batch for then."""
    payoffs(conn, 4)
    fill.use(growing())
    fill.server.script = ["503", "503"]

    fill.start()
    assert fill.batch()

    [waiting] = fill.batches_waiting()
    assert waiting.eta == naive_utc(T0 + timedelta(seconds=32))
    assert waiting.priority == FILL_BATCH_PRIORITY
    run = json.loads(waiting.args[0])
    assert run["not_before"] == (T0 + timedelta(seconds=32)).isoformat()
    assert run["in_a_row"] == 2
    assert fill.server.pauses == [(1, 10.0)]


def test_the_next_batch_waits_out_the_rest_before_its_first_request(conn: Conn, fill: Fill) -> None:
    """The rig runs the queued batch at once, as a consumer might early: it waits the 20 s first
    (12 s to 32 s), then asks; the run's answers end it."""
    payoffs(conn, 4)
    fill.use(growing())
    fill.server.script = ["503", "503"]

    fill.run()

    assert fill.server.pauses == [(1, 10.0), (2, 20.0)]
    assert fill.server.titles() == ["Song 1", "Song 2", "Song 3", "Song 4"]
    assert [task.eta for task in fill.batches_queued()] == [
        None,
        naive_utc(T0 + timedelta(seconds=32)),
    ]
    assert fill.last()["ended"] == "done"


def test_d10s_wait_queues_the_next_batch_at_once(conn: Conn, fill: Fill) -> None:
    """Fixed, the second refusal's 10 s spans the batch's end in the worker (AUD-R094 (3)), and
    the next batch is queued as today: no eta, no ``not_before``."""
    payoffs(conn, 4)
    fill.use(limits(batch_calls=2))
    fill.server.script = ["503", "503"]

    fill.start()
    assert fill.batch()

    [waiting] = fill.batches_waiting()
    assert waiting.eta is None
    assert json.loads(waiting.args[0])["not_before"] is None
    assert fill.server.pauses == [(1, 10.0), (2, 10.0)]


def test_the_start_refuses_while_a_batch_waits_in_hueys_schedule(
    conn: Conn, fill: Fill, monkeypatch: pytest.MonkeyPatch
) -> None:
    payoffs(conn, 1)
    waiting: list[Any] = [cache_fill_tasks.mb_cache_fill_batch_task.s("{}")]
    monkeypatch.setattr(huey_app.huey, "scheduled", lambda *_a, **_k: list(waiting))

    with capture_logs() as logs:
        fill.start()

    assert fill.batches_queued() == []
    refused = [log for log in logs if log["event"] == "mb_cache_fill_refused"]
    assert len(refused) == 1
    assert refused[0]["queued"] == 1


def test_the_start_still_starts_with_nothing_queued_or_scheduled(
    conn: Conn, fill: Fill, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another task in the schedule is no run in progress."""
    payoffs(conn, 1)
    other: list[Any] = [cache_fill_tasks.mb_cache_fill_task.s()]
    monkeypatch.setattr(huey_app.huey, "scheduled", lambda *_a, **_k: list(other))

    fill.start()

    assert len(fill.batches_queued()) == 1
