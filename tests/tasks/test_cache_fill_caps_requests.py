"""What the fill's caps count (phase 4.1 D23, Lance: "Retries don't count", then "Count 3-try
songs"; AUD-R098 (3)), on PostgreSQL through ``cache_fill_rig``.
``tests/domain/test_cache_fill_run_requests.py`` is its half with no database.

Against a tier's cap a call of 1 or 2 requests counts 1, and a call of 3 (answered on its third
try, or refused all three times) counts 3.

- **Q1:** a call answered on its third try counts 3 against its tier's cap; one answered on its
  second counts 1; one refused all three times counts 3.
- **Q4:** each batch plans a tier's room left in that count, so a later batch of the run plans
  fewer calls after a call that took 3 tries.
- **Q5:** a batch stops a tier at its cap mid-batch: once the tier's count reaches its cap, none
  of its planned calls is made, and the batch goes on to the next tier's. The call that reaches
  the cap is made whole, so a capped tier can pass its cap by 2 at most.
- **Q6:** under D10's one try the caps count as they did: a call is one request and counts 1.
- **Q2:** each progress row holds each tier's count (``counted``) and requests (``requested``),
  zeros included.

The rig steps its clock 1 s a request and zeroes tenacity's waits.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.domain.enums import FillTier
from backend.services.cache_fill_constants import FillLimits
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
    """*count* payoff pairs, the first the most played: "Song 1", "Song 2", ..."""
    for n in range(count):
        name = log_name(conn, f"{NATO[n % 10]} {n}")
        line(conn, name, f"Song {n + 1}", plays=1_000 - n)
        library_file(conn, f"Song {n + 1}", mbids=[str(uuid4())])
    conn.commit()


def three_tries(payoff_cap: int, **changes: Any) -> FillLimits:
    return limits(attempts=3, caps={FillTier.PAYOFF: payoff_cap}, **changes)


def counts(last: dict[str, Any]) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    """A row's calls, count against the caps and requests, by tier, zeros left out."""
    return nonzero(last["calls"]), nonzero(last["counted"]), nonzero(last["requested"])


# --- Q1: what a call counts ---------------------------------------------------------------------


def test_a_call_answered_on_its_third_try_counts_3(conn: Conn, fill: Fill) -> None:
    """Cap 4: the first call's 3 tries count 3 and the second's 1, so the third and fourth pairs
    wait for a later run."""
    payoffs(conn, 4)
    fill.use(three_tries(4))
    fill.server.script = ["503", "503", None, None]

    fill.run()

    last = fill.last()
    assert fill.server.titles() == ["Song 1", "Song 1", "Song 1", "Song 2"]
    assert counts(last) == ({"payoff": 2}, {"payoff": 4}, {"payoff": 4})
    assert last["ended"] == "done"


def test_a_call_answered_on_its_second_try_counts_1(conn: Conn, fill: Fill) -> None:
    """Cap 2: the first call's 2 tries count 1, so a second call fits, and the third pair waits."""
    payoffs(conn, 3)
    fill.use(three_tries(2))
    fill.server.script = ["503", None, None]

    fill.run()

    last = fill.last()
    assert fill.server.titles() == ["Song 1", "Song 1", "Song 2"]
    assert counts(last) == ({"payoff": 2}, {"payoff": 2}, {"payoff": 3})
    assert last["ended"] == "done"


def test_a_call_refused_all_three_times_counts_3(conn: Conn, fill: Fill) -> None:
    """Cap 4: the first call fails on its third refused try (3, then D10's 10 s), the second is
    answered (1), and the third pair waits."""
    payoffs(conn, 3)
    fill.use(three_tries(4))
    fill.server.script = ["503", "503", "503", None]

    fill.run()

    last = fill.last()
    assert fill.server.titles() == ["Song 1", "Song 1", "Song 1", "Song 2"]
    assert fill.server.pauses == [(3, PAUSE)]
    assert nonzero(last["failed"]) == {"payoff": 1}
    assert counts(last) == ({"payoff": 2}, {"payoff": 4}, {"payoff": 4})


# --- Q4: each batch plans the room left in that count -------------------------------------------


def test_each_batch_plans_the_tiers_room_in_its_count(conn: Conn, fill: Fill) -> None:
    """One call a batch, cap 4: the first batch's call takes 3 tries, so the second batch plans
    1 call (4 - 3), not 3 (4 - 1 call), and the run ends with the third pair unasked."""
    payoffs(conn, 3)
    fill.use(three_tries(4, batch_calls=1))
    fill.server.script = ["503", "503", None, None]

    batches = fill.run()

    last = fill.last()
    assert batches == 2
    assert fill.server.titles() == ["Song 1", "Song 1", "Song 1", "Song 2"]
    assert counts(last) == ({"payoff": 2}, {"payoff": 4}, {"payoff": 4})
    assert last["ended"] == "done"


# --- Q5: a batch stops a tier at its cap ---------------------------------------------------------


def test_a_batch_stops_a_tier_at_its_cap_and_goes_on_to_the_next_tiers_calls(
    conn: Conn, fill: Fill
) -> None:
    """Cap 2, two payoff calls planned: the first call takes 3 tries and counts 3, so the batch
    makes no second payoff call and goes on to the tail's."""
    payoffs(conn, 2)
    line(conn, log_name(conn, "ZULU"), "Tail Song", plays=5)  # the tail: no file holds it
    conn.commit()
    fill.use(three_tries(2))
    fill.server.script = ["503", "503", None, None]

    batches = fill.run()

    last = fill.last()
    assert batches == 1
    assert fill.server.titles() == ["Song 1", "Song 1", "Song 1", "Tail Song"]
    assert counts(last) == (
        {"payoff": 1, "tail": 1},
        {"payoff": 3, "tail": 1},
        {"payoff": 3, "tail": 1},
    )
    assert last["ended"] == "done"


def test_the_call_that_reaches_the_cap_is_made_whole(conn: Conn, fill: Fill) -> None:
    """Cap 2: the first call counts 1, so the second starts with 1 left and takes its 3 tries:
    the tier ends at 4, 2 past its cap, the most a call can take it."""
    payoffs(conn, 3)
    fill.use(three_tries(2))
    fill.server.script = [None, "503", "503", None]

    fill.run()

    last = fill.last()
    assert fill.server.titles() == ["Song 1", "Song 2", "Song 2", "Song 2"]
    assert counts(last) == ({"payoff": 2}, {"payoff": 4}, {"payoff": 4})


# --- Q6: one try counts as before ---------------------------------------------------------------


def test_under_one_try_a_call_counts_1_against_the_cap(conn: Conn, fill: Fill) -> None:
    """D10 as it stands: cap 2, the first call refused (one request, then the 10 s pause), the
    second answered; the third pair is not planned."""
    payoffs(conn, 3)
    fill.use(limits(caps={FillTier.PAYOFF: 2}))
    fill.server.script = ["503", None]

    fill.run()

    last = fill.last()
    assert fill.server.titles() == ["Song 1", "Song 2"]
    assert fill.server.pauses == [(1, PAUSE)]
    assert nonzero(last["failed"]) == {"payoff": 1}
    assert counts(last) == ({"payoff": 2}, {"payoff": 2}, {"payoff": 2})


# --- Q2: each row holds each tier's count and requests ------------------------------------------


def test_each_counted_row_holds_each_tiers_count_and_requests(conn: Conn, fill: Fill) -> None:
    payoffs(conn, 1)

    fill.run()

    counted = [row for row in fill.rows() if "calls" in row]
    assert counted
    for row in counted:
        assert set(row["counted"]) == {tier.value for tier in FillTier}
        assert set(row["requested"]) == {tier.value for tier in FillTier}
    assert counts(fill.last()) == ({"payoff": 1}, {"payoff": 1}, {"payoff": 1})
