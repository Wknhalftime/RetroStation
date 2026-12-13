"""A fill run carries the end of a wait it handed on (phase 4.1 D26; AUD-R106).

A grown wait that doesn't fit what is left of a batch's 110 s ends the batch at the refusal; the
run is handed on with ``not_before``, the wait's end on the wall clock, and the next batch makes
no request before it. The run's state rides from batch to batch as JSON in the queue, so the
moment must survive that, and a run's state from before AUD-R106, which has no such key, reads
as no wait.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from backend.domain.cache_fill import FillRun
from backend.domain.enums import FillTier

AT = datetime(2026, 12, 13, 20, 0, tzinfo=UTC)


def test_a_new_run_waits_for_nothing() -> None:
    assert FillRun.start(AT).not_before is None


def test_the_end_of_a_wait_survives_the_queue() -> None:
    run = replace(
        FillRun.start(AT),
        not_before=AT + timedelta(seconds=154),
        in_a_row=4,
        failed={FillTier.PAYOFF: 4},
        requests=4,
    )

    back = FillRun.from_json(run.to_json())

    assert (back.in_a_row, back.failed[FillTier.PAYOFF], back.requests) == (4, 4, 4)
    assert back.not_before == AT + timedelta(seconds=154)
    assert back.not_before is not None and back.not_before.utcoffset() == timedelta(0)


def test_the_queue_holds_the_moment_as_an_iso_time_or_null() -> None:
    waiting = replace(FillRun.start(AT), not_before=AT + timedelta(seconds=80))

    assert json.loads(waiting.to_json())["not_before"] == "2026-12-13T20:01:20+00:00"
    assert json.loads(FillRun.start(AT).to_json())["not_before"] is None


def test_a_run_without_a_wait_comes_back_without_one() -> None:
    run = FillRun.start(AT)

    assert FillRun.from_json(run.to_json()).not_before is None


def test_a_runs_state_from_before_adaptive_waits_reads_as_no_wait() -> None:
    before = json.dumps({"started_at": AT.isoformat(), "in_a_row": 3, "requests": 7})

    run = FillRun.from_json(before)

    assert run.not_before is None
    assert run.in_a_row == 3
