"""One machine-wide clock for MusicBrainz request pacing, and MusicBrainz's own hold on it.

MusicBrainz limits requests per IP address, so the cadence has to hold per machine,
not per process: the API process and the Huey worker share this clock. The last-call
time is the mtime of ``CLOCK_PATH``; a file lock serialises everyone who reads and
updates it.

The lock is a sibling ``.lock`` file, not the clock file itself, because filelock's
Windows backend unlinks the lock file on release, which would erase the mtime.

``time.time()`` is used rather than a monotonic clock because the value is compared
with ``st_mtime``, which is wall-clock time. The turn stamps the clock with that same
``time.time()``, so the wait and the stamp read one clock.

The sleep under the lock is capped at one cadence, so a clock file stamped in the future
(system clock stepped back, file restored) cannot hold the lock for long; the stamp then
resets it.

A caller that must ask more slowly than everyone else takes its turns under ``paced``
(the cache fill's pace, AUD-R097; 1.1 s again since 4.1 D23): its turn waits that pace from
the last call by any process, while every other caller's turn stays at ``CADENCE_S``. The pace
is a context variable, so it holds only for the turns taken inside the block, on that thread or
task, and ``wait_turn`` keeps a seam of no arguments.

**The hold (AUD-R105).** When MusicBrainz answers with Retry-After, the client records the time
it asks for with ``hold``, in a file beside the clock (``hold_path``: ISO, UTC). A hold only
ever extends. Every turn waits the longer of its cadence and the hold, never less than either.
A hold with no more than ``HOLD_LIMIT_S`` left is waited out, outside the lock once it is longer
than one cadence, so a caller waiting one out never holds up another's look at it; one with more
left raises ``MusicBrainzHoldError`` naming the time, sleeping and stamping nothing. A hold file
that can't be read is no hold, and deleting the file clears a bogus one. Every path reads
``CLOCK_PATH`` when it is called, so a test's own clock (``tests/conftest.py``) holds for all.
"""

from __future__ import annotations

import os
import re
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from filelock import FileLock

from backend.domain.system import MusicBrainzHoldError
from backend.services.mb_retry_after import calendar_time, rounded_up

CLOCK_PATH = Path(tempfile.gettempdir()) / "retrostation-musicbrainz.clock"
CADENCE_S = 1.1
# The most a turn waits a hold out (a fill batch's seconds): past it the call stops (AUD-R105).
HOLD_LIMIT_S = 110.0

_PACE: ContextVar[float] = ContextVar("musicbrainz_pace", default=CADENCE_S)
_RECORDED = re.compile(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})\+00:00")


@dataclass(frozen=True)
class Hold:
    """The hold in force: the time MusicBrainz asked us to wait until, and the seconds left."""

    until: datetime
    left_s: float

    @property
    def too_long(self) -> bool:
        """More left than a turn waits out (``HOLD_LIMIT_S``): the call stops instead."""
        return self.left_s > HOLD_LIMIT_S


def pace() -> float:
    """The cadence a turn taken here waits: ``CADENCE_S`` unless inside ``paced``."""
    return _PACE.get()


@contextmanager
def paced(seconds: float) -> Iterator[None]:
    """Take the turns inside the block at *seconds* instead of ``CADENCE_S``."""
    token = _PACE.set(seconds)
    try:
        yield
    finally:
        _PACE.reset(token)


def now() -> datetime:
    """This module's time, in UTC: what a Retry-After delay is counted from."""
    return datetime.fromtimestamp(time.time(), tz=UTC)


def hold_path(clock: Path | None = None) -> Path:
    """The hold's file, beside *clock* (``CLOCK_PATH`` when not given)."""
    return _clock(clock).with_suffix(".hold")


def held(clock: Path | None = None) -> Hold | None:
    """The hold in force on *clock*, or ``None``: none, passed, or a file that can't be read."""
    clock = _clock(clock)
    with _lock(clock):
        return _in_force(clock, time.time())


def hold(until: datetime, clock: Path | None = None) -> Hold | None:
    """Hold every turn on *clock* until *until*, rounded up to the whole second, unless a longer
    hold is in force; the hold in force after, or ``None`` when *until* has already come."""
    clock = _clock(clock)
    asked = rounded_up(until)
    with _lock(clock):
        now_s = time.time()
        in_force = _in_force(clock, now_s)
        if in_force is not None and asked <= in_force.until:
            return in_force
        left = _left(asked, now_s)
        if left <= 0:
            return in_force
        hold_path(clock).write_text(asked.isoformat(), encoding="utf-8")
        return Hold(until=asked, left_s=left)


def wait_turn(clock: Path | None = None, cadence_s: float | None = None) -> None:
    """Block until the cadence has passed since the last call on this machine (``cadence_s``
    when given, else the pace of the block the turn is taken in, ``CADENCE_S`` outside one)
    and MusicBrainz's hold has passed.

    Raises:
        MusicBrainzHoldError: the hold has more than ``HOLD_LIMIT_S`` left; no turn is taken.
    """
    clock = _clock(clock)
    cadence_s = pace() if cadence_s is None else cadence_s
    while True:
        with _lock(clock):
            in_force = _in_force(clock, time.time())
            if in_force is not None and in_force.too_long:
                raise MusicBrainzHoldError(in_force.until)
            hold_s = 0.0 if in_force is None else in_force.left_s
            if hold_s <= cadence_s:
                _take_turn(clock, cadence_s, hold_s)
                return
        time.sleep(hold_s)  # outside the lock; then look again, as the hold may have grown


def _take_turn(clock: Path, cadence_s: float, hold_s: float) -> None:
    """Under the lock: wait the longer of the cadence since the last stamp and *hold_s*, at most
    one cadence, then stamp the clock with this module's time."""
    last = clock.stat().st_mtime if clock.exists() else 0.0
    time.sleep(min(cadence_s, max(0.0, last + cadence_s - time.time(), hold_s)))
    stamp = time.time()
    clock.touch()
    os.utime(clock, (stamp, stamp))


def _clock(clock: Path | None) -> Path:
    return CLOCK_PATH if clock is None else clock


def _lock(clock: Path) -> FileLock:
    return FileLock(clock.with_suffix(".lock"))


def _in_force(clock: Path, now_s: float) -> Hold | None:
    """The hold recorded beside *clock*, while it has time left at *now_s*."""
    until = _recorded(hold_path(clock))
    if until is None:
        return None
    left = _left(until, now_s)
    return Hold(until=until, left_s=left) if left > 0 else None


def _recorded(path: Path) -> datetime | None:
    """The time in the hold file, or ``None``: no file, or not a time this module wrote."""
    if not path.exists():
        return None
    found = _RECORDED.fullmatch(path.read_text(encoding="utf-8").strip())
    if found is None:
        return None
    year, month, day, hour, minute, second = (int(part) for part in found.groups())
    return calendar_time(year, month, day, hour, minute, second)


def _left(until: datetime, now_s: float) -> float:
    """Seconds from *now_s* (this module's time) to *until*."""
    return (until - datetime.fromtimestamp(now_s, tz=UTC)).total_seconds()
