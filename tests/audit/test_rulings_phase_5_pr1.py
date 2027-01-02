"""The ruling phase 5 PR 1 adds (artist model phase 5 PR 1; SPEC S1, S2).

AUD-R127 (reserved on master by PR #337, 2027-01-01) holds the Resolution Center's views as Lance
approved them from the sketch ("Build it"): "To review" stays today's list, and "By artist" lists
every log name that has a performer, under each of its artists. Rule 3 of ``ARCHITECTURE.md`` is
pinned by phase 4.3 PR 1's ruling test, which says what it must read.

The phrases pinned are short on purpose: the ruling's words are the build's, and this test checks
only that each ruled point is there.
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
CHECK = "Check: tests/audit/test_rulings_phase_5_pr1.py (5)."
PRONOUN = re.compile(r"\b(?:he|him|his|she|her|hers)\b", re.IGNORECASE)
ROUTES = ["/matching/artist-groups", "/matching/unlinked-names", "/matching/artists/{id}"]


def _r127() -> dict[str, Any]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    entry = {e["id"]: e for e in map(json.loads, lines)}.get("AUD-R127")
    assert entry is not None, "AUD-R127 is not in the ledger"
    return dict(entry)


def test_r127_is_active_and_ends_with_its_check() -> None:
    entry = _r127()

    assert entry["status"] == "ACTIVE"
    assert entry["date"] >= "2027-01-01"
    assert entry["ruling"].endswith(CHECK)


@pytest.mark.parametrize(
    "phrase",
    [
        '"To review"',
        "GET /matching/queue",
        '"By artist"',
        "after merges",
        "never by its name",
        "active link",
        '"Not linked yet"',
        "not-an-artist list",
        '"Name not fetched yet"',
    ],
)
def test_r127_states_each_ruled_point(phrase: str) -> None:
    assert phrase in _r127()["ruling"]


def test_r127_quotes_lances_answer() -> None:
    assert '"Build it"' in _r127()["rationale"]


def test_r127_uses_no_gendered_pronoun() -> None:
    entry = _r127()
    assert PRONOUN.findall(entry["ruling"] + " " + entry["rationale"]) == []


def test_architecture_describes_the_new_routes_and_cites_r127() -> None:
    """In one paragraph that names all three: rule 3 names AUD-R127 too, only to reserve it."""
    text = ARCHITECTURE.read_text(encoding="utf-8")
    paragraphs = [" ".join(block.split()) for block in re.split(r"\n\s*\n", text)]

    assert any("AUD-R127" in p and all(route in p for route in ROUTES) for p in paragraphs)
