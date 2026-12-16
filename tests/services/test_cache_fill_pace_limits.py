"""The fill's pace in its limits (phase 4.1, D21, D23; AUD-R093, AUD-R102, AUD-R104).

D21, "Try 1.5 s": the fill made at most one request every 1.5 s, while the machine-wide clock
stayed at 1.1 s for everyone else. Run 5's read failed it, so D23 puts the fill back at 1.1 s;
the field stays, so a run's limits can still set its pace (4.2 D27). The 10 s wait, the
5-in-a-row cut-off and the 2 hours stay.

- ``FillLimits.pace_seconds`` is the fill's pace, 1.1 s (D23), and defaults to it, so ``FillLimits``
  built with D5's fields alone still equals ``FILL_LIMITS``
  (``test_cache_fill_limits.py::test_the_limits_are_d5s`` keeps its meaning).
- Every other rule of the run is as it was: one attempt, the 10 s wait, 120 minutes, the cut-off
  at 5, 100 calls or 110 s a batch; and the machine-wide clock's cadence is 1.1 s.
- Only the fill names a pace: the fill's task is the one caller that gives its view a cadence,
  and the client is the one place that takes a turn under a pace.
"""

from __future__ import annotations

from pathlib import Path

from backend.domain.enums import FillTier
from backend.services import mb_clock
from backend.services.cache_fill_constants import FILL_LIMITS, FillLimits

BACKEND = Path(__file__).resolve().parents[2] / "backend"


def _callers(text: str) -> list[str]:
    return sorted(
        path.relative_to(BACKEND).as_posix()
        for path in BACKEND.rglob("*.py")
        if text in path.read_text(encoding="utf-8")
    )


def test_the_fills_pace_is_11_s() -> None:
    assert FILL_LIMITS.pace_seconds == 1.1


def test_the_pace_defaults_to_11_s() -> None:
    d5s_fields_alone = FillLimits(
        batch_calls=100, batch_seconds=110.0, cutoff=5, caps={FillTier.PAYOFF: 2600}
    )

    assert d5s_fields_alone.pace_seconds == 1.1


def test_every_other_rule_of_the_run_is_unchanged() -> None:
    assert (
        FILL_LIMITS.attempts,
        FILL_LIMITS.pause_seconds,
        FILL_LIMITS.run_minutes,
        FILL_LIMITS.cutoff,
        FILL_LIMITS.batch_calls,
        FILL_LIMITS.batch_seconds,
    ) == (1, 10.0, 120.0, 5, 100, 110.0)


def test_the_machine_wide_clock_stays_at_11_s() -> None:
    assert mb_clock.CADENCE_S == 1.1


def test_only_the_fill_names_a_pace() -> None:
    """No caller but the fill's task names a cadence, and only the client takes a paced turn
    (``paced`` is defined in the clock and used in the client alone). The local search router
    (AUD-R108), which only the fill builds, passes the fill's cadence on to its website view."""
    assert _callers("cadence_s=") == [
        "services/mb_local_search.py",
        "tasks/cache_fill_tasks.py",
    ]
    assert _callers("paced(") == ["services/mb_client.py", "services/mb_clock.py"]
