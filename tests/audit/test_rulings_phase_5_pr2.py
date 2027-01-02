"""The rulings phase 5 PR 2 adds (artist model phase 5 PR 2; SPEC S5 to S7a).

AUD-R128 to AUD-R130 (reserved on master by PR #337, 2027-01-01):

- R128: which songs Unlink and Replace change. It extends AUD-R037, the whole-name cascades' rule.
- R129: songs rejected by hand stay when a performer is linked by hand. It narrows the hand link
  of #222; Re-run Matching still re-opens them (AUD-R029).
- R130: Credit picks are worked out again for the one name. It narrows AUD-R080, and says what it
  leaves for the next full run.

The phrases pinned are short on purpose: the rulings' words are the build's, and this test checks
only that each ruled point is there. Lance's answers of 2027-01-01 are quoted in the rationales.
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
PRONOUN = re.compile(r"\b(?:he|him|his|she|her|hers)\b", re.IGNORECASE)
IDS = ["AUD-R128", "AUD-R129", "AUD-R130"]


def _ruling(ruling_id: str) -> dict[str, Any]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    entry = {e["id"]: e for e in map(json.loads, lines)}.get(ruling_id)
    assert entry is not None, f"{ruling_id} is not in the ledger"
    return dict(entry)


@pytest.mark.parametrize("ruling_id", IDS)
def test_each_is_active_and_ends_with_its_checks(ruling_id: str) -> None:
    entry = _ruling(ruling_id)

    assert entry["status"] == "ACTIVE"
    assert entry["date"] >= "2027-01-01"
    _, _, checks = entry["ruling"].rpartition("Check: ")
    assert "tests/audit/test_rulings_phase_5_pr2.py (5)" in checks
    assert checks.endswith(".")


@pytest.mark.parametrize(
    ("ruling_id", "phrase"),
    [
        ("AUD-R128", "DELETE /matching/artists/{id}/links/{artist_id}"),
        ("AUD-R128", "/replace"),
        ("AUD-R128", "/off-air-preview"),
        ("AUD-R128", "plan_link_change"),
        ("AUD-R128", "decided by hand"),
        ("AUD-R128", "own spelling"),
        ("AUD-R128", "still links to"),
        ("AUD-R128", "merges followed"),
        ("AUD-R128", "never to pending"),
        ("AUD-R128", "rejected"),
        ("AUD-R128", "409"),
        ("AUD-R129", "manual_rejected"),
        ("AUD-R129", "Re-run Matching"),
        ("AUD-R130", "propose_for_name"),
        ("AUD-R130", "same transaction"),
        ("AUD-R130", "undecided"),
        ("AUD-R130", "performances are built"),
        ("AUD-R130", "next full run"),
    ],
)
def test_each_ruled_point_is_stated(ruling_id: str, phrase: str) -> None:
    assert phrase in _ruling(ruling_id)["ruling"]


@pytest.mark.parametrize(
    ("ruling_id", "ref"),
    [("AUD-R128", "AUD-R037"), ("AUD-R129", "AUD-R029"), ("AUD-R130", "AUD-R080")],
)
def test_each_names_the_ruling_it_builds_on(ruling_id: str, ref: str) -> None:
    entry = _ruling(ruling_id)

    assert ref in entry["refs"]
    assert ref in entry["ruling"]


@pytest.mark.parametrize(
    ("ruling_id", "answer"),
    [("AUD-R129", '"Stay rejected"'), ("AUD-R130", '"Refresh that name"')],
)
def test_lances_answers_are_quoted(ruling_id: str, answer: str) -> None:
    assert answer in _ruling(ruling_id)["rationale"]


@pytest.mark.parametrize("ruling_id", IDS)
def test_no_gendered_pronoun(ruling_id: str) -> None:
    entry = _ruling(ruling_id)
    assert PRONOUN.findall(entry["ruling"] + " " + entry["rationale"]) == []


@pytest.mark.parametrize(
    ("ruling_id", "code"),
    [
        ("AUD-R128", "plan_link_change"),
        ("AUD-R129", "reopen_songs_in_review"),
        ("AUD-R130", "propose_for_name"),
    ],
)
def test_architecture_cites_each_beside_the_code_that_holds_it(ruling_id: str, code: str) -> None:
    """Rule 3 names all three too, only to reserve their numbers."""
    text = ARCHITECTURE.read_text(encoding="utf-8")
    points = [" ".join(p.split()) for p in re.split(r"\n\s*\n|\n(?=- )", text)]

    assert any(ruling_id in point and code in point for point in points)
