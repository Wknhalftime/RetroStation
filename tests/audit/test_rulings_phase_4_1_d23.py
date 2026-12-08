"""The rulings phase 4.1's D23 and D24 add (MusicBrainz cache fill: the pace back, the retry on
trial, a 3-try call counted 3 against the caps; the app's User-Agent; 4.2 D23, D28, D29).

AUD-R098 amends AUD-R097: by R097's own terms the fill's pace goes back to 1.1 s; the client's
own retry (``with_attempts(3)``) is on trial against D10's one try, alternated by batch in the
next 4.2 tail run; and against the caps a call of 1 or 2 requests counts 1, one of 3 counts 3
("Retries don't count", then "Count 3-try songs"). It supersedes R097 in part, the 1.5 s and its
trial, so R097 stays ACTIVE, as R104 does with R102.

AUD-R099 fixes the User-Agent's contact to the project's public repo (D24), crossed with the old
tag by batch inside R098's trial. It supersedes nothing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

LEDGER = Path(__file__).resolve().parents[2] / "audit" / "rulings.jsonl"

R098_CHECK = (
    "Check: tests/services/test_cache_fill_pace_limits.py (4.1), "
    "tests/tasks/test_cache_fill_retry.py (4.1), "
    "tests/domain/test_cache_fill_run_requests.py (4.1), "
    "tests/tasks/test_cache_fill_caps_requests.py (4.1), "
    "tests/scripts/test_gate_fill_retry.py (4.2), "
    "tests/scripts/test_gate_fill_retry_pg.py (4.2), "
    "tests/scripts/test_gate_fill_requests.py (4.2)."
)
R099_CHECK = (
    "Check: tests/scripts/test_gate_fill_agent.py (4.2), "
    "tests/scripts/test_gate_fill_agent_pg.py (4.2)."
)


def _ruling(ruling_id: str) -> dict[str, Any]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    [entry] = [e for e in map(json.loads, lines) if e["id"] == ruling_id]
    return dict(entry)


def test_r098_puts_the_pace_back_trials_the_retry_and_counts_3_try_calls_as_3() -> None:
    ruling = _ruling("AUD-R098")

    assert (ruling["status"], ruling["date"]) == ("ACTIVE", "2026-12-07")
    assert {"AUD-R097", "AUD-R093", "AUD-R102", "AUD-R104"} <= set(ruling["refs"])
    assert [s.split(" ", 1)[0] for s in ruling["supersedes"]] == ["AUD-R097"]
    assert "(in part)" in ruling["supersedes"][0]
    assert ruling["ruling"].startswith("Amends AUD-R097")
    assert ruling["ruling"].endswith(R098_CHECK)
    for words in (
        "1.1 s",
        "pace_seconds",
        "with_attempts(3)",
        "--alternate-retry",
        "10 s",
        "110 s",
        "120 minutes",
        "a call that makes 1 or 2 requests counts as 1",
        "a call that makes 3 (answered on its third try, or refused all three times) counts as 3",
        "FillRun.used(tier)",
        "mid-batch",
        "4,100",
        "the ledger's line also prints the requests",
    ):
        assert words in ruling["ruling"], words
    for words in ("58%", "41%", "Test its retry", "Retries don't count", "Count 3-try songs"):
        assert words in ruling["rationale"], words


def test_r099_fixes_the_user_agents_contact() -> None:
    ruling = _ruling("AUD-R099")

    assert (ruling["status"], ruling["date"]) == ("ACTIVE", "2026-12-07")
    assert {"AUD-R102", "AUD-R098"} <= set(ruling["refs"])
    assert ruling["supersedes"] == []
    assert ruling["ruling"].endswith(R099_CHECK)
    for words in (
        "RetroStation/0.1.0 ( https://github.com/Wknhalftime/RetroStation )",
        "--alternate-agent",
        "the old tag is a literal in the driver only",
    ):
        assert words in ruling["ruling"], words
    assert "@" not in ruling["ruling"]
    for words in ("Fix and teat", "Yes, test it"):
        assert words in ruling["rationale"], words


def test_r097_still_stands_in_part() -> None:
    assert _ruling("AUD-R097")["status"] == "ACTIVE"
    assert _ruling("AUD-R093")["status"] == "ACTIVE"
    assert _ruling("AUD-R102")["status"] == "ACTIVE"
    assert _ruling("AUD-R104")["status"] == "ACTIVE"
