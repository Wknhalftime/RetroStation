"""The fill's pace (phase 4.1, D21, D23; AUD-R093, AUD-R102, AUD-R104), on PostgreSQL through
``cache_fill_rig``.

D21, "Try 1.5 s": the fill made at most one request every 1.5 s, on the machine-wide clock,
while the clock stayed at 1.1 s for everyone else. Run 5's read failed it, so D23 puts the fill
back at 1.1 s; the pace stays in the run's limits (4.2 D27, D28). The 10 s wait, the 5-in-a-row
cut-off and the 2 hours stay, and the time the pace adds counts in a batch's 110 s and the run's
120 minutes.

- Each fill request takes its turn on the machine-wide clock at the run's
  ``FillLimits.pace_seconds``: 1.1 s by default (D23), or what the run's limits say, read when its
  batch starts (the driver's alternation, 4.2 D27, relies on it).
- The 10 s wait after a refusal stays on the batch's clock, and the pace adds no wait of its own
  there; the cut-off still ends the run at the fifth refusal in a row.
- The pace's time counts in the batch's 110 s: a turn's wait passes on the batch's clock, so a
  batch at 1.5 s starts fewer calls in its time than one at 1.1 s.

Here the client's turn is a stand-in for the clock: it notes the pace the turn was taken at
(``mb_clock.pace()``) and steps the rig's clock by it, as the real wait passes on the batch's
monotonic clock. The rig's own time per request is 0.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from backend.services import mb_clock
from backend.services.mb_client import MusicBrainzApiClient
from backend.tasks import cache_fill_tasks
from tests.integration.cache_fill_rig import (
    Conn,
    Fill,
    Name,
    catalog_artist,
    library_file,
    limits,
    line,
    log_name,
)

pytestmark = pytest.mark.integration

NATO = ("ALPHA", "BRAVO", "CHARLIE", "DELTA", "ECHO", "FOXTROT", "GOLF", "HOTEL", "INDIA", "JULIET")
PAUSE = 10.0


class PacedFill:
    """The rig, its client's turns noted at their pace and stepping the rig's clock by it."""

    def __init__(self, fill: Fill, monkeypatch: pytest.MonkeyPatch) -> None:
        self.fill = fill
        self.server = fill.server
        self.server.seconds_per_call = 0.0
        self.turns: list[float] = []
        monkeypatch.setattr(cache_fill_tasks, "MusicBrainzApiClient", self._client)

    def _turn(self) -> None:
        pace = mb_clock.pace()
        self.turns.append(pace)
        self.server.clock += pace

    def _client(self, cache_repo: Any, *args: Any, **kwargs: Any) -> MusicBrainzApiClient:
        ttl_days = kwargs.get("ttl_days", args[0] if args else 30)
        return MusicBrainzApiClient(
            cache_repo,
            ttl_days=ttl_days,
            transport=httpx.MockTransport(self.server),
            wait_turn=self._turn,
        )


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
def paced(fill: Fill, monkeypatch: pytest.MonkeyPatch) -> PacedFill:
    return PacedFill(fill, monkeypatch)


def payoff(conn: Conn, original: str, title: str, plays: int) -> Name:
    """A payoff pair: *original* played *title* *plays* times, and one act's file holds it."""
    name = log_name(conn, original)
    line(conn, name, title, plays=plays)
    library_file(conn, title, mbids=[str(uuid4())])
    return name


def payoffs(conn: Conn, count: int) -> None:
    """*count* payoff pairs, the first the most played."""
    for n in range(count):
        payoff(conn, f"{NATO[n % 10]} {n}", f"Song {n + 1}", 1_000 - n)
    conn.commit()


def test_each_fill_request_takes_its_turn_at_the_fills_pace(
    conn: Conn, fill: Fill, paced: PacedFill
) -> None:
    payoffs(conn, 3)
    catalog_artist(conn, "Boston", "a3b2c1d0-0000-4000-8000-000000000040")
    conn.commit()

    fill.run()

    assert len(fill.server.requests) == 4  # three searches and the alias step's
    assert paced.turns == [1.1] * 4


def test_the_pace_is_the_runs_limits(conn: Conn, fill: Fill, paced: PacedFill) -> None:
    """What the run's limits say, read as each batch starts: one run at 1.1 s, the next at 1.5 s
    (4.2 D27's alternation changes the limits between batches)."""
    payoffs(conn, 2)
    fill.use(limits(pace_seconds=1.1, batch_calls=1))

    fill.start()
    fill.batch()
    fill.use(limits(pace_seconds=1.5, batch_calls=1))
    fill.batch()

    assert paced.turns == [1.1, 1.5]


def test_a_refusal_still_waits_10_s_and_the_pace_adds_no_wait_of_its_own(
    conn: Conn, fill: Fill, paced: PacedFill
) -> None:
    payoffs(conn, 3)
    fill.server.script = [None, "503", None]

    fill.run()

    assert fill.server.pauses == [(2, PAUSE)]
    assert paced.turns == [1.1] * 3


def test_the_cut_off_still_ends_the_run_at_the_fifth_refusal_in_a_row(
    conn: Conn, fill: Fill, paced: PacedFill
) -> None:
    payoffs(conn, 7)
    fill.server.down = "503"

    fill.run()

    assert len(fill.server.requests) == 5
    assert fill.server.pauses == [(n, PAUSE) for n in (1, 2, 3, 4)]
    assert paced.turns == [1.1] * 5
    assert fill.last()["ended"] == "cut_off"


@pytest.mark.parametrize(("pace", "calls"), [(1.5, 10), (1.1, 14)])
def test_the_paces_time_counts_in_the_batchs_seconds(
    conn: Conn, fill: Fill, paced: PacedFill, pace: float, calls: int
) -> None:
    """A batch of 15 s here (110 s in the app): at 1.5 s its 11th call would start at 15 s, so it
    makes 10; at 1.1 s its 15th would start at 15.4 s, so it makes 14."""
    payoffs(conn, 20)
    fill.use(limits(pace_seconds=pace, batch_seconds=15.0))

    fill.start()
    fill.batch()

    assert len(fill.server.requests) == calls
    assert len(fill.batches_waiting()) == 1
