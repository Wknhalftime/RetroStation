"""The fill driver's pace (``scripts/gate_fill.py``; 4.2 D27, 4.1 D21, D22), with no database.
``test_gate_fill_pace_pg.py`` is its half through live runs on the bench database.

4.1 D21 paced the fill at 1.5 s; D22 and 4.2 D27 measured it by alternating 1.1 s and 1.5 s
batch by batch in the first tail run, read by the refusals right after an answer on each side.
Run 5's read failed 1.5 s, so 4.1 D23 put the fill back at the clock's 1.1 s; the alternation
stays in the driver.

- **P1, the alternation:** ``--alternate-pace`` makes a live run's batches alternate the fill's
  pace, 1.1 s first, then 1.5 s, and so on, every other rule as D4 sets it. Without it every
  batch runs at ``FILL_LIMITS``' own pace (1.1 s, 4.1 D23).
- **P2, each outcome's pace:** the guard stamps each request's outcome with its batch's pace,
  the record's eighth field (``pace``, null when the guard has none; 4.2 D28's tries and D29's
  tag follow it).
- **P3, the sums by pace:** each pace's requests, answered, refused and skipped, as the fill
  counts them (answered: a 2xx with nothing raised; refused: a 429 or 5xx, or anything raised,
  a body that failed partway included; skipped: the rest, a search's 404 or a redirect's hop);
  the requests made right after an answer, and how many of those were refused; and D14's two
  lines. A request is right after an answer when the request before it in the run, at either
  pace, was answered: a batch's first request counts after the last batch's last, under its own
  pace; a run's first request, and one after a refusal, a skip or a redirect's hop, does not.
  The paces' sums add up to the run's.
- **P4, the report:** one line a pace, lowest first, numbers only (no verdict: the coordinator
  reads them and Lance decides); "by pace: none" when nothing went out.
- **P5, the caps line** names the pace, or "alternating 1.1 s / 1.5 s by batch".
- **P6, no request without ``--live``:** ``--alternate-pace`` goes with a live run only, and
  any other use is refused before any connection or request.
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
T0 = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)


@pytest.fixture
def gate_fill() -> ModuleType:
    return load_tool("gate_fill")


def outcome(
    gate_fill: ModuleType, pace: float | None, status: int | None, error: str | None = None
) -> Any:
    return gate_fill.Outcome(
        at=T0.isoformat(), kind="name_title", status=status, error=error, pace=pace
    )


# --- P1: the alternation ------------------------------------------------------------------------


def test_the_alternation_is_11_s_then_15_s(gate_fill: ModuleType) -> None:
    assert gate_fill.ALTERNATING_PACES == (1.1, 1.5)


def test_alternating_batches_switch_the_pace_every_batch_from_11_s(gate_fill: ModuleType) -> None:
    paces = [gate_fill.batch_pace(FILL_LIMITS, n, alternate=True) for n in range(1, 7)]

    assert paces == [1.1, 1.5, 1.1, 1.5, 1.1, 1.5]


def test_without_the_option_every_batch_runs_the_limits_pace(gate_fill: ModuleType) -> None:
    assert [gate_fill.batch_pace(FILL_LIMITS, n, alternate=False) for n in (1, 2, 3)] == [1.1] * 3
    slower = replace(FILL_LIMITS, pace_seconds=2.0)
    assert gate_fill.batch_pace(slower, 2, alternate=False) == 2.0


def test_the_live_and_smoke_limits_keep_the_fills_pace(gate_fill: ModuleType) -> None:
    assert gate_fill.fill_limits(FILL_LIMITS, payoff=10, tail=10).pace_seconds == 1.1
    assert gate_fill.smoke_limits(FILL_LIMITS).pace_seconds == 1.1


# --- P2: each outcome's pace --------------------------------------------------------------------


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


def test_the_guard_stamps_each_outcome_with_its_batchs_pace(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    network(monkeypatch, 200, 503, 200)
    later = clock(T0, T0 + timedelta(seconds=1), T0 + timedelta(seconds=2))
    guard = gate_fill.RequestGuard(gate_fill.LIVE_KINDS, now=later, pace=1.1)

    with guard.installed():
        search()
        guard.pace = 1.5
        search()
        guard.pace = 1.1
        search()

    assert [o.record()["pace"] for o in guard.outcomes] == [1.1, 1.5, 1.1]
    assert [o.status for o in guard.outcomes] == [200, 503, 200]


def test_a_guard_given_no_pace_records_none(gate_fill: ModuleType) -> None:
    assert gate_fill.RequestGuard(gate_fill.LIVE_KINDS).pace is None
    assert outcome(gate_fill, None, 200).record()["pace"] is None
    assert list(outcome(gate_fill, 1.5, 200).record())[7] == "pace"  # the eighth


# --- P3: the sums by pace -----------------------------------------------------------------------

# (pace, status, exception class): one run's requests in order, batches of 1.1 s and 1.5 s.
RUN: list[tuple[float, int | None, str | None]] = [
    (1.1, 200, None),  # 0  the run's first: nothing before it
    (1.1, 503, None),  # 1  after an answer: refused
    (1.1, 200, None),  # 2  after a refusal
    (1.1, 200, None),  # 3  after an answer: answered
    (1.5, 429, None),  # 4  a batch's first, after the last batch's answer: refused
    (1.5, 200, None),  # 5  after a refusal
    (1.5, 200, "RemoteProtocolError"),  # 6  after an answer: dropped mid-body, refused
    (1.5, None, "ReadTimeout"),  # 7  after a refusal: refused
    (1.5, 200, None),  # 8  after a refusal
    (1.1, 404, None),  # 9  a batch's first, after an answer: a search's 404, skipped
    (1.1, 301, None),  # 10 after a skip: a redirect's hop, skipped
    (1.1, 200, None),  # 11 the hop's next: not after an answer
    (1.1, 200, None),  # 12 after an answer: answered
    (1.1, 200, None),  # 13 after an answer: answered
]


def run_outcomes(gate_fill: ModuleType) -> list[Any]:
    return [outcome(gate_fill, pace, status, error) for pace, status, error in RUN]


def test_the_sums_by_pace(gate_fill: ModuleType) -> None:
    lines = gate_fill.pace_lines(run_outcomes(gate_fill))

    assert list(lines) == [1.1, 1.5]
    assert lines[1.1] == gate_fill.PaceLine(
        requests=9, answered=6, refused=1, skipped=2, after_answer=5, after_answer_refused=1
    )
    assert lines[1.5] == gate_fill.PaceLine(
        requests=5, answered=2, refused=3, skipped=0, after_answer=2, after_answer_refused=2
    )


def test_the_paces_sums_add_up_to_the_runs(gate_fill: ModuleType) -> None:
    lines = gate_fill.pace_lines(run_outcomes(gate_fill)).values()

    assert sum(line.requests for line in lines) == len(RUN)
    assert sum(line.answered for line in lines) == 8
    assert sum(line.refused for line in lines) == 4
    assert sum(line.skipped for line in lines) == 2


def test_each_paces_d14_lines(gate_fill: ModuleType) -> None:
    lines = gate_fill.pace_lines(run_outcomes(gate_fill))

    assert lines[1.1].d14 == gate_fill.d14(requests=9, refused=1, skipped=2)
    assert lines[1.1].d14.per_answer == pytest.approx(1.5)
    assert lines[1.5].d14.per_answer == pytest.approx(2.5)
    assert lines[1.5].d14.refused_share == pytest.approx(0.6)


def test_no_outcome_has_no_pace_line(gate_fill: ModuleType) -> None:
    assert gate_fill.pace_lines([]) == {}


# --- P4: the report -----------------------------------------------------------------------------


def test_the_report_prints_one_line_a_pace_numbers_only(gate_fill: ModuleType) -> None:
    printed = gate_fill.pace_report(run_outcomes(gate_fill))

    assert printed == [
        "pace 1.1 s: 9 requests, 6 answered, 1 refused, 2 skipped; right after an answer: 5,"
        " of them refused 1 (20%); D14: 1.50 requests an answer (line 1.6), 11% refused"
        " (line 40%)",
        "pace 1.5 s: 5 requests, 2 answered, 3 refused, 0 skipped; right after an answer: 2,"
        " of them refused 2 (100%); D14: 2.50 requests an answer (line 1.6), 60% refused"
        " (line 40%)",
    ]
    assert not any("needs a look" in line or "holds" in line for line in printed)


def test_a_pace_with_no_answer_reads_so(gate_fill: ModuleType) -> None:
    printed = gate_fill.pace_report([outcome(gate_fill, 1.5, 503)])

    assert printed == [
        "pace 1.5 s: 1 request, 0 answered, 1 refused, 0 skipped; right after an answer: 0,"
        " of them refused 0; D14: no answer (line 1.6), 100% refused (line 40%)"
    ]


def test_nothing_sent_reads_none(gate_fill: ModuleType) -> None:
    assert gate_fill.pace_report([]) == ["by pace: none"]


# --- P5: the caps line --------------------------------------------------------------------------

CAPS = (
    "caps: payoff 10, c68 0, c18 0, confirmations 0, work_links 0, tail 10, aliases uncapped;"
    " a batch 100 calls or 110 s, cut-off 5, 1 attempt, a 10 s pause"
)


def test_the_caps_line_names_the_pace(gate_fill: ModuleType) -> None:
    limits = gate_fill.fill_limits(FILL_LIMITS, payoff=10, tail=10)

    assert gate_fill.limits_line(limits, alternate=False) == (
        f"{CAPS}, a 1.1 s pace, 120 minutes a run"
    )


def test_the_caps_line_names_the_alternation(gate_fill: ModuleType) -> None:
    limits = gate_fill.fill_limits(FILL_LIMITS, payoff=10, tail=10)

    assert gate_fill.limits_line(limits, alternate=True) == (
        f"{CAPS}, alternating 1.1 s / 1.5 s by batch, 120 minutes a run"
    )


# --- P6: no request without --live -------------------------------------------------------------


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
def test_the_alternation_goes_with_a_live_run_only(
    gate_fill: ModuleType, process_env: None, nothing_reached: None, mode: str
) -> None:
    with pytest.raises(SystemExit, match="--alternate-pace go with --live only"):
        gate_fill.main(["--dsn", BENCH, mode, "--alternate-pace"])


def test_the_alternation_alone_names_no_mode_and_is_refused(
    gate_fill: ModuleType, process_env: None, nothing_reached: None
) -> None:
    with pytest.raises(SystemExit, match="name one of --live, --smoke or --report"):
        gate_fill.main(["--dsn", BENCH, "--alternate-pace"])


def test_an_alternating_live_run_still_names_its_caps(
    gate_fill: ModuleType, process_env: None, nothing_reached: None
) -> None:
    with pytest.raises(SystemExit, match="--payoff and --tail"):
        gate_fill.main(["--dsn", BENCH, "--live", "--alternate-pace"])
