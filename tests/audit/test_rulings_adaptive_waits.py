"""The ruling the cache fill's adaptive waits add (AUD-R106; amends AUD-R093 (2) and AUD-R094 (3),
and AUD-R098 (2)'s keep rule).

AUD-R106 records Lance's 2026-12-13 word, "Build adaptive waits first": after a failed call the
fill's wait may grow with the run's failed calls in a row (10, 20, 40, then 80 s), a grown wait
that doesn't fit the batch's 110 s handed on to the next batch through Huey's eta, and run 7
alternates it with D10's fixed 10 s by batch, kept if it is refused less. It reverses AUD-R097's
lost alternative "a wait that grows (10 s, then 30 s)". Master reserved the number for the
artist model (master PR #291), and the request-budget bullet cites the ruling. The checks that
rule 3 reads as master's and that R106 is the ledger's last line moved to the next ruling's audit
test (AUD-R107, tests/audit/test_rulings_mirror_first.py).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "audit" / "rulings.jsonl"
ARCHITECTURE = ROOT / "ARCHITECTURE.md"

R106_CHECK = (
    "Check: tests/services/test_cache_fill_waits.py (4.1), "
    "tests/domain/test_cache_fill_run_not_before.py (4.1), "
    "tests/tasks/test_cache_fill_waits_task.py (4.1), "
    "tests/scripts/test_gate_fill_wait.py (4.2), "
    "tests/scripts/test_gate_fill_wait_pg.py (4.2)."
)


def _ruling(ruling_id: str) -> dict[str, Any]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    [entry] = [e for e in map(json.loads, lines) if e["id"] == ruling_id]
    return dict(entry)


def test_r106_grows_the_wait_after_a_failed_call() -> None:
    ruling = _ruling("AUD-R106")

    assert (ruling["status"], ruling["date"]) == ("ACTIVE", "2026-12-13")
    assert {"AUD-R093", "AUD-R094", "AUD-R097", "AUD-R098", "AUD-R105"} <= set(ruling["refs"])
    assert ruling["ruling"].endswith(R106_CHECK)
    for words in (
        "Amends AUD-R093 (2)",
        "AUD-R094 (3)",
        "pause_after",
        "10, 20, 40",
        "80 s",
        "in_a_row",
        "an answer",
        "cut-off",
        "computed once",
        "110 s",
        "not_before",
        "eta",
        "scheduled",
        "AUD-R105",
        "--alternate-wait",
        "4.2 D30",
        "one try",
        "refused less",
        "FILL_LIMITS",
    ):
        assert words in ruling["ruling"], words
    for words in ("Build adaptive waits first", "a wait that grows (10 s, then 30 s)", "run 6"):
        assert words in ruling["rationale"], words


def test_r106_replaces_r098s_keep_rule_and_its_retry_trial() -> None:
    """The retry's trial was read by answers a minute (AUD-R098 (2)); the waits' is read by
    refusals, and the fill keeps one try a call."""
    supersedes = _ruling("AUD-R106")["supersedes"]

    assert [s for s in supersedes if s.startswith("AUD-R")] == [supersedes[0]]
    assert supersedes[0].startswith("AUD-R098 (in part)")
    assert "answers a minute" in supersedes[0]


def test_the_rulings_it_amends_still_stand() -> None:
    for ruling_id in ("AUD-R093", "AUD-R094", "AUD-R098", "AUD-R105"):
        assert _ruling(ruling_id)["status"] == "ACTIVE", ruling_id


def test_the_request_budget_bullet_cites_r106() -> None:
    text = ARCHITECTURE.read_text(encoding="utf-8")
    start = text.index("- **The cache fill's request budget**")
    bullet = text[start : text.index("\n- ", start + 1)]

    assert "AUD-R106" in bullet
    assert "not_before" in bullet
    assert "--alternate-wait" in bullet
