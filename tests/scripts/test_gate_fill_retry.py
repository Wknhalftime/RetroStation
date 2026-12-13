"""The fill driver's retry alternation (``scripts/gate_fill.py``; 4.2 D28, 4.1 D23), with no
database. ``test_gate_fill_retry_pg.py`` is its half through live runs on the bench database.

4.1 D23 tests the client's own retry against D10: the next tail run alternates, batch by batch,
D10's one try (10 s after a refused call) and ``with_attempts(3)``, ``_fetch``'s own policy (3
tries; tenacity waits 2 s, then 2 s), both at the clock's 1.1 s. The keep rule (the
coordinator's reading): the retry is kept if its batches answer more keys a minute.

- **T1, the alternation:** ``--alternate-retry`` makes a live run's batches alternate a call's
  tries, 1 first, then 3, and so on, every other rule as D4 sets it. Without it every batch makes
  ``FILL_LIMITS``' own tries (1). The fill's pace is back at 1.1 s (D23), so both sides take their
  turns at 1.1 s.
- **T2, each outcome's tries:** the guard stamps each request's outcome with its batch's tries,
  the record's ninth field, after ``pace`` (``attempts``, null when the guard has none; 4.2 D29's
  tag follows it). Runs 1-5's records (seven fields, then eight with ``pace``) still read, and
  count in no side.
- **T3, the sums by tries:** each side's requests, answered, refused and skipped, calls and failed
  calls, and batch minutes, from the batch rows: each batch's last row less the one before it in
  the run (the rows count the run so far; a failed batch leaves none, so its requests count in no
  side's minutes either). A call answered on a later try is one answered call: answered = calls -
  failed - skipped, and refused = requests - answered - skipped (``plan_run`` plans no cached
  key). Answers a minute = answered / batch minutes. The sides add up to the run's last row.
- **T4, right after a refusal,** from the outcomes in the order they went out: on the 1-try side,
  a request whose request before it in the run was refused (the next key's, after D10's 10 s
  pause; a batch's first counts after the last batch's last); on the 3-try side, a call's next
  try (the same key's, after tenacity's 2 s). A try follows only a 429 or a 5xx with nothing
  raised, and a call has at most its batch's tries: a timeout, a network error or a dropped body
  is not retried, and the request after a call's third refused try is the next key's.
- **T5, the report:** the keep rule's line first ("answers a minute", a side each), then a line a
  side, 1 try first, numbers only; "by tries: none" when no batch ended.
- **T6, the caps line** names the alternation of tries; without it, "1 attempt" as before.
- **T7, no request without ``--live``:** ``--alternate-retry`` goes with a live run only, never
  with ``--alternate-pace``, and any other use is refused before any connection or request.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import ModuleType
from typing import Any

import httpx
import psycopg
import pytest

from backend.services.cache_fill_constants import FILL_LIMITS
from tests.scripts.gate_world import load_tool

API = "https://musicbrainz.org/ws/2"
BENCH = "host=localhost dbname=retrostation_bench_gate_unit user=retrostation"  # never reached
NAME_TITLE = {"query": 'artist:(HEART) AND recording:"Barracuda"', "fmt": "json", "limit": "100"}
LIVE = ["--dsn", BENCH, "--live", "--payoff", "1", "--tail", "1"]
T0 = datetime(2026, 12, 6, 22, 0, tzinfo=UTC)


@pytest.fixture
def gate_fill() -> ModuleType:
    return load_tool("gate_fill")


def outcome(
    gate_fill: ModuleType, attempts: int | None, status: int | None, error: str | None = None
) -> Any:
    return gate_fill.Outcome(
        at=T0.isoformat(),
        kind="name_title",
        status=status,
        error=error,
        pace=1.1,
        attempts=attempts,
    )


# --- T1: the alternation ------------------------------------------------------------------------


def test_the_alternation_is_one_try_then_three(gate_fill: ModuleType) -> None:
    assert gate_fill.ALTERNATING_ATTEMPTS == (1, 3)


def test_alternating_batches_switch_the_tries_every_batch_from_one(gate_fill: ModuleType) -> None:
    tries = [gate_fill.batch_attempts(FILL_LIMITS, n, alternate=True) for n in range(1, 7)]

    assert tries == [1, 3, 1, 3, 1, 3]


def test_without_the_option_every_batch_makes_the_limits_tries(gate_fill: ModuleType) -> None:
    assert [gate_fill.batch_attempts(FILL_LIMITS, n, alternate=False) for n in (1, 2, 3)] == [1] * 3
    more = replace(FILL_LIMITS, attempts=2)
    assert gate_fill.batch_attempts(more, 2, alternate=False) == 2


def test_both_sides_take_their_turns_at_the_clocks_11_s(gate_fill: ModuleType) -> None:
    """D23: 4.1 D21's 1.5 s failed its read, so the fill's pace is back at the clock's 1.1 s,
    and a run that alternates the tries runs every batch at it."""
    limits = gate_fill.fill_limits(FILL_LIMITS, payoff=10, tail=10)

    assert FILL_LIMITS.pace_seconds == 1.1
    assert [gate_fill.batch_pace(limits, n, alternate=False) for n in (1, 2, 3, 4)] == [1.1] * 4


# --- T2: each outcome's tries -------------------------------------------------------------------


def network(monkeypatch: pytest.MonkeyPatch, *statuses: int) -> None:
    left = list(statuses)

    def handle(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        return httpx.Response(left.pop(0), json={}, request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)


def clock(*times: datetime) -> Callable[[], datetime]:
    left = list(times)
    return lambda: left.pop(0)


def search() -> None:
    with httpx.Client() as client:
        client.get(f"{API}/recording/", params=NAME_TITLE)


def test_the_guard_stamps_each_outcome_with_its_batchs_tries(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    network(monkeypatch, 200, 503, 200)
    later = clock(T0, T0 + timedelta(seconds=1), T0 + timedelta(seconds=2))
    guard = gate_fill.RequestGuard(gate_fill.LIVE_KINDS, now=later, pace=1.1, attempts=1)

    with guard.installed():
        search()
        guard.attempts = 3
        search()
        guard.attempts = 1
        search()

    assert [o.record()["attempts"] for o in guard.outcomes] == [1, 3, 1]
    assert [o.record()["pace"] for o in guard.outcomes] == [1.1, 1.1, 1.1]
    assert [o.status for o in guard.outcomes] == [200, 503, 200]


def test_a_guard_given_no_tries_records_none_after_the_pace(gate_fill: ModuleType) -> None:
    assert gate_fill.RequestGuard(gate_fill.LIVE_KINDS).attempts is None
    assert outcome(gate_fill, None, 200).record()["attempts"] is None
    assert list(outcome(gate_fill, 3, 200).record())[7:9] == ["pace", "attempts"]  # then the tag


RUN_4 = {
    "at": T0.isoformat(),
    "kind": "name_title",
    "status": 503,
    "error": None,
    "message": None,
    "retry_after": "1",
    "body": "busy",
}
RUN_5 = {**RUN_4, "pace": 1.5}


@pytest.mark.parametrize("record", [RUN_4, RUN_5], ids=["seven fields", "eight fields"])
def test_runs_1_to_5s_records_still_read(gate_fill: ModuleType, record: dict[str, Any]) -> None:
    read = gate_fill.Outcome(**record)

    assert read.attempts is None
    assert read.record() == {
        "pace": None,
        **record,
        "attempts": None,
        "agent": None,
        "wait": None,
        "waited": None,
    }
    assert gate_fill.tries_lines([read], []) == {}


# --- T3: the sums by tries ----------------------------------------------------------------------


def row(calls: dict[str, int], failed: dict[str, int], skipped: dict[str, int], **rest: Any) -> Any:
    """A batch's last row as the fill writes it: the run's counts so far."""
    return {"calls": calls, "failed": failed, "skipped": skipped, **rest}


# One run's three batches: 1 try, 3 tries, 1 try. (tries, status, exception class) a request, in
# the order they went out; each batch's last row below them.
B1 = [(1, 200, None), (1, 503, None), (1, 200, None), (1, 404, None)]
B2 = [
    (3, 503, None),  # call 1, try 1
    (3, 200, None),  # call 1, try 2: answered on its retry
    (3, 200, None),  # call 2: answered
    (3, None, "ReadTimeout"),  # call 3: a timeout, not retried: a failed call of one request
    (3, 503, None),  # call 4, try 1 (after a timeout: not a retry)
    (3, 404, None),  # call 4, try 2: skipped on its retry
    (3, 503, None),  # call 5, try 1
    (3, 503, None),  # call 5, try 2
    (3, 503, None),  # call 5, try 3: every try refused, the batch's last request
]
B3 = [(1, 503, None), (1, 200, None), (1, 200, None)]
ROWS = [
    (1, row({"payoff": 4}, {"payoff": 1}, {"payoff": 1}, requests=4, minutes=2.0)),
    (
        3,
        row(
            {"payoff": 4, "tail": 5},
            {"payoff": 1, "tail": 2},
            {"payoff": 1, "tail": 1},
            requests=13,
            minutes=5.0,
        ),
    ),
    (
        1,
        row(
            {"payoff": 4, "tail": 8},
            {"payoff": 1, "tail": 3},
            {"payoff": 1, "tail": 1},
            requests=16,
            minutes=6.5,
        ),
    ),
]


def run_outcomes(gate_fill: ModuleType) -> list[Any]:
    return [outcome(gate_fill, tries, status, error) for tries, status, error in B1 + B2 + B3]


def batch_rows(gate_fill: ModuleType) -> list[Any]:
    return [gate_fill.BatchRow(attempts=tries, progress=last) for tries, last in ROWS]


def test_the_sums_by_tries(gate_fill: ModuleType) -> None:
    lines = gate_fill.tries_lines(run_outcomes(gate_fill), batch_rows(gate_fill))

    assert list(lines) == [1, 3]
    assert lines[1] == gate_fill.TriesLine(
        requests=7,
        answered=4,
        refused=2,
        skipped=1,
        calls=7,
        failed_calls=2,
        minutes=3.5,
        after_refusal=3,
        after_refusal_refused=1,
    )
    assert lines[3] == gate_fill.TriesLine(
        requests=9,
        answered=2,
        refused=6,
        skipped=1,
        calls=5,
        failed_calls=2,
        minutes=3.0,
        after_refusal=4,
        after_refusal_refused=2,
    )


def test_answers_a_minute(gate_fill: ModuleType) -> None:
    lines = gate_fill.tries_lines(run_outcomes(gate_fill), batch_rows(gate_fill))

    assert lines[1].per_minute == pytest.approx(4 / 3.5)
    assert lines[3].per_minute == pytest.approx(2 / 3.0)


def test_the_sides_add_up_to_the_runs_last_row(gate_fill: ModuleType) -> None:
    lines = gate_fill.tries_lines(run_outcomes(gate_fill), batch_rows(gate_fill)).values()
    last = ROWS[-1][1]

    assert sum(line.requests for line in lines) == last["requests"] == len(B1 + B2 + B3)
    assert sum(line.calls for line in lines) == sum(last["calls"].values())
    assert sum(line.failed_calls for line in lines) == sum(last["failed"].values())
    assert sum(line.skipped for line in lines) == sum(last["skipped"].values())
    assert sum(line.minutes for line in lines) == pytest.approx(last["minutes"])


def test_a_batch_with_no_row_counts_in_no_sides_sums(gate_fill: ModuleType) -> None:
    """A failed or killed batch leaves outcomes and no last row: the sums are the rows', so its
    requests count in no side's sums or minutes."""
    lines = gate_fill.tries_lines(run_outcomes(gate_fill), batch_rows(gate_fill)[:2])

    assert (lines[1].requests, lines[1].calls, lines[1].minutes) == (4, 4, 2.0)
    assert (lines[3].requests, lines[3].calls, lines[3].minutes) == (9, 5, 3.0)


def test_a_side_with_no_minutes_has_no_answers_a_minute(gate_fill: ModuleType) -> None:
    quick = [gate_fill.BatchRow(attempts=1, progress=row({"payoff": 1}, {}, {}, requests=1))]

    [line] = gate_fill.tries_lines([outcome(gate_fill, 1, 200)], quick).values()

    assert (line.answered, line.minutes, line.per_minute) == (1, 0.0, None)


def test_no_batch_has_no_side(gate_fill: ModuleType) -> None:
    assert gate_fill.tries_lines([], []) == {}


# --- T4: right after a refusal ------------------------------------------------------------------


def after_refusal(gate_fill: ModuleType, run: list[tuple[int, int | None, str | None]]) -> Any:
    """Each side's (right after a refusal, of them refused), for *run*'s requests."""
    outcomes = [outcome(gate_fill, tries, status, error) for tries, status, error in run]
    lines = gate_fill.tries_lines(outcomes, [])
    return {tries: (it.after_refusal, it.after_refusal_refused) for tries, it in lines.items()}


def test_a_calls_next_try_follows_a_429_or_a_5xx(gate_fill: ModuleType) -> None:
    run = [(3, 429, None), (3, 502, None), (3, 200, None)]

    assert after_refusal(gate_fill, run) == {3: (2, 1)}


def test_the_request_after_a_calls_third_refused_try_is_the_next_keys(
    gate_fill: ModuleType,
) -> None:
    """Three refused tries, then the next key's request (after D10's 10 s): not a try. Its own
    next try is."""
    run = [(3, 503, None), (3, 503, None), (3, 503, None), (3, 503, None), (3, 200, None)]

    assert after_refusal(gate_fill, run) == {3: (3, 2)}


@pytest.mark.parametrize("error", ["ReadTimeout", "ConnectError", "RemoteProtocolError"])
def test_a_failure_tenacity_does_not_retry_is_followed_by_the_next_key(
    gate_fill: ModuleType, error: str
) -> None:
    """A timeout, a network error or a body that failed partway (its 503 kept) is not retried:
    the request after it is the next key's, after D10's 10 s."""
    run = [(3, 503 if error == "RemoteProtocolError" else None, error), (3, 200, None)]

    assert after_refusal(gate_fill, run) == {3: (0, 0)}


def test_on_the_one_try_side_the_next_keys_request_follows_any_refusal(
    gate_fill: ModuleType,
) -> None:
    run = [(1, 503, None), (1, None, "ReadTimeout"), (1, 200, None), (1, 404, None), (1, 200, None)]

    assert after_refusal(gate_fill, run) == {1: (2, 1)}


def test_a_batchs_first_request_counts_after_the_last_batchs_last(gate_fill: ModuleType) -> None:
    """A 3-try batch's last call failed every try; the next batch, of 1 try, asks the next key
    after D10's 10 s: right after a refusal on the 1-try side. A 1-try batch's refusal before a
    3-try batch is no try of that batch's first call."""
    run = [(3, 503, None), (3, 503, None), (3, 503, None), (1, 200, None), (1, 503, None)]
    run += [(3, 200, None)]

    assert after_refusal(gate_fill, run) == {3: (2, 2), 1: (1, 0)}


def test_a_record_with_no_tries_is_in_no_side_but_still_comes_before(gate_fill: ModuleType) -> None:
    run = [(1, 200, None)]
    outcomes = [outcome(gate_fill, None, 503), *[outcome(gate_fill, *r) for r in run]]

    lines = gate_fill.tries_lines(outcomes, [])

    assert list(lines) == [1]
    assert (lines[1].after_refusal, lines[1].after_refusal_refused) == (1, 0)


# --- T5: the report -----------------------------------------------------------------------------


def test_the_report_prints_the_keep_rules_line_then_a_line_a_side(gate_fill: ModuleType) -> None:
    printed = gate_fill.tries_report(run_outcomes(gate_fill), batch_rows(gate_fill))

    assert printed == [
        "answers a minute (4.1 D23's keep rule: more): 1 try 1.14, 3 tries 0.67",
        "1 try: 7 requests, 4 answered, 2 refused, 1 skipped; 7 calls, 2 failed (every try"
        " refused); 3.5 batch minutes, 1.14 answers a minute; right after a refusal (the next"
        " key's request, after the 10 s pause): 3, of them refused 1 (33%)",
        "3 tries: 9 requests, 2 answered, 6 refused, 1 skipped; 5 calls, 2 failed (every try"
        " refused); 3.0 batch minutes, 0.67 answers a minute; right after a refusal (the same"
        " key's next try, after 2 s): 4, of them refused 2 (50%)",
    ]
    assert not any("kept" in line or "keep it" in line for line in printed)


def test_a_side_with_no_minutes_reads_so(gate_fill: ModuleType) -> None:
    quick = [gate_fill.BatchRow(attempts=3, progress=row({"tail": 1}, {}, {}, requests=1))]

    printed = gate_fill.tries_report([outcome(gate_fill, 3, 200)], quick)

    assert printed == [
        "answers a minute (4.1 D23's keep rule: more): 3 tries no minutes",
        "3 tries: 1 request, 1 answered, 0 refused, 0 skipped; 1 call, 0 failed (every try"
        " refused); 0.0 batch minutes, no minutes; right after a refusal (the same key's next"
        " try, after 2 s): 0, of them refused 0",
    ]


def test_no_batch_reads_none(gate_fill: ModuleType) -> None:
    assert gate_fill.tries_report([], []) == ["by tries: none"]


# --- T6: the caps line --------------------------------------------------------------------------

CAPS = (
    "caps: payoff 10, c68 0, c18 0, confirmations 0, work_links 0, tail 10, aliases uncapped;"
    " a batch 100 calls or 110 s, cut-off 5"
)


def test_the_caps_line_names_the_alternation_of_tries(gate_fill: ModuleType) -> None:
    limits = gate_fill.fill_limits(FILL_LIMITS, payoff=10, tail=10)

    assert gate_fill.limits_line(limits, alternate=False, alternate_retry=True) == (
        f"{CAPS}, alternating 1 try / 3 tries by batch, a 10 s pause, a 1.1 s pace,"
        " 120 minutes a run"
    )


def test_without_it_the_caps_line_reads_as_before(gate_fill: ModuleType) -> None:
    limits = gate_fill.fill_limits(FILL_LIMITS, payoff=10, tail=10)

    assert gate_fill.limits_line(limits, alternate=False) == (
        f"{CAPS}, 1 attempt, a 10 s pause, a 1.1 s pace, 120 minutes a run"
    )


# --- T7: no request without --live -------------------------------------------------------------


@pytest.fixture
def nothing_reached(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any connection or request fails the test, as in ``test_gate_fill.py``."""

    def no_connection(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the driver connected to a database")

    def no_request(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the driver sent a request")

    monkeypatch.setattr(psycopg.Connection, "connect", classmethod(no_connection))
    monkeypatch.setattr(psycopg.AsyncConnection, "connect", classmethod(no_connection))
    monkeypatch.setattr(psycopg, "connect", no_connection)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_request)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", no_request)


@pytest.mark.parametrize("mode", ["--smoke", "--report"])
def test_the_alternation_of_tries_goes_with_a_live_run_only(
    gate_fill: ModuleType, process_env: None, nothing_reached: None, mode: str
) -> None:
    with pytest.raises(SystemExit, match="--alternate-retry go with --live only"):
        gate_fill.main(["--dsn", BENCH, mode, "--alternate-retry"])


def test_the_alternation_of_tries_alone_names_no_mode_and_is_refused(
    gate_fill: ModuleType, process_env: None, nothing_reached: None
) -> None:
    with pytest.raises(SystemExit, match="name one of --live, --smoke or --report"):
        gate_fill.main(["--dsn", BENCH, "--alternate-retry"])


def test_an_alternating_live_run_still_names_its_caps(
    gate_fill: ModuleType, process_env: None, nothing_reached: None
) -> None:
    with pytest.raises(SystemExit, match="--payoff and --tail"):
        gate_fill.main(["--dsn", BENCH, "--live", "--alternate-retry"])


def test_the_two_alternations_are_never_one_run(
    gate_fill: ModuleType, process_env: None, nothing_reached: None
) -> None:
    with pytest.raises(SystemExit, match="--alternate-pace runs alone, not with --alternate-retry"):
        gate_fill.main([*LIVE, "--alternate-pace", "--alternate-retry"])
