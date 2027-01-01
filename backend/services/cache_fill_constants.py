"""The cache fill's limits (MusicBrainz cache fill, phase 4.1 PR 2; SPEC S4 and the budget
section's caps from D5's count; M1, M11; AUD-R091; PR 3's work links: S5, D13, AUD-R092).

Per run, most plays first: payoff 2,600 (C8's common titles skipped, R12: about 47 minutes),
C68 300, C18 60, confirmations 500 (always empty: 4.4 dropped the pass that was to queue them,
AUD-R124), work links 3,000 (PR 3, before the tail by D13: D5's 2,810 releases, about 52
minutes) and tail 4,100 (about 75 minutes); the alias step is uncapped (43 requests at D5's
count). A batch makes at most 100 calls and starts none after 110 s, so it stays near 2
minutes even when calls fail slowly (R9); 5 transient failures in a row end the run. They
live here, not in settings: they are the run's budget (the 4.1 SPEC's caps: the
coordinator's reading of D5's count, from the builder's proposal), not something to tune per
machine.

PR 2b's request budget (D9, D10, D11; AUD-R093): each call makes one request (``attempts``), the
fill waits ``pause_seconds`` after a refusal before its next request, and a run hands on no batch
once ``run_minutes`` have passed since it started. Their defaults are D10's and D11's values, so
FillLimits built with D5's fields alone is still FILL_LIMITS.

D21's pace (AUD-R097, amending AUD-R093 (2)): a fill request goes out no sooner than
``pace_seconds`` after the last MusicBrainz request by any process, on the machine-wide clock. D21
tried 1.5 s; run 5's read refused it more right after an answer (58% against 41%), so by D21's own
terms it went back to the clock's 1.1 s (4.1 D23), the default too. The field stays: the driver
puts a batch's pace and tries in through it (4.2 D27, D28), and its time counts inside the batch's
110 s and the run's 120 minutes.

Adaptive waits (4.1 D26; AUD-R106, amending AUD-R093 (2)): ``pause_after`` is the wait after a
failed call. It is ``pause_seconds`` every time (D10), or, with ``pause_grows``, it doubles with
the run's failed calls in a row: 10, 20, 40, then 80 s before the cut-off, back to 10 s after an
answer. Growing is on trial: FILL_LIMITS keeps it off, and run 7's driver turns it on for every
other batch (4.2 D30).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from backend.domain.enums import FillTier


@dataclass(frozen=True)
class FillLimits:
    """A run's caps per tier (a tier left out is uncapped), a batch's limits, and the run's
    request budget (D10, D11)."""

    batch_calls: int
    batch_seconds: float
    cutoff: int
    caps: Mapping[FillTier, int]
    attempts: int = 1  # requests a call may make (D10: one; the client alone makes 3)
    pause_seconds: float = 10.0  # the wait after a refusal before the next request (D10)
    run_minutes: float = 120.0  # no batch is handed on after this, since the run started (D11)
    pace_seconds: float = 1.1  # the fill's turns on the machine-wide clock (D21, D23)
    pause_grows: bool = False  # the wait after a refusal doubles while they come (4.1 D26)

    def cap(self, tier: FillTier) -> int | None:
        """The tier's cap for a run, or None when it has none."""
        return self.caps.get(tier)

    def pause_after(self, in_a_row: int) -> float:
        """The wait after a failed call, *in_a_row* the run's failed calls in a row counting it:
        ``pause_seconds`` every time, or, growing, ``pause_seconds`` x 2^(n-1). Never below
        ``pause_seconds`` (AUD-R106)."""
        if not self.pause_grows or in_a_row <= 1:
            return self.pause_seconds
        return self.pause_seconds * 2.0 ** (in_a_row - 1)


FILL_LIMITS = FillLimits(
    batch_calls=100,
    batch_seconds=110.0,
    cutoff=5,
    caps=MappingProxyType(
        {
            FillTier.PAYOFF: 2600,
            FillTier.C68: 300,
            FillTier.C18: 60,
            FillTier.CONFIRMATIONS: 500,
            FillTier.WORK_LINKS: 3000,
            FillTier.TAIL: 4100,
        }
    ),
)

REFUSALS_TO_FAIL = 20
"""Permanent errors (a 4xx other than 429) in a row, with no answer between, that end the batch
FAILED (the review of PR 2): one is an item skipped for the run (M5), twenty a block or a query
bug. Not in FillLimits: the run's budget is the caps and the batch."""

ALIASES_PER_CALL = 100
"""MBIDs in one alias search: MusicBrainz caps a search's results at 100 (D3)."""

FILL_BATCH_PRIORITY = -10
"""Huey priority of a fill batch: below every other task (all at the default 0), so the one
worker (AUD-R017) runs anything else queued first."""
