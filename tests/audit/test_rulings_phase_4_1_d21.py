"""The ruling phase 4.1's D21 adds (MusicBrainz cache fill: the fill's pace; D20, D21, D22;
4.2 D26, D27).

AUD-R097 amends AUD-R093 (2): the fill asks at most once every 1.5 s, on the machine-wide clock
at a longer cadence, through the same one-attempt view, while every other caller stays at the
clock's 1.1 s. The 10 s wait, the cut-off, the 110 s and the 120 minutes stay, and the time the
pace adds counts in them. It is on trial: the first 4.2 tail run alternates 1.1 s and 1.5 s by
batch, and the pace stays only if its side is refused less right after an answer. It refs
AUD-R093, AUD-R102 and AUD-R104 and supersedes nothing: they all stand. Its rationale keeps the
pause review's facts.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

LEDGER = Path(__file__).resolve().parents[2] / "audit" / "rulings.jsonl"

CHECK = (
    "Check: tests/services/test_mb_clock_pace.py (4.1), "
    "tests/services/test_mb_client_pace.py (4.1), "
    "tests/services/test_cache_fill_pace_limits.py (4.1), "
    "tests/tasks/test_cache_fill_pace.py (4.1)."
)


def _ruling(ruling_id: str) -> dict[str, Any]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    [entry] = [e for e in map(json.loads, lines) if e["id"] == ruling_id]
    return dict(entry)


def test_r097_paces_the_fill_at_15_s() -> None:
    ruling = _ruling("AUD-R097")

    assert (ruling["status"], ruling["date"]) == ("ACTIVE", "2026-12-06")
    assert {"AUD-R093", "AUD-R102", "AUD-R104"} <= set(ruling["refs"])
    assert ruling["supersedes"] == []
    assert ruling["ruling"].startswith("Amends AUD-R093 (2)")
    assert ruling["ruling"].endswith(CHECK)
    for words in (
        "1.5 s",
        "1.1 s",
        "pace_seconds",
        "with_attempts",
        "machine-wide clock",
        "10 s",
        "110 s",
        "120 minutes",
        "right after an answer",
        "4.2 D27",
    ):
        assert words in ruling["ruling"], words
    for words in ("D20", "D21", "D22", "56%", "1 request a second", "Try 1.5 s"):
        assert words in ruling["rationale"], words


def test_r093_r102_and_r104_still_stand() -> None:
    assert _ruling("AUD-R093")["status"] == "ACTIVE"
    assert "with_attempts(1)" in _ruling("AUD-R093")["ruling"]
    assert _ruling("AUD-R102")["status"] == "ACTIVE"
    assert "1.1 s" in _ruling("AUD-R102")["ruling"]
    assert _ruling("AUD-R104")["status"] == "ACTIVE"
