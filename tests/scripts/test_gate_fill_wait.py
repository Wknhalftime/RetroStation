"""The fill driver's wait alternation (``scripts/gate_fill.py``; 4.2 D30, 4.1 D26; AUD-R106), with
no database. ``test_gate_fill_wait_pg.py`` is its half through live runs on the bench database.

4.1 D26 tests a wait that grows against D10's fixed 10 s: the next run alternates them, batch by
batch, one try a call and the clock's 1.1 s on both sides, the User-Agent the new one. The keep
rule (Lance's word on ask 1): growing is kept if it is refused less, read as the refused share of
the requests made right after a refusal.

- **W1, the alternation:** ``--alternate-wait`` makes a live run's batches alternate the wait
  rule, fixed first, then growing, and so on. Without it every batch takes ``FILL_LIMITS``' own
  rule (fixed, until run 7 is read).
- **W2, each outcome's wait:** the guard stamps each request's outcome with its batch's rule
  (``wait``: "fixed" or "growing", null when the guard has none) and with the seconds since the
  request before it the guard let through ended (``waited``, on the guard's steady clock, the
  module's ``monotonic`` unless given; null for the run's first). The record's eleventh and
  twelfth fields, after the tag. A request the guard refuses neither waits nor ends a wait. Runs
  1-6's records (seven to ten fields) still read, with null there, and count in no side.
- **W3, the sums by wait:** a side's requests, answered, refused and skipped are those its
  batches sent. A request right after a refusal (the request before it in the run refused) counts
  on the side of the refused request, whose batch picked the wait before it; so does one after 2
  or more refusals in a row, where the sides' waits differ (the first is 10 s on both). An answer
  ends refusals in a row; a skipped request (a search's 404) is no refusal and ends none, as the
  fill counts its failed calls in a row.
- **W4, the report:** the keep rule's line first (refused right after a refusal, a side each),
  then a line a side, fixed first, numbers only; "by wait: none" when nothing was stamped.
- **W5, the caps line** names the alternation of waits, and a growing rule's steps; without
  either, "a 10 s pause" as before.
- **W6, no request without ``--live``:** ``--alternate-wait`` goes with a live run only, and runs
  alone: never with ``--alternate-pace``, ``--alternate-retry`` or ``--alternate-agent``. Any
  other use is refused before any connection or request.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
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
T0 = datetime(2026, 12, 13, 22, 0, tzinfo=UTC)


@pytest.fixture
def gate_fill() -> ModuleType:
    return load_tool("gate_fill")


def outcome(gate_fill: ModuleType, wait: str | None, status: int | None, **rest: Any) -> Any:
    return gate_fill.Outcome(
        at=T0.isoformat(),
        kind="name_title",
        status=status,
        pace=1.1,
        attempts=1,
        agent="new",
        wait=wait,
        **rest,
    )


# --- W1: the alternation ------------------------------------------------------------------------


def test_the_alternation_is_fixed_then_growing(gate_fill: ModuleType) -> None:
    assert gate_fill.ALTERNATING_WAITS == ("fixed", "growing")


def test_alternating_batches_switch_the_wait_every_batch_from_fixed(gate_fill: ModuleType) -> None:
    waits = [gate_fill.batch_wait(FILL_LIMITS, n, alternate=True) for n in range(1, 6)]

    assert waits == ["fixed", "growing", "fixed", "growing", "fixed"]


def test_without_the_option_every_batch_takes_the_limits_rule(gate_fill: ModuleType) -> None:
    assert [gate_fill.batch_wait(FILL_LIMITS, n, alternate=False) for n in (1, 2, 3)] == [
        "fixed"
    ] * 3
    grows = replace(FILL_LIMITS, pause_grows=True)
    assert gate_fill.batch_wait(grows, 2, alternate=False) == "growing"


def test_the_option_is_the_fourth_alternation(gate_fill: ModuleType) -> None:
    assert gate_fill.ALTERNATIONS == (
        "--alternate-pace",
        "--alternate-retry",
        "--alternate-agent",
        "--alternate-wait",
    )


# --- W2: each outcome's wait --------------------------------------------------------------------


class Steady:
    """A steady clock that moves 1 s a request (inside it) and as a test says between them."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def network(monkeypatch: pytest.MonkeyPatch, steady: Steady, *statuses: int) -> None:
    left = list(statuses)

    def handle(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        steady.now += 1.0
        return httpx.Response(left.pop(0), json={}, request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)


def wall() -> Callable[[], datetime]:
    return lambda: T0


def search() -> None:
    with httpx.Client() as client:
        client.get(f"{API}/recording/", params=NAME_TITLE)


def test_the_guard_stamps_each_outcome_with_its_batchs_wait_and_the_seconds_waited(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    steady = Steady()
    network(monkeypatch, steady, 503, 503, 200)
    guard = gate_fill.RequestGuard(gate_fill.LIVE_KINDS, now=wall(), clock=steady, wait="fixed")

    with guard.installed():
        search()  # 0 to 1 s
        steady.now += 10.0
        guard.wait = "growing"
        search()  # 11 to 12 s
        steady.now += 20.0
        guard.wait = "fixed"
        search()  # 32 to 33 s

    assert [o.record()["wait"] for o in guard.outcomes] == ["fixed", "growing", "fixed"]
    assert [o.record()["waited"] for o in guard.outcomes] == [None, 10.0, 20.0]


def test_a_request_the_guard_refuses_neither_waits_nor_ends_a_wait(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    steady = Steady()
    network(monkeypatch, steady, 503, 200)
    guard = gate_fill.RequestGuard(gate_fill.LIVE_KINDS, now=wall(), clock=steady, wait="fixed")

    with guard.installed():
        search()  # 0 to 1 s
        steady.now += 4.0
        with pytest.raises(gate_fill.OtherRequestError), httpx.Client() as client:
            client.get("https://musicbrainz.org/ws/2/release/x")
        steady.now += 6.0
        search()  # 11 to 12 s

    assert [o.record()["waited"] for o in guard.outcomes] == [None, 10.0]


def test_the_guards_steady_clock_is_the_modules_monotonic_unless_given(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The seam the live half sets: ``gate_fill.monotonic``, read as each request goes out."""
    steady = Steady()
    network(monkeypatch, steady, 503, 200)
    monkeypatch.setattr(gate_fill, "monotonic", steady)
    guard = gate_fill.RequestGuard(gate_fill.LIVE_KINDS, now=wall())

    with guard.installed():
        search()
        steady.now += 10.0
        search()

    assert [o.record()["waited"] for o in guard.outcomes] == [None, 10.0]


def test_a_guard_given_no_wait_records_none_after_the_tag(gate_fill: ModuleType) -> None:
    assert gate_fill.RequestGuard(gate_fill.LIVE_KINDS).wait is None
    fields = list(outcome(gate_fill, None, 200).record())
    assert fields[7:] == ["pace", "attempts", "agent", "wait", "waited"]
    assert outcome(gate_fill, None, 200).record()["waited"] is None


RUN_6 = {
    "at": T0.isoformat(),
    "kind": "name_title",
    "status": 503,
    "error": None,
    "message": None,
    "retry_after": "1",
    "body": "busy",
    "pace": 1.1,
    "attempts": 1,
    "agent": "new",
}
RUN_4 = {key: RUN_6[key] for key in list(RUN_6)[:7]}


@pytest.mark.parametrize("record", [RUN_4, RUN_6], ids=["seven fields", "ten fields"])
def test_runs_1_to_6s_records_still_read(gate_fill: ModuleType, record: dict[str, Any]) -> None:
    read = gate_fill.Outcome(**record)

    assert (read.wait, read.waited) == (None, None)
    assert read.record() == {
        "pace": None,
        "attempts": None,
        "agent": None,
        **record,
        "wait": None,
        "waited": None,
    }
    assert gate_fill.wait_lines([read]) == {}


# --- W3: the sums by wait -----------------------------------------------------------------------

# One run's batches, alternating, one call a batch or more: (wait, status) a request, in the order
# they went out.
RUN = [
    ("fixed", 200),
    ("fixed", 503),  # refused: the next request is right after it, on the fixed side
    ("growing", 503),  # right after a fixed refusal, refused; 2 in a row
    ("growing", 404),  # right after a growing refusal (2 in a row), skipped
    ("fixed", 503),  # not right after a refusal (a skip before it); 3 in a row
    ("fixed", 200),  # right after a fixed refusal (3 in a row), answered
    ("growing", 503),  # 1 in a row
    ("fixed", 503),  # right after a growing refusal (1 in a row), refused; 2 in a row
    ("growing", 200),  # right after a fixed refusal (2 in a row), answered
]


def run_outcomes(gate_fill: ModuleType) -> list[Any]:
    return [outcome(gate_fill, wait, status) for wait, status in RUN]


def test_the_sums_by_wait(gate_fill: ModuleType) -> None:
    lines = gate_fill.wait_lines(run_outcomes(gate_fill))

    assert list(lines) == ["fixed", "growing"]
    assert lines["fixed"] == gate_fill.WaitLine(
        requests=5,
        answered=2,
        refused=3,
        skipped=0,
        after_refusal=3,
        after_refusal_refused=1,
        after_two=2,
        after_two_refused=0,
    )
    assert lines["growing"] == gate_fill.WaitLine(
        requests=4,
        answered=1,
        refused=2,
        skipped=1,
        after_refusal=2,
        after_refusal_refused=1,
        after_two=1,
        after_two_refused=0,
    )


def test_the_sides_add_up_to_the_runs_requests(gate_fill: ModuleType) -> None:
    lines = gate_fill.wait_lines(run_outcomes(gate_fill)).values()

    assert sum(line.requests for line in lines) == len(RUN)
    assert sum(line.refused for line in lines) == sum(1 for _w, s in RUN if s == 503)


@pytest.mark.parametrize("failure", [{"status": 429}, {"status": None, "error": "ReadTimeout"}])
def test_any_failure_the_fill_counts_is_a_refusal(
    gate_fill: ModuleType, failure: dict[str, Any]
) -> None:
    """A 429, a 5xx and anything raised are failed calls to the fill, and so refusals here."""
    rest = {name: value for name, value in failure.items() if name != "status"}
    run = [outcome(gate_fill, "growing", failure["status"], **rest)]
    run += [outcome(gate_fill, "fixed", 200)]

    lines = gate_fill.wait_lines(run)

    assert (lines["growing"].refused, lines["growing"].after_refusal) == (1, 1)


def test_a_record_with_no_wait_is_in_no_side_but_still_comes_before(gate_fill: ModuleType) -> None:
    run = [outcome(gate_fill, None, 503), outcome(gate_fill, "fixed", 503)]
    run += [outcome(gate_fill, "fixed", 200)]

    lines = gate_fill.wait_lines(run)

    assert list(lines) == ["fixed"]
    assert (lines["fixed"].requests, lines["fixed"].after_refusal) == (2, 1)
    assert (lines["fixed"].after_two, lines["fixed"].after_two_refused) == (1, 0)


def test_no_stamped_request_has_no_side(gate_fill: ModuleType) -> None:
    assert gate_fill.wait_lines([]) == {}


# --- W4: the report -----------------------------------------------------------------------------


def test_the_report_prints_the_keep_rules_line_then_a_line_a_side(gate_fill: ModuleType) -> None:
    printed = gate_fill.wait_report(run_outcomes(gate_fill))

    assert printed == [
        "refused right after a refusal (4.1 D26's keep rule: fewer): fixed 1 of 3 (33%),"
        " growing 1 of 2 (50%)",
        "wait fixed: 5 requests, 2 answered, 3 refused, 0 skipped; right after a refusal: 3, of"
        " them refused 1 (33%); after 2 or more in a row: 2, of them refused 0 (0%)",
        "wait growing: 4 requests, 1 answered, 2 refused, 1 skipped; right after a refusal: 2, of"
        " them refused 1 (50%); after 2 or more in a row: 1, of them refused 0 (0%)",
    ]
    assert not any("kept" in line or "keep it" in line for line in printed)


def test_a_side_with_no_refusal_before_reads_so(gate_fill: ModuleType) -> None:
    printed = gate_fill.wait_report([outcome(gate_fill, "growing", 200)])

    assert printed == [
        "refused right after a refusal (4.1 D26's keep rule: fewer): growing 0 of 0",
        "wait growing: 1 request, 1 answered, 0 refused, 0 skipped; right after a refusal: 0, of"
        " them refused 0; after 2 or more in a row: 0, of them refused 0",
    ]


def test_nothing_stamped_reads_none(gate_fill: ModuleType) -> None:
    assert gate_fill.wait_report([]) == ["by wait: none"]


# --- W5: the caps line --------------------------------------------------------------------------

CAPS = (
    "caps: payoff 10, c68 0, c18 0, confirmations 0, work_links 0, tail 10, aliases uncapped;"
    " a batch 100 calls or 110 s, cut-off 5, 1 attempt"
)


def test_the_caps_line_names_the_alternation_of_waits(gate_fill: ModuleType) -> None:
    limits = gate_fill.fill_limits(FILL_LIMITS, payoff=10, tail=10)

    assert gate_fill.limits_line(limits, alternate=False, alternate_wait=True) == (
        f"{CAPS}, alternating a fixed 10 s / a growing 10, 20, 40, 80 s pause by batch,"
        " a 1.1 s pace, 120 minutes a run"
    )


def test_a_growing_rule_names_its_steps(gate_fill: ModuleType) -> None:
    limits = replace(gate_fill.fill_limits(FILL_LIMITS, payoff=10, tail=10), pause_grows=True)

    assert gate_fill.limits_line(limits, alternate=False) == (
        f"{CAPS}, a growing 10, 20, 40, 80 s pause, a 1.1 s pace, 120 minutes a run"
    )


def test_without_either_the_caps_line_reads_as_before(gate_fill: ModuleType) -> None:
    limits = gate_fill.fill_limits(FILL_LIMITS, payoff=10, tail=10)

    assert gate_fill.limits_line(limits, alternate=False) == (
        f"{CAPS}, a 10 s pause, a 1.1 s pace, 120 minutes a run"
    )


# --- W6: no request without --live -------------------------------------------------------------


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
def test_the_alternation_of_waits_goes_with_a_live_run_only(
    gate_fill: ModuleType, process_env: None, nothing_reached: None, mode: str
) -> None:
    with pytest.raises(SystemExit, match="--alternate-wait go with --live only"):
        gate_fill.main(["--dsn", BENCH, mode, "--alternate-wait"])


def test_the_alternation_of_waits_alone_names_no_mode_and_is_refused(
    gate_fill: ModuleType, process_env: None, nothing_reached: None
) -> None:
    with pytest.raises(SystemExit, match="name one of --live, --smoke or --report"):
        gate_fill.main(["--dsn", BENCH, "--alternate-wait"])


def test_an_alternating_live_run_still_names_its_caps(
    gate_fill: ModuleType, process_env: None, nothing_reached: None
) -> None:
    with pytest.raises(SystemExit, match="--payoff and --tail"):
        gate_fill.main(["--dsn", BENCH, "--live", "--alternate-wait"])


@pytest.mark.parametrize("other", ["--alternate-pace", "--alternate-retry", "--alternate-agent"])
def test_the_alternation_of_waits_runs_alone(
    gate_fill: ModuleType, process_env: None, nothing_reached: None, other: str
) -> None:
    """The tries and the tag stay frozen (one try, the new tag), and so does the pace."""
    with pytest.raises(SystemExit, match=f"--alternate-wait runs alone, not with {other}"):
        gate_fill.main([*LIVE, "--alternate-wait", other])


def test_the_refusal_names_every_other_alternation_given(
    gate_fill: ModuleType, process_env: None, nothing_reached: None
) -> None:
    with pytest.raises(
        SystemExit,
        match=r"--alternate-wait runs alone, not with --alternate-retry or --alternate-agent"
        r" \(4\.2 D30\)",
    ):
        gate_fill.main([*LIVE, "--alternate-wait", "--alternate-retry", "--alternate-agent"])
