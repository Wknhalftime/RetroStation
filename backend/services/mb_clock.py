"""One machine-wide clock for MusicBrainz request pacing.

MusicBrainz limits requests per IP address, so the cadence has to hold per machine,
not per process: the API process and the Huey worker share this clock. The last-call
time is the mtime of ``CLOCK_PATH``; a file lock serialises everyone who reads and
updates it.

The lock is a sibling ``.lock`` file, not the clock file itself, because filelock's
Windows backend unlinks the lock file on release, which would erase the mtime.

``time.time()`` is used rather than a monotonic clock because the value is compared
with ``st_mtime``, which is wall-clock time.

The sleep is capped at one cadence, so a clock file stamped in the future (system clock
stepped back, file restored) cannot hold the lock for long; ``touch`` then resets it.

A caller that must ask more slowly than everyone else takes its turns under ``paced``
(the cache fill's pace, AUD-R097; 1.1 s again since 4.1 D23): its turn waits that pace from
the last call by any process, while every other caller's turn stays at ``CADENCE_S``. The pace
is a context variable, so it holds only for the turns taken inside the block, on that thread or
task, and ``wait_turn`` keeps a seam of no arguments.
"""

from __future__ import annotations

import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from filelock import FileLock

CLOCK_PATH = Path(tempfile.gettempdir()) / "retrostation-musicbrainz.clock"
CADENCE_S = 1.1

_PACE: ContextVar[float] = ContextVar("musicbrainz_pace", default=CADENCE_S)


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


def wait_turn(clock: Path = CLOCK_PATH, cadence_s: float | None = None) -> None:
    """Block until the cadence has passed since the last call on this machine: ``cadence_s``
    when given, else the pace of the block the turn is taken in (``CADENCE_S`` outside one)."""
    cadence_s = pace() if cadence_s is None else cadence_s
    with FileLock(clock.with_suffix(".lock")):
        last = clock.stat().st_mtime if clock.exists() else 0.0
        time.sleep(min(cadence_s, max(0.0, last + cadence_s - time.time())))
        clock.touch()
