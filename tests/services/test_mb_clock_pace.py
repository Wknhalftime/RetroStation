"""The machine-wide clock's pace (phase 4.1, D21; AUD-R102, AUD-R104).

D21, "Try 1.5 s": the fill makes at most one request every 1.5 s, while the machine-wide clock
stays at 1.1 s for everyone else. The fill's pace is the same clock at a longer cadence, so a
fill request goes out no sooner than 1.5 s after the last request by any process, the file's
stamp being that request's.

- A turn waits ``CADENCE_S`` (1.1 s) from the clock's last stamp, as AUD-R102 has it.
- Inside ``mb_clock.paced(seconds)`` a turn waits *seconds* from that stamp instead; outside it,
  1.1 s again. The pace is gone however the block ends, a raise included.
- ``mb_clock.pace()`` is the cadence a turn taken now waits.
- A cadence passed to ``wait_turn`` beats the pace, so its explicit callers are unchanged.
- A pace set in one thread leaves every other thread's turns at 1.1 s.
- A stamp in the future is waited out for at most one pace.

The clock here is a file of the test's own, never the machine's (the dev worker shares that
one), and the clock module's ``time`` is a fake: ``time()`` reads a set instant and ``sleep()``
records what it was asked, so no test sleeps.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from backend.services import mb_clock

STAMP = 1_765_000_000.0  # the last request's stamp: another process's


@dataclass
class FakeTime:
    """The clock module's ``time``: a set instant, and the sleeps it was asked for."""

    now: float = STAMP
    slept: list[float] = field(default_factory=list)

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)


@pytest.fixture
def fake_time(monkeypatch: pytest.MonkeyPatch) -> FakeTime:
    fake = FakeTime()
    monkeypatch.setattr(mb_clock, "time", fake)
    return fake


@pytest.fixture
def clock(tmp_path: Path) -> Path:
    """A clock file of the test's own, stamped by another process's request at STAMP."""
    path = tmp_path / "retrostation-musicbrainz.clock"
    path.touch()
    os.utime(path, (STAMP, STAMP))
    return path


def stamped(clock: Path, at: float) -> None:
    os.utime(clock, (at, at))


def test_the_machine_wide_clock_stays_at_11_s() -> None:
    assert mb_clock.CADENCE_S == 1.1
    assert mb_clock.pace() == 1.1


def test_a_turn_waits_11_s_from_the_last_stamp(clock: Path, fake_time: FakeTime) -> None:
    fake_time.now = STAMP + 0.4

    mb_clock.wait_turn(clock)

    assert fake_time.slept == [pytest.approx(0.7)]


def test_a_turn_under_a_pace_waits_that_pace_from_another_callers_stamp(
    clock: Path, fake_time: FakeTime
) -> None:
    """D21: the fill's request goes out no sooner than 1.5 s after the last request by any
    process."""
    fake_time.now = STAMP + 0.4

    with mb_clock.paced(1.5):
        assert mb_clock.pace() == 1.5
        mb_clock.wait_turn(clock)

    assert fake_time.slept == [pytest.approx(1.1)]


def test_a_turn_after_the_paced_block_waits_11_s_again(clock: Path, fake_time: FakeTime) -> None:
    with mb_clock.paced(1.5):
        fake_time.now = STAMP
        mb_clock.wait_turn(clock)
    stamped(clock, STAMP + 1.5)
    fake_time.now = STAMP + 1.5

    mb_clock.wait_turn(clock)

    assert fake_time.slept == [pytest.approx(1.5), pytest.approx(1.1)]
    assert mb_clock.pace() == 1.1


def test_the_pace_is_gone_after_a_block_that_raises(clock: Path, fake_time: FakeTime) -> None:
    with pytest.raises(RuntimeError), mb_clock.paced(1.5):
        mb_clock.wait_turn(clock)
        raise RuntimeError("the request failed")

    assert mb_clock.pace() == 1.1
    stamped(clock, STAMP)
    mb_clock.wait_turn(clock)
    assert fake_time.slept == [pytest.approx(1.5), pytest.approx(1.1)]


def test_a_cadence_passed_to_the_turn_beats_the_pace(clock: Path, fake_time: FakeTime) -> None:
    """``test_mb_clock.py``'s explicit cadences keep their meaning under any pace."""
    with mb_clock.paced(1.5):
        mb_clock.wait_turn(clock, cadence_s=0.3)

    assert fake_time.slept == [pytest.approx(0.3)]


def test_a_pace_in_one_thread_leaves_another_threads_turns_at_11_s(
    clock: Path, fake_time: FakeTime
) -> None:
    """AUD-R102 for everyone else: the API's threads and the worker's other callers keep 1.1 s
    while the fill's turn is paced."""
    inside, done = threading.Event(), threading.Event()
    seen: list[float] = []

    def fill() -> None:
        with mb_clock.paced(1.5):
            inside.set()
            done.wait(timeout=10)

    def other() -> None:
        seen.append(mb_clock.pace())
        mb_clock.wait_turn(clock)

    filling = threading.Thread(target=fill)
    filling.start()
    assert inside.wait(timeout=10)
    caller = threading.Thread(target=other)
    caller.start()
    caller.join(timeout=10)
    done.set()
    filling.join(timeout=10)

    assert seen == [1.1]
    assert fake_time.slept == [pytest.approx(1.1)]


def test_a_stamp_in_the_future_is_waited_out_for_at_most_one_pace(
    clock: Path, fake_time: FakeTime
) -> None:
    stamped(clock, STAMP + 3_600)

    with mb_clock.paced(1.5):
        mb_clock.wait_turn(clock)

    assert fake_time.slept == [pytest.approx(1.5)]
