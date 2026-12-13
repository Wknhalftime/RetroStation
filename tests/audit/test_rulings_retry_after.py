"""The ruling the MusicBrainz client's Retry-After adds (AUD-R105; amends nothing, refs AUD-R102's
one clock and AUD-R104's pacing).

AUD-R105 records Lance's 2026-12-07 words: obey Retry-After whatever it says, no ceiling, every
wait the longer of ours and theirs; a hold over 110 s stops the call with the time instead of
sleeping it out, and each caller's answer to that. Master reserved the number for the artist
model (master PR #289), and the pacing bullet cites the ruling. The ledger's last line and rule 3's
text moved on with AUD-R106 (test_rulings_adaptive_waits.py).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "audit" / "rulings.jsonl"
ARCHITECTURE = ROOT / "ARCHITECTURE.md"

R105_CHECK = (
    "Check: tests/services/test_mb_retry_after.py (4.1), "
    "tests/services/test_mb_clock_hold.py (4.1), "
    "tests/services/test_mb_client_retry_after.py (4.1), "
    "tests/tasks/test_cache_fill_hold.py (4.1), "
    "tests/services/test_mb_hold_callers.py (4.1), "
    "tests/routers/test_mb_route_hold.py (4.1), "
    "tests/scripts/test_gate_fill_hold.py (4.2)."
)


def _ruling(ruling_id: str) -> dict[str, Any]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    [entry] = [e for e in map(json.loads, lines) if e["id"] == ruling_id]
    return dict(entry)


def test_r105_obeys_retry_after_whatever_it_says() -> None:
    ruling = _ruling("AUD-R105")

    assert (ruling["status"], ruling["date"]) == ("ACTIVE", "2026-12-08")
    assert {"AUD-R102", "AUD-R104", "AUD-R017"} <= set(ruling["refs"])
    assert ruling["supersedes"] == []
    assert ruling["ruling"].endswith(R105_CHECK)
    for words in (
        "Retry-After",
        "whatever it says",
        "no ceiling",
        "only ever extends",
        "never shorter",
        "1.1 s",
        "2 s",
        "10 s",
        "HOLD_LIMIT_S (110 s",
        "MusicBrainzHoldError",
        "ended held",
        "held_until",
        "503",
        "Deleting the hold file",
    ):
        assert words in ruling["ruling"], words
    for words in ("wait a day or 30 seconds or whatever", "I don't really care about timeliness"):
        assert words in ruling["rationale"], words


def test_r102_and_r104_still_stand() -> None:
    assert _ruling("AUD-R102")["status"] == "ACTIVE"
    assert _ruling("AUD-R104")["status"] == "ACTIVE"


def test_the_pacing_bullet_cites_r105() -> None:
    text = ARCHITECTURE.read_text(encoding="utf-8")
    start = text.index("- **MusicBrainz is paced per machine")
    bullet = text[start : text.index("\n- ", start + 1)]

    assert "AUD-R105" in bullet
    assert "Retry-After" in bullet
