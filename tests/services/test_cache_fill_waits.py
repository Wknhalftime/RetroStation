"""The fill's adaptive waits (MusicBrainz cache fill, phase 4.1 D26; AUD-R106; amends AUD-R093
(2) and AUD-R094 (3)).

Run 6 (2026-12-12) found a retry 2 s after a refusal refused 85% of the time and D10's fixed 10 s
pause about half the time, and Lance ruled "Build adaptive waits first". So a batch's limits may
make the wait after a failed call grow with the run's failed calls in a row:

- **The rule:** ``FillLimits.pause_after(n)``, *n* the run's failed calls in a row counting the
  one just failed (``in_a_row``, carried from batch to batch), is ``pause_seconds`` (10 s) every
  time (D10, ``FILL_LIMITS`` until run 7 is read), or, with ``pause_grows``,
  ``pause_seconds`` x 2^(n-1): 10, 20, 40 s, then 80 s, the last before the cut-off of 5. An
  answer resets *n*, so the next wait is 10 s again. Never below ``pause_seconds``.
- **Computed once:** the wait the fill sleeps is the wait ``request_follows`` reads, so a grown
  wait the run's 120 minutes end inside ends the batch and the run at the refusal (D18, D19):
  the run can end up to 80 s before its 120 minutes.
- **The batch's 110 s:** a wait sleeps in the worker when a call follows in the batch and the
  wait ends before 110 s (strictly, as the pause does today). D10's 10 s that doesn't fit still
  spans the batch's end in place (AUD-R094 (3), unchanged). A longer one ends the batch at the
  refusal: the run is handed on with ``not_before``, the wait's end on the wall clock, and the
  next batch waits out whatever is left of it before its first request, inside its own 110 s.
- **Whose wait:** the batch whose call was refused picks the wait, by its own rule and the run's
  failed calls in a row; the next batch waits out what is left, whatever its own rule.

``run_batch`` is driven with fake ports at the real limits (100 calls, 110 s, 10 s, 120 minutes,
cut-off 5): time moves only while MusicBrainz answers a call (``seconds_per_call``) and while the
fill sleeps, and the wall clock follows the batch's clock from the moment the first batch starts,
so between batches no time passes. Each refusal is a 503, as all of run 6's were.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from backend.domain.cache_fill import FillRun
from backend.domain.enums import FillTier
from backend.services.cache_fill_constants import FILL_LIMITS, FillLimits
from backend.services.cache_fill_service import (
    BatchOutcome,
    BatchPorts,
    NameTitleCall,
    run_batch,
)
from tests.fakes.mb_client import FakeMbClient

T0 = datetime(2026, 12, 13, 20, 0, tzinfo=UTC)
REFUSED = "503"


def growing(**changes: Any) -> FillLimits:
    """``FILL_LIMITS`` with the wait growing, and *changes*: built in each test, so the module
    collects before ``pause_grows`` exists."""
    return replace(FILL_LIMITS, pause_grows=True, **changes)


@dataclass
class MusicBrainz:
    """The scripted server: each name + title search takes ``seconds_per_call`` and is answered,
    or refused with a 503 where the script says so. It keeps the time: the batches' clock and,
    from ``wall_at_start``, the wall clock."""

    seconds_per_call: float
    script: list[str | None] = field(default_factory=list)
    wall_at_start: datetime = T0
    clock: float = 0.0
    titles: list[str] = field(default_factory=list)
    sleeps: list[tuple[int, float]] = field(default_factory=list)  # (requests before, seconds)
    asked_at: list[float] = field(default_factory=list)  # each request's second, on the clock

    def now(self) -> datetime:
        return self.wall_at_start + timedelta(seconds=self.clock)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append((len(self.titles), seconds))
        self.clock += seconds

    def ask(self, title: str) -> dict[str, Any]:
        self.titles.append(title)
        self.asked_at.append(self.clock)
        self.clock += self.seconds_per_call
        answer = self.script.pop(0) if self.script else None
        if answer == REFUSED:
            request = httpx.Request("GET", "https://musicbrainz.org/ws/2/recording")
            response = httpx.Response(503, request=request)
            raise httpx.HTTPStatusError(
                "503 Service Unavailable", request=request, response=response
            )
        return {"count": 0, "title_only": False, "recordings": []}


class Client(FakeMbClient):
    """The fill's one-attempt client, answering through the scripted server."""

    def __init__(self, server: MusicBrainz) -> None:
        super().__init__()
        self.server = server

    def search_recordings_by_name_title(
        self, name_words: Sequence[str], title: str
    ) -> dict[str, Any]:
        return self.server.ask(title)


def plan(count: int) -> list[NameTitleCall]:
    """*count* payoff searches, "Song 1" first."""
    return [
        NameTitleCall(FillTier.PAYOFF, (f"act{n}",), f"Song {n}", frozenset({f"act{n}"}))
        for n in range(1, count + 1)
    ]


def songs(count: int) -> list[str]:
    return [f"Song {n}" for n in range(1, count + 1)]


def ports(server: MusicBrainz) -> BatchPorts:
    return BatchPorts(
        client=Client(server),
        commit=lambda: None,
        clock=lambda: server.clock,
        report=lambda _row: None,
        sleep=server.sleep,
        now=server.now,
        requests=lambda: len(server.titles),
    )


def batch(
    server: MusicBrainz,
    calls: Sequence[NameTitleCall],
    limits: FillLimits = FILL_LIMITS,
    run: FillRun | None = None,
) -> BatchOutcome:
    """One batch of a run that started at the server's wall clock (or of *run*)."""
    started = FillRun.start(server.wall_at_start) if run is None else run
    return run_batch(calls, started, limits, ports(server))


def run_on(
    server: MusicBrainz,
    calls: Sequence[NameTitleCall],
    limits: Sequence[FillLimits] = (FILL_LIMITS,),
) -> list[BatchOutcome]:
    """The run, each batch handed on starting at once with the calls not yet asked, batch *k* on
    ``limits[k % len(limits)]``; every batch's outcome, in turn."""
    run = FillRun.start(server.wall_at_start)
    outcomes: list[BatchOutcome] = []
    while True:
        left = [call for call in calls if call.title not in server.titles]
        outcome = run_batch(left, run, limits[len(outcomes) % len(limits)], ports(server))
        outcomes.append(outcome)
        if outcome.next_run is None:
            return outcomes
        assert len(outcomes) < 20, "the run never ended"
        run = outcome.next_run


# --- the rule -----------------------------------------------------------------------------------


def test_the_fills_own_limits_keep_d10s_fixed_10_s_until_run_7_is_read() -> None:
    """Growing is on trial (run 7 alternates it by batch): ``FILL_LIMITS`` waits 10 s after every
    failed call, as D10 set it, and so does a FillLimits built without the new field."""
    assert FILL_LIMITS.pause_grows is False
    assert FILL_LIMITS.pause_seconds == 10.0
    assert [FILL_LIMITS.pause_after(n) for n in range(1, 6)] == [10.0] * 5
    built = FillLimits(batch_calls=100, batch_seconds=110.0, cutoff=5, caps={})
    assert built.pause_grows is False


@pytest.mark.parametrize(("in_a_row", "seconds"), [(1, 10.0), (2, 20.0), (3, 40.0), (4, 80.0)])
def test_a_growing_wait_doubles_with_each_failed_call_in_a_row(
    in_a_row: int, seconds: float
) -> None:
    assert growing().pause_after(in_a_row) == seconds


@pytest.mark.parametrize("in_a_row", [0, -1])
def test_a_wait_is_never_below_the_pause(in_a_row: int) -> None:
    """No failed call in a row reads as the first: never below ``pause_seconds``, either rule."""
    assert growing().pause_after(in_a_row) == 10.0
    assert FILL_LIMITS.pause_after(in_a_row) == 10.0


def test_the_steps_follow_the_pause_and_the_cut_off() -> None:
    """The rule is ``pause_seconds`` x 2^(n-1), whatever the pause; the cut-off decides the last
    step taken (5 failed calls end the run, so 80 s at 10 s)."""
    half = growing(pause_seconds=5.0)

    assert [half.pause_after(n) for n in range(1, 5)] == [5.0, 10.0, 20.0, 40.0]


# --- the waits a run takes ----------------------------------------------------------------------


def test_growing_waits_10_20_40_then_hands_the_80_s_on_and_the_cut_off_ends_the_run() -> None:
    """Five refusals in a row, a second a call: 10, 20 and 40 s fit the batch and are slept; the
    fourth refusal's 80 s would end past the batch's 110 s (74 + 80), so the batch ends there and
    hands the run on with ``not_before`` 80 s after the refusal; the next batch waits out the 80 s
    before its first request, which is refused, the fifth in a row: the cut-off ends the run."""
    server = MusicBrainz(seconds_per_call=1.0, script=[REFUSED] * 5)

    first, last = run_on(server, plan(8), [growing()])

    assert server.sleeps == [(1, 10.0), (2, 20.0), (3, 40.0), (4, 80.0)]
    assert server.asked_at == [0.0, 11.0, 32.0, 73.0, 154.0]
    assert first.next_run is not None
    assert first.next_run.not_before == T0 + timedelta(seconds=154)
    assert (first.progress["ended"], first.progress["next_batch"]) == (None, True)
    assert last.progress["ended"] == "cut_off"
    assert last.next_run is None


def test_fixed_waits_10_s_after_each_of_the_same_refusals_in_one_batch() -> None:
    """D10, unchanged: the same five refusals, 10 s after each but the cut-off's fifth."""
    server = MusicBrainz(seconds_per_call=1.0, script=[REFUSED] * 5)

    [only] = run_on(server, plan(8))

    assert server.sleeps == [(n, 10.0) for n in (1, 2, 3, 4)]
    assert server.asked_at == [0.0, 11.0, 22.0, 33.0, 44.0]
    assert only.progress["ended"] == "cut_off"


def test_an_answer_sets_the_wait_back_to_10_s() -> None:
    server = MusicBrainz(seconds_per_call=1.0, script=[REFUSED, REFUSED, None, REFUSED, None])

    batch(server, plan(5), growing())

    assert server.sleeps == [(1, 10.0), (2, 20.0), (4, 10.0)]
    assert server.titles == songs(5)


def test_a_permanent_error_neither_waits_nor_grows_the_next_wait() -> None:
    """M5: a 4xx other than 429 is no refusal: no wait, and the failed calls in a row stand."""

    class Skipping(MusicBrainz):
        def ask(self, title: str) -> dict[str, Any]:
            if title == "Song 2":
                self.titles.append(title)
                self.asked_at.append(self.clock)
                self.clock += self.seconds_per_call
                request = httpx.Request("GET", "https://musicbrainz.org/ws/2/recording")
                response = httpx.Response(400, request=request)
                raise httpx.HTTPStatusError("400 Bad Request", request=request, response=response)
            return super().ask(title)

    server = Skipping(seconds_per_call=1.0, script=[REFUSED, REFUSED])

    batch(server, plan(4), growing())

    assert server.sleeps == [(1, 10.0), (3, 20.0)]


# --- computed once: the run's 120 minutes ------------------------------------------------------


@pytest.mark.parametrize(
    ("rule", "sleeps", "ended", "goes_on"),
    [
        ("growing", [(2, 10.0)], "time", False),
        ("fixed", [(2, 10.0), (3, 10.0)], None, True),
    ],
    ids=["growing", "fixed"],
)
def test_the_wait_request_follows_reads_is_the_wait_slept(
    rule: str,
    sleeps: list[tuple[int, float]],
    ended: str | None,
    goes_on: bool,
) -> None:
    """D18, D19 with the grown wait. 34 s a call: an answer, then a refusal at 68 s (10 s, slept
    in the batch), then the second in a row at 112 s, 119:45 into the run, past the batch's
    110 s. Growing, its 20 s would end at 120:05, so no request follows: no wait, and the run
    ends ``time`` with work left, 15 s before its 120 minutes. Under D10 its 10 s ends at
    119:55, so the fill waits it out in place (AUD-R094 (3)) and the run hands on a batch."""
    server = MusicBrainz(
        seconds_per_call=34.0,
        script=[None, REFUSED, REFUSED],
        wall_at_start=T0 + timedelta(minutes=119, seconds=45) - timedelta(seconds=112),
    )

    limits = growing() if rule == "growing" else FILL_LIMITS
    outcome = batch(server, plan(6), limits, FillRun.start(T0))

    assert server.sleeps == sleeps
    assert server.titles == songs(3)
    assert outcome.progress["ended"] == ended
    assert outcome.progress["next_batch"] is goes_on
    assert (outcome.next_run is not None) is goes_on


def test_a_grown_wait_ends_a_run_up_to_80_s_before_its_120_minutes() -> None:
    """The fourth refusal in a row lands 118:41 into the run; its 80 s would end at 120:01, so the
    run ends there, 79 s early, its last row "payoff, stopped (2 hours up)"."""
    server = MusicBrainz(
        seconds_per_call=1.0,
        script=[REFUSED] * 4,
        wall_at_start=T0 + timedelta(minutes=118, seconds=41) - timedelta(seconds=74),
    )

    outcome = batch(server, plan(8), growing(), FillRun.start(T0))

    assert server.sleeps == [(1, 10.0), (2, 20.0), (3, 40.0)]
    assert outcome.next_run is None
    assert outcome.progress["ended"] == "time"
    assert outcome.progress["detail"] == "payoff, stopped (2 hours up)"


# --- the batch's 110 s --------------------------------------------------------------------------


def test_a_grown_wait_past_the_batchs_110_s_ends_the_batch_and_hands_its_end_on() -> None:
    """34 s a call: the second call is refused at 68 s and its 10 s fits; the third, refused at
    112 s, waits 20 s, which doesn't fit, so nothing sleeps in the worker: the batch ends and the
    run goes on, ``not_before`` 20 s after the refusal."""
    server = MusicBrainz(seconds_per_call=34.0, script=[None, REFUSED, REFUSED])

    outcome = batch(server, plan(6), growing())

    assert server.titles == songs(3)
    assert server.sleeps == [(2, 10.0)]
    assert outcome.next_run is not None
    assert outcome.next_run.not_before == T0 + timedelta(seconds=132)
    assert (outcome.progress["ended"], outcome.progress["next_batch"]) == (None, True)


def test_d10s_10_s_still_spans_the_batchs_end_in_place() -> None:
    """AUD-R094 (3), unchanged under either rule: the first refusal in a row, at 102 s, waits its
    10 s in the worker past the 110 s, and hands on no ``not_before``."""
    server = MusicBrainz(seconds_per_call=34.0, script=[None, None, REFUSED])

    outcome = batch(server, plan(6), growing())

    assert server.sleeps == [(3, 10.0)]
    assert outcome.next_run is not None
    assert outcome.next_run.not_before is None


def test_a_wait_that_would_end_at_the_batchs_110_s_does_not_fit_it() -> None:
    """Strictly before 110 s, as the pause is read today: six answers (10 s a call), a refusal at
    70 s (its 10 s fits: 80 s), then one at 90 s, whose 20 s would end at 110 s: handed on."""
    server = MusicBrainz(seconds_per_call=10.0, script=[None] * 6 + [REFUSED, REFUSED])

    outcome = batch(server, plan(12), growing())

    assert server.sleeps == [(7, 10.0)]
    assert server.titles == songs(8)
    assert outcome.next_run is not None
    assert outcome.next_run.not_before == T0 + timedelta(seconds=110)


def test_the_last_call_of_a_batch_hands_a_grown_wait_on() -> None:
    """A batch of 2 calls: the second, its last, is refused second in a row; a call follows only
    in the next batch, so its 20 s is handed on, not slept."""
    server = MusicBrainz(seconds_per_call=1.0, script=[REFUSED, REFUSED])

    outcome = batch(server, plan(4), growing(batch_calls=2))

    assert server.sleeps == [(1, 10.0)]
    assert outcome.next_run is not None
    assert outcome.next_run.not_before == T0 + timedelta(seconds=32)


# --- the next batch -----------------------------------------------------------------------------


def test_a_batch_makes_no_request_before_the_runs_not_before() -> None:
    """The run's ``not_before`` is 30 s after the batch starts: it waits 30 s first, and that wait
    counts inside its 110 s (40 s a call: two calls, where three fit without it)."""
    waiting = MusicBrainz(seconds_per_call=40.0)
    run = replace(FillRun.start(T0), not_before=T0 + timedelta(seconds=30))

    batch(waiting, plan(6), FILL_LIMITS, run)

    assert waiting.sleeps == [(0, 30.0)]
    assert waiting.asked_at == [30.0, 70.0]

    free = MusicBrainz(seconds_per_call=40.0)
    batch(free, plan(6), FILL_LIMITS, FillRun.start(T0))
    assert free.sleeps == []
    assert free.asked_at == [0.0, 40.0, 80.0]


@pytest.mark.parametrize("ago", [timedelta(0), timedelta(seconds=5)])
def test_a_not_before_already_past_waits_for_nothing(ago: timedelta) -> None:
    server = MusicBrainz(seconds_per_call=1.0)
    run = replace(FillRun.start(T0), not_before=T0 - ago)

    batch(server, plan(2), FILL_LIMITS, run)

    assert server.sleeps == []
    assert server.asked_at == [0.0, 1.0]


def test_a_run_handed_on_after_an_answer_carries_no_not_before() -> None:
    """The wait is the batch's that chose it: once waited out, the run hands on none."""
    server = MusicBrainz(seconds_per_call=1.0)
    run = replace(FillRun.start(T0), not_before=T0 + timedelta(seconds=3))

    outcome = batch(server, plan(4), replace(FILL_LIMITS, batch_calls=2), run)

    assert outcome.next_run is not None
    assert outcome.next_run.not_before is None


# --- whose wait, across a batch's end ----------------------------------------------------------


def test_the_refused_batch_picks_the_wait_and_the_next_waits_it_out_whatever_its_rule() -> None:
    """Three calls a batch, growing then fixed: the first batch's third refusal in a row, its last
    call, picks 40 s and hands it on; the fixed batch waits out the 40 s before its first request,
    which is refused, the fourth in a row, and waits its own 10 s."""
    server = MusicBrainz(seconds_per_call=1.0, script=[REFUSED] * 4)

    outcomes = run_on(
        server, plan(6), [growing(batch_calls=3), replace(FILL_LIMITS, batch_calls=3)]
    )

    assert server.sleeps == [(1, 10.0), (2, 20.0), (3, 40.0), (4, 10.0)]
    assert server.asked_at == [0.0, 11.0, 32.0, 73.0, 84.0, 85.0]
    assert outcomes[-1].progress["ended"] == "done"


def test_the_failed_calls_in_a_row_carry_into_a_growing_batch() -> None:
    """Fixed then growing: the fixed batch's three refusals wait 10 s each (the third's spans its
    end in place, AUD-R094); the growing batch's first call is the fourth refusal in a row, so it
    waits 80 s, which fits that batch."""
    server = MusicBrainz(seconds_per_call=1.0, script=[REFUSED] * 4)

    run_on(server, plan(6), [replace(FILL_LIMITS, batch_calls=3), growing(batch_calls=3)])

    assert server.sleeps == [(1, 10.0), (2, 10.0), (3, 10.0), (4, 80.0)]
    assert server.asked_at == [0.0, 11.0, 22.0, 33.0, 114.0, 115.0]
