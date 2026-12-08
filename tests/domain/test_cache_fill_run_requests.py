"""What a fill run's caps count (phase 4.1 D23, Lance: "Retries don't count", then "Count 3-try
songs"; AUD-R098 (3)), with no database. ``tests/tasks/test_cache_fill_caps_requests.py`` is its
half through the fill's tasks.

Under D10's one try a call was one request (the plan holds no cached key), and the caps counted
calls. Under the client's own 3 tries a call makes 1 to 3 requests: against the caps a call of 1
or 2 requests counts 1, and a call of 3 (answered on its third try, or refused all three times)
counts 3.

- **Q0:** ``cap_count(requests)``: 1 for 1 or 2 requests, 3 for 3; and 3 for more (a call can
  make no more than its 3 tries' requests, so 3 is the most a call counts).
- **Q1:** ``FillRun`` keeps each tier's count against its cap (``counted``) and its requests
  (``requested``, for the report) beside its calls; ``used(tier)``, what the tier's cap counts,
  reads ``counted``.
- **Q2:** both ride from batch to batch in the run's state and on each progress row, by tier,
  zeros included, as the calls do.
- **Q3:** a run's state written before D23 has neither: it reads its calls as both (one request
  a call under one try), so a run in flight across the change keeps its caps.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from backend.domain.cache_fill import FillRun, cap_count
from backend.domain.enums import FillTier

AT = "2026-12-07T10:00:00+00:00"
TAIL, PAYOFF = FillTier.TAIL, FillTier.PAYOFF


# --- Q0: what a call counts ---------------------------------------------------------------------


@pytest.mark.parametrize(("requests", "counts"), [(1, 1), (2, 1), (3, 3), (4, 3)])
def test_a_call_counts_1_or_3_if_it_took_3_tries(requests: int, counts: int) -> None:
    assert cap_count(requests) == counts


# --- Q1: what a cap counts ----------------------------------------------------------------------


def test_used_reads_the_tiers_count_not_its_calls_or_requests() -> None:
    run = FillRun(started_at=AT, calls={TAIL: 2}, requested={TAIL: 5}, counted={TAIL: 4})

    assert run.used(TAIL) == 4
    assert run.used(PAYOFF) == 0


def test_a_new_run_has_used_nothing() -> None:
    run = FillRun.start(datetime(2026, 12, 7, 10, 0, tzinfo=UTC))

    assert all(run.used(tier) == 0 for tier in FillTier)


# --- Q2: from batch to batch, and on each row ---------------------------------------------------


def test_the_totals_carry_each_tiers_requests_and_count_zeros_included() -> None:
    run = FillRun(started_at=AT, calls={TAIL: 2}, requested={TAIL: 5}, counted={TAIL: 4})

    totals = run.totals()

    assert list(totals) == ["calls", "failed", "skipped", "requested", "counted"]
    assert totals["requested"] == {tier.value: 5 if tier is TAIL else 0 for tier in FillTier}
    assert totals["counted"] == {tier.value: 4 if tier is TAIL else 0 for tier in FillTier}


def test_the_runs_state_carries_them_to_the_next_batch() -> None:
    run = FillRun(
        started_at=AT,
        calls={TAIL: 2, PAYOFF: 1},
        requested={TAIL: 5, PAYOFF: 1},
        counted={TAIL: 4, PAYOFF: 1},
        requests=6,
    )

    again = FillRun.from_json(run.to_json())

    assert (again.used(TAIL), again.used(PAYOFF), again.requests) == (4, 1, 6)
    assert again.totals()["requested"]["tail"] == 5
    assert json.loads(run.to_json())["counted"]["tail"] == 4


# --- Q3: a run's state from before D23 ----------------------------------------------------------


def test_a_state_from_before_reads_its_calls_as_its_count_and_requests() -> None:
    before = json.dumps({"started_at": AT, "calls": {"tail": 7, "payoff": 3}, "requests": 10})

    run = FillRun.from_json(before)

    assert (run.used(TAIL), run.used(PAYOFF)) == (7, 3)
    assert run.totals()["requested"]["tail"] == 7


def test_a_state_since_reads_its_own_count_and_requests() -> None:
    since = json.dumps(
        {
            "started_at": AT,
            "calls": {"tail": 7},
            "requested": {"tail": 12},
            "counted": {"tail": 11},
            "requests": 12,
        }
    )

    run = FillRun.from_json(since)

    assert (run.used(TAIL), run.totals()["requested"]["tail"]) == (11, 12)
