"""The costs PR's two changes are recorded in AUD-R120 (artist model phase 4.3, the costs PR;
Lance 2026-12-24: "Follow-up PR"; COST-1 and COST-2 option B, as phase-4-3-pr1-build-check.md
sized them).

The artist model has no number left (master reserved AUD-R109 to AUD-R120, and the last ledger
line stays AUD-R120), so AUD-R120's text records them, before its check, as it records R-1:
while the gate fails the fill also searches pending names (COST-1), and a decision is recorded
once per run (COST-2). Each names its own test, since AUD-R120's check line is locked.

COST-1 changes AUD-R091's scope while the gate fails ("Pending names wait for the local stage"),
and AUD-R120 refers to it, as it refers to AUD-R029 for ruling 3a: AUD-R091 keeps its words,
and AUD-R120's supersedes stays as it is.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "audit" / "rulings.jsonl"


def _ruling(ruling_id: str) -> dict[str, Any]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    entries = {e["id"]: e for e in map(json.loads, lines) if e}
    return dict(entries[ruling_id])


def test_r120_records_the_costs_pr_before_its_check() -> None:
    ruling = _ruling("AUD-R120")
    text = ruling["ruling"]
    costs = text[: text.index("Check: ")]

    for words in (
        '"Follow-up PR"',
        "COST-1",
        "pending names",
        "COST-2",
        "0062",
        "once per run",
        "tests/integration/test_fill_scope_while_gate_fails_pg.py",
        "tests/integration/test_linker_decisions_once_per_run_pg.py",
    ):
        assert words in costs, words
    assert "AUD-R091" in ruling["refs"]
    for words in ('"Follow-up PR"', "2026-12-24", "COST-1", "COST-2"):
        assert words in ruling["rationale"], words


def test_r091_keeps_its_words() -> None:
    ruling = _ruling("AUD-R091")

    assert ruling["status"] == "ACTIVE"
    assert "Pending names wait for the local stage" in ruling["ruling"]
