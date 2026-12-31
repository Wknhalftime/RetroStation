"""AUD-R122 states that song matching keeps a song's main copy (artist model phase 4.3 PR 2b
follow-up; SPEC D19; Lance, 2026-12-30: "Keep the main copy").

The ruling's new order: matching never replaces a master whose file is present and still the
work's; with none, or a missing automatic one, it picks one from the work's own files
(``library_files.work_id``) before S3 asks; the matching dry run works the pick out without
storing it; a skipped S3 is logged once as ``match_performances_waiting``. ARCHITECTURE.md says the
same, with Lance's label. The phrases pinned are short on purpose: the ruling's words are the
build's, and this test checks only that each ruled point is there.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "audit" / "rulings.jsonl"
ARCHITECTURE = ROOT / "ARCHITECTURE.md"
LABEL = "Keep the main copy"
PRONOUN = re.compile(r"\b(?:he|him|his|she|her|hers)\b", re.IGNORECASE)


def _r122() -> dict[str, Any]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    ledger: dict[str, dict[str, Any]] = {e["id"]: e for e in map(json.loads, lines)}
    entry = ledger.get("AUD-R122")
    assert entry is not None, "AUD-R122 is not in the ledger"
    return entry


@pytest.mark.parametrize(
    "phrase",
    [
        "D19",
        "main copy",
        "library_files.work_id",
        "before S3",
        "dry run",
        "Set master",
        "match_performances_waiting",
    ],
)
def test_r122_states_the_keep_rule(phrase: str) -> None:
    assert phrase in _r122()["ruling"]


def test_r122_records_lances_label() -> None:
    assert LABEL in _r122()["rationale"]


def test_r122_still_uses_no_gendered_pronoun() -> None:
    entry = _r122()
    assert PRONOUN.findall(entry["ruling"] + " " + entry["rationale"]) == []


def test_architecture_states_the_keep_rule() -> None:
    text = ARCHITECTURE.read_text(encoding="utf-8")
    assert LABEL in text
    assert "match_performances_waiting" in text
