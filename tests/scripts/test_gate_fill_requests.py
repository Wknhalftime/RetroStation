"""The driver's tail ledger (``scripts/gate_fill.py``; 4.2 D23; 4.1 D23, Lance: "Retries don't
count", then "Count 3-try songs"; AUD-R098 (3)), with no database. ``test_gate_fill_retry_pg.py``
runs it end to end.

D23's 4,100 counts the tail as its cap does: a call of 1 or 2 requests counts 1, and a call of 3
counts 3. The fill's rows hold each tier's count since 4.1 D23 (``counted``) and its requests
(``requested``); runs 1-5's rows have neither, and their calls count instead, one request each.

- **L1:** a run's tail is its rows' largest tail count, or, on a row from before, its calls; its
  requests the same way, beside it.
- **L2:** a run that didn't end completed (killed) counts more for the call in flight: the most
  a call can count (``MOST_TRIES``, 3) since D23, one on a row from before. Its requests add
  nothing: no row holds them.
- **L3:** a batch that failed and kept no counts is bounded in calls, as before.
- **L4:** the report's line: "N of 4,100 used on this copy, M left (R requests; a call counts 1,
  or 3 if it took 3 tries)", the failed batches' note inside it; the ``--tail`` refusal's:
  "N of 4,100 used on this copy, M left".
"""

from __future__ import annotations

from types import ModuleType
from typing import Any

import pytest

from backend.domain.enums import FillTier
from tests.scripts.gate_world import load_tool

FILL = "mb_cache_fill"


@pytest.fixture
def gate_fill() -> ModuleType:
    return load_tool("gate_fill")


def row(run: str, status: str, **progress: Any) -> dict[str, Any]:
    """A fill row as the ledger reads it back: task type and status, then progress_data."""
    return {"task_type": FILL, "status": status, "run_started_at": run, **progress}


# --- L1: a run's tail ---------------------------------------------------------------------------


def test_a_run_since_d23_counts_its_tails_count_and_requests(gate_fill: ModuleType) -> None:
    rows = [
        row("a", "completed", calls={"tail": 10}, counted={"tail": 14}, requested={"tail": 18}),
        row(
            "a",
            "completed",
            calls={"tail": 20},
            counted={"payoff": 4, "tail": 30},
            requested={"payoff": 4, "tail": 35},
        ),
    ]

    ledger = gate_fill.tail_ledger(rows, batch_calls=100)

    assert (ledger.used, ledger.requests) == (30, 35)


def test_a_run_from_before_counts_its_calls(gate_fill: ModuleType) -> None:
    rows = [
        row("run 5", "completed", calls={"tail": 300}),
        row("run 6", "completed", calls={"tail": 10}, counted={"tail": 14}, requested={"tail": 18}),
    ]

    ledger = gate_fill.tail_ledger(rows, batch_calls=100)

    assert (ledger.used, ledger.requests) == (300 + 14, 300 + 18)


def test_a_run_with_no_tail_call_adds_nothing(gate_fill: ModuleType) -> None:
    rows = [row("payoff", "completed", calls={"payoff": 50}, counted={"payoff": 52})]

    ledger = gate_fill.tail_ledger(rows, batch_calls=100)

    assert (ledger.used, ledger.requests, ledger.uncounted_batches) == (0, 0, 0)


# --- L2: the call a killed run was in -----------------------------------------------------------


def test_a_killed_run_counts_the_most_a_call_can_for_its_call_in_flight(
    gate_fill: ModuleType,
) -> None:
    rows = [
        row("since", "failed", calls={"tail": 40}, counted={"tail": 70}, requested={"tail": 90}),
        row("before", "running", calls={"tail": 40}),  # killed, from before D23
    ]

    ledger = gate_fill.tail_ledger(rows, batch_calls=100)

    assert gate_fill.MOST_TRIES == 3
    assert (ledger.used, ledger.requests, ledger.uncounted_batches) == (
        70 + 3 + 40 + 1,
        90 + 40,
        0,
    )


# --- L3: a failed batch with no counts ----------------------------------------------------------


def test_a_failed_batch_with_no_counts_is_bounded_in_calls(gate_fill: ModuleType) -> None:
    rows = [{"task_type": FILL, "status": "failed", "processed": 3, "total": 100, "error": "boom"}]

    ledger = gate_fill.tail_ledger(rows, batch_calls=100)

    assert (ledger.used, ledger.requests, ledger.uncounted_batches) == (4, 0, 1)


# --- L4: the lines ------------------------------------------------------------------------------


def print_ledger(
    gate_fill: ModuleType, capsys: pytest.CaptureFixture[str], uncounted: int
) -> list[str]:
    nothing = gate_fill.WorkLeft(keys=0, requests=0)
    report = gate_fill.Report(
        last={},
        tiers={},
        requests=None,
        from_cache=None,
        d14={},
        cache_added={},
        tail_used=1_189,
        tail_requests=1_250,
        tail_left=2_911,
        uncounted_batches=uncounted,
        work_left={tier.value: nothing for tier in FillTier},
    )
    gate_fill.print_report(report, "retrostation_bench_gate_unit")
    return capsys.readouterr().out.splitlines()


def test_the_reports_tail_line_names_its_count_and_requests(
    gate_fill: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = print_ledger(gate_fill, capsys, uncounted=0)

    assert (
        "the tail (D23): 1,189 of 4,100 used on this copy, 2,911 left (1,250 requests; a call"
        " counts 1, or 3 if it took 3 tries)"
    ) in lines


def test_the_failed_batches_note_is_inside_it(
    gate_fill: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    lines = print_ledger(gate_fill, capsys, uncounted=2)

    assert (
        "the tail (D23): 1,189 of 4,100 used on this copy, 2,911 left (1,250 requests; a call"
        " counts 1, or 3 if it took 3 tries; failed batches counted at their bound: 2)"
    ) in lines
