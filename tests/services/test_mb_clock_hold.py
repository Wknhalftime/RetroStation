"""The machine-wide hold: MusicBrainz's Retry-After obeyed by every caller on the machine
(AUD-R105; AUD-R102's one clock, AUD-R104's pacing).

Lance, 2026-12-07: "if it says wait a day or 30 seconds or whatever, I want to obey that ...
I don't really care about timeliness at this point."

- **The hold** is a file beside the clock (``hold_path``: the clock's name, suffix ``.hold``)
  holding the time MusicBrainz asked us to wait until, in ISO form, UTC. ``hold(until)`` records
  it, rounded up to the whole second, and only ever extends it: a shorter or past time leaves
  the longer hold as it is. ``held()`` is the hold in force, with the seconds left, or None when
  there is none, it has passed, or the file can't be read (deleting the file clears a hold).
- **No ceiling:** a hold of two days is kept and reported as two days. The calendar's last
  second, 9999-12-31 23:59:59 UTC, is the latest a hold can be (``until_of`` holds a delay past
  the calendar's end there): it is recorded, read back and refused like any other, and rounding
  up never carries a hold past it.
- **A turn** (``wait_turn``) waits the longer of the cadence and the hold, never less than
  either. ``HOLD_LIMIT_S`` (110 s, a fill batch's seconds) is the most a turn waits a hold out:
  a hold with more time left than that raises ``MusicBrainzHoldError`` naming the time, sleeps
  nothing and stamps nothing. The limit is read against the time left, not the header's value.
- **The lock:** a turn never sleeps out a hold longer than one cadence under the clock's lock,
  so a caller that is waiting a hold out never holds up another's check of it.
- **The stamp** is the clock module's own ``time.time()``, so a test's fake time governs both
  the wait and the stamp.

The clock here is a file of the test's own; the clock module's ``time`` is a fake whose
``sleep`` moves its ``time`` on, so no test sleeps.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from filelock import FileLock, Timeout

from backend.domain.system import MusicBrainzHoldError, SystemDomainError
from backend.services import mb_clock

EPOCH = datetime(2026, 12, 8, 14, 0, tzinfo=UTC)
T0 = EPOCH.timestamp()
LAST_SECOND = datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)


@dataclass
class FakeTime:
    """The clock module's ``time``: now, moved on by each sleep, and the sleeps asked for."""

    now: float = T0
    slept: list[float] = field(default_factory=list)
    during: list[Callable[[], None]] = field(default_factory=list)  # run inside each sleep

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 6))
        for call in self.during:
            call()
        self.now += seconds


@pytest.fixture
def fake_time(monkeypatch: pytest.MonkeyPatch) -> FakeTime:
    fake = FakeTime()
    monkeypatch.setattr(mb_clock, "time", fake)
    return fake


@pytest.fixture
def clock(tmp_path: Path) -> Path:
    """A clock file of the test's own, last stamped at EPOCH."""
    path = tmp_path / "retrostation-musicbrainz.clock"
    path.touch()
    os.utime(path, (T0, T0))
    return path


def at(seconds: float) -> datetime:
    return EPOCH + timedelta(seconds=seconds)


# --- the constants ------------------------------------------------------------------------------


def test_the_limit_is_a_batchs_110_s_and_the_cadence_stays() -> None:
    assert mb_clock.HOLD_LIMIT_S == 110.0
    assert mb_clock.CADENCE_S == 1.1


def test_the_hold_error_is_a_system_error_naming_the_time() -> None:
    error = MusicBrainzHoldError(datetime(2026, 12, 9, 14, 5, tzinfo=UTC))

    assert isinstance(error, SystemDomainError)
    assert error.until == datetime(2026, 12, 9, 14, 5, tzinfo=UTC)
    assert str(error) == "MusicBrainz asked us to wait until 2026-12-09 14:05:00 UTC"


def test_the_hold_errors_time_is_shown_in_utc() -> None:
    plus_one = datetime(2026, 12, 9, 15, 5, tzinfo=UTC).astimezone(timezone(timedelta(hours=1)))

    assert str(MusicBrainzHoldError(plus_one)).endswith("until 2026-12-09 15:05:00 UTC")


# --- the hold file ------------------------------------------------------------------------------


def test_the_hold_lives_beside_the_clock(clock: Path) -> None:
    assert mb_clock.hold_path(clock) == clock.with_suffix(".hold")
    assert mb_clock.hold_path() == mb_clock.CLOCK_PATH.with_suffix(".hold")


def test_no_file_is_no_hold(clock: Path, fake_time: FakeTime) -> None:
    assert mb_clock.held(clock) is None


def test_a_hold_is_recorded_and_read_back(clock: Path, fake_time: FakeTime) -> None:
    in_force = mb_clock.hold(at(30), clock)

    assert in_force == mb_clock.Hold(until=at(30), left_s=30.0)
    assert mb_clock.held(clock) == mb_clock.Hold(until=at(30), left_s=30.0)
    text = mb_clock.hold_path(clock).read_text(encoding="utf-8").strip()
    assert datetime.fromisoformat(text) == at(30)


def test_the_time_left_falls_as_time_passes(clock: Path, fake_time: FakeTime) -> None:
    mb_clock.hold(at(30), clock)
    fake_time.now = T0 + 20

    held = mb_clock.held(clock)

    assert held is not None and held.left_s == pytest.approx(10.0)


def test_a_hold_is_rounded_up_to_the_whole_second(clock: Path, fake_time: FakeTime) -> None:
    mb_clock.hold(at(30.25), clock)

    held = mb_clock.held(clock)
    assert held is not None and held.until == at(31)


def test_a_hold_only_ever_extends(clock: Path, fake_time: FakeTime) -> None:
    mb_clock.hold(at(60), clock)

    in_force = mb_clock.hold(at(5), clock)

    assert in_force is not None and in_force.until == at(60)
    held = mb_clock.held(clock)
    assert held is not None and held.until == at(60)
    later = mb_clock.hold(at(90), clock)
    assert later is not None and later.until == at(90)


def test_a_past_time_records_nothing(clock: Path, fake_time: FakeTime) -> None:
    assert mb_clock.hold(at(-1), clock) is None
    assert mb_clock.hold(at(0), clock) is None
    assert mb_clock.held(clock) is None


def test_a_hold_that_has_passed_is_no_hold(clock: Path, fake_time: FakeTime) -> None:
    mb_clock.hold(at(30), clock)
    fake_time.now = T0 + 30

    assert mb_clock.held(clock) is None


def test_there_is_no_ceiling(clock: Path, fake_time: FakeTime) -> None:
    two_days = 2 * 86_400.0

    mb_clock.hold(at(two_days), clock)

    held = mb_clock.held(clock)
    assert held == mb_clock.Hold(until=at(two_days), left_s=two_days)
    assert held is not None and held.too_long


def test_the_calendars_last_second_is_held_and_read_back(clock: Path, fake_time: FakeTime) -> None:
    left = (LAST_SECOND - EPOCH).total_seconds()

    in_force = mb_clock.hold(LAST_SECOND, clock)

    assert in_force == mb_clock.Hold(until=LAST_SECOND, left_s=pytest.approx(left))
    assert mb_clock.held(clock) == mb_clock.Hold(until=LAST_SECOND, left_s=pytest.approx(left))
    again = mb_clock.hold(LAST_SECOND, clock)
    assert again is not None and again.until == LAST_SECOND


def test_rounding_up_never_carries_a_hold_past_the_calendars_end(
    clock: Path, fake_time: FakeTime
) -> None:
    in_force = mb_clock.hold(datetime(9999, 12, 31, 23, 59, 59, 500_000, tzinfo=UTC), clock)

    assert in_force is not None and in_force.until == LAST_SECOND
    held = mb_clock.held(clock)
    assert held is not None and held.until == LAST_SECOND


@pytest.mark.parametrize(
    ("left", "too_long"),
    [(1.0, False), (109.0, False), (110.0, False), (111.0, True), (86_400.0, True)],
)
def test_too_long_is_more_time_left_than_the_limit(left: float, too_long: bool) -> None:
    assert mb_clock.Hold(until=at(left), left_s=left).too_long is too_long


@pytest.mark.parametrize("text", ["garbage", "", "2026-13-45T99:00:00+00:00"])
def test_an_unreadable_hold_file_is_no_hold(clock: Path, fake_time: FakeTime, text: str) -> None:
    mb_clock.hold_path(clock).write_text(text, encoding="utf-8")

    assert mb_clock.held(clock) is None
    in_force = mb_clock.hold(at(30), clock)
    assert in_force is not None and in_force.until == at(30)


def test_deleting_the_file_clears_the_hold(clock: Path, fake_time: FakeTime) -> None:
    mb_clock.hold(at(86_400), clock)

    mb_clock.hold_path(clock).unlink()

    assert mb_clock.held(clock) is None


def test_the_hold_reads_the_machine_wide_clock_by_default(fake_time: FakeTime) -> None:
    """Called with no clock, as the client calls it: the module's ``CLOCK_PATH`` at call time
    (a file of the test's own here, ``tests/conftest.py``)."""
    mb_clock.hold(at(30))

    assert mb_clock.hold_path().exists()
    assert mb_clock.held() == mb_clock.Hold(until=at(30), left_s=30.0)


# --- a turn under a hold ------------------------------------------------------------------------


def test_no_hold_leaves_the_turn_as_it_was(clock: Path, fake_time: FakeTime) -> None:
    fake_time.now = T0 + 0.4

    mb_clock.wait_turn(clock)

    assert fake_time.slept == [pytest.approx(0.7)]


def test_a_hold_shorter_than_the_cadence_waits_the_cadence(
    clock: Path, fake_time: FakeTime
) -> None:
    """Retry-After 1 changes nothing here: our 1.1 s stands as the minimum."""
    mb_clock.hold(at(1), clock)

    mb_clock.wait_turn(clock)

    assert sum(fake_time.slept) == pytest.approx(1.1)
    assert fake_time.now == pytest.approx(T0 + 1.1)


def test_a_hold_longer_than_the_cadence_is_waited_out(clock: Path, fake_time: FakeTime) -> None:
    mb_clock.hold(at(30), clock)

    mb_clock.wait_turn(clock)

    assert fake_time.now == pytest.approx(T0 + 30)
    assert clock.stat().st_mtime == pytest.approx(T0 + 30, abs=1e-3)


def test_a_hold_at_the_limit_is_waited_out(clock: Path, fake_time: FakeTime) -> None:
    mb_clock.hold(at(110), clock)

    mb_clock.wait_turn(clock)

    assert fake_time.now == pytest.approx(T0 + 110)


def test_a_paced_turn_waits_the_longer_of_its_pace_and_the_hold(
    clock: Path, fake_time: FakeTime
) -> None:
    mb_clock.hold(at(1.5), clock)  # 2 s, rounded up

    with mb_clock.paced(2.5):
        mb_clock.wait_turn(clock)

    assert fake_time.now == pytest.approx(T0 + 2.5)


def test_a_hold_over_the_limit_raises_naming_the_time(clock: Path, fake_time: FakeTime) -> None:
    mb_clock.hold(at(111), clock)

    with pytest.raises(MusicBrainzHoldError) as raised:
        mb_clock.wait_turn(clock)

    assert raised.value.until == at(111)
    assert fake_time.slept == []
    assert clock.stat().st_mtime == pytest.approx(T0, abs=1e-3)  # no turn was taken


def test_the_limit_reads_the_time_left(clock: Path, fake_time: FakeTime) -> None:
    """A hold of 200 s, met 100 s later, has 100 s left: waited out, not refused."""
    mb_clock.hold(at(200), clock)
    fake_time.now = T0 + 100

    mb_clock.wait_turn(clock)

    assert fake_time.now == pytest.approx(T0 + 200)


def test_a_hold_of_a_day_raises_at_every_turn(clock: Path, fake_time: FakeTime) -> None:
    mb_clock.hold(at(86_400), clock)

    for _ in range(3):
        with pytest.raises(MusicBrainzHoldError):
            mb_clock.wait_turn(clock)

    assert fake_time.slept == []


def test_a_hold_to_the_calendars_last_second_raises_naming_it(
    clock: Path, fake_time: FakeTime
) -> None:
    mb_clock.hold(LAST_SECOND, clock)

    with pytest.raises(MusicBrainzHoldError) as raised:
        mb_clock.wait_turn(clock)

    assert raised.value.until == LAST_SECOND
    assert str(raised.value) == "MusicBrainz asked us to wait until 9999-12-31 23:59:59 UTC"
    assert fake_time.slept == []


def test_a_hold_after_its_time_is_no_hold(clock: Path, fake_time: FakeTime) -> None:
    mb_clock.hold(at(86_400), clock)
    fake_time.now = T0 + 86_400 + 5

    mb_clock.wait_turn(clock)

    assert fake_time.slept == [pytest.approx(0.0)]


def test_an_unreadable_hold_file_leaves_the_turn_as_it_was(
    clock: Path, fake_time: FakeTime
) -> None:
    mb_clock.hold_path(clock).write_text("garbage", encoding="utf-8")
    fake_time.now = T0 + 0.4

    mb_clock.wait_turn(clock)

    assert fake_time.slept == [pytest.approx(0.7)]


def test_a_hold_is_not_waited_out_under_the_lock(clock: Path, fake_time: FakeTime) -> None:
    """While one caller waits out a 50 s hold, another can take the clock's lock."""
    taken: list[bool] = []

    def try_the_lock() -> None:
        lock = FileLock(clock.with_suffix(".lock"), timeout=0)
        try:
            with lock:
                taken.append(True)
        except Timeout:
            taken.append(False)

    mb_clock.hold(at(50), clock)
    fake_time.during.append(try_the_lock)

    mb_clock.wait_turn(clock)

    assert taken and taken[0] is True


def test_the_turn_stamps_the_clock_with_the_modules_time(clock: Path, fake_time: FakeTime) -> None:
    fake_time.now = T0 + 5

    mb_clock.wait_turn(clock)

    assert clock.stat().st_mtime == pytest.approx(T0 + 5, abs=1e-3)


def test_the_turn_reads_the_machine_wide_clock_at_call_time(fake_time: FakeTime) -> None:
    """With no clock given, the turn uses ``CLOCK_PATH`` as it is when called, so a hold
    recorded there (as the client records one) holds the turn."""
    mb_clock.hold(at(86_400))

    with pytest.raises(MusicBrainzHoldError):
        mb_clock.wait_turn()
