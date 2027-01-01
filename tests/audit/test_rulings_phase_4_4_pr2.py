"""The ruling phase 4.4 PR 2 adds, and the markers it drops (artist model phase 4.4 PR 2; SPEC S2 to
S6, dropped).

AUD-R124 (reserved on master by PR #332) records what Lance dropped on 2027-01-01: the two one-time
passes ("Skip the passes") and C68's apply step for untagged files ("Approve the edits"). The
missing performers are added by hand, in phase 5. It replaces AUD-R037, AUD-R039 and AUD-R041 in
part: each keeps its words, and the clause replaced is quoted from it. AUD-R037 and AUD-R039 no
longer wait for 4.4, whose test files for the passes are never written. AUD-R125, reserved for the
untagged files, stays unused.

The phrases pinned are short on purpose: the ruling's words are the approved draft's, and this test
checks only that each ruled point is there.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

LEDGER = Path(__file__).resolve().parents[2] / "audit" / "rulings.jsonl"
CHECK = "Check: tests/audit/test_rulings_phase_4_4_pr2.py (4.4)."
PRONOUN = re.compile(r"\b(?:he|him|his|she|her|hers)\b", re.IGNORECASE)

# Each older ruling AUD-R124 replaces in part, and the clauses of it that no longer hold.
REPLACED_IN_PART = {
    "AUD-R037": ["a manual link anchors the search for the others (C18)"],
    "AUD-R039": [
        "the add-only pass over the other automatic links",
        "C18's additions of a manual name's other performers",
    ],
    "AUD-R041": ["else one MusicBrainz name and title search"],
}


def _ledger() -> dict[str, dict[str, Any]]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    return {e["id"]: e for e in map(json.loads, lines)}


def _r124() -> dict[str, Any]:
    entry = _ledger().get("AUD-R124")
    assert entry is not None, "AUD-R124 is not in the ledger"
    return dict(entry)


def test_r124_is_active_and_ends_with_its_check() -> None:
    entry = _r124()

    assert entry["status"] == "ACTIVE"
    assert entry["date"] >= "2027-01-01"
    assert entry["ruling"].endswith(CHECK)


@pytest.mark.parametrize(
    "phrase",
    [
        "no one-time pass",
        "add-only pass",
        "completion pass",
        "are not built",
        "by hand",
        "The rest of AUD-R037 stands",
        "C68's apply step",
        "no MusicBrainz search gives it a credit",
    ],
)
def test_r124_states_each_ruled_point(phrase: str) -> None:
    assert phrase in _r124()["ruling"]


@pytest.mark.parametrize("answer", ['"Skip the passes"', '"Approve the edits"'])
def test_r124_quotes_both_of_lances_answers(answer: str) -> None:
    assert answer in _r124()["rationale"]


def test_r124_replaces_exactly_three_rulings_in_part() -> None:
    entries = _r124()["supersedes"]

    assert [e.split(" ", 1)[0] for e in entries] == list(REPLACED_IN_PART)
    assert all(e.split(" ", 1)[1].startswith("(in part)") for e in entries), entries
    assert set(REPLACED_IN_PART) <= set(_r124()["refs"])


@pytest.mark.parametrize(("older", "clauses"), sorted(REPLACED_IN_PART.items()))
def test_each_clause_replaced_is_quoted_and_still_stands_in_its_ruling(
    older: str, clauses: list[str]
) -> None:
    """Replaced in part, never rewritten: the older ruling stays ACTIVE and keeps the clause."""
    [entry] = [e for e in _r124()["supersedes"] if e.startswith(older)]
    ruling = _ledger()[older]

    assert ruling["status"] == "ACTIVE"
    for clause in clauses:
        assert clause in entry, clause
        assert clause in ruling["ruling"], clause


def test_r124_uses_no_gendered_pronoun() -> None:
    entry = _r124()
    text = " ".join([entry["ruling"], entry["rationale"], *entry["supersedes"]])
    assert PRONOUN.findall(text) == []


def test_r125_stays_unused() -> None:
    """The ruling says so, so the gap in the numbers is explained where a reader meets it."""
    assert "AUD-R125 is not used" in _r124()["ruling"]
    assert "AUD-R125" not in _ledger()


@pytest.mark.parametrize("ruling_id", ["AUD-R037", "AUD-R039"])
def test_the_two_rulings_no_longer_wait_for_4_4(ruling_id: str) -> None:
    """Only the check changes: AUD-R039's own words still name phase 4.4."""
    text = str(_ledger()[ruling_id]["ruling"])
    check = text[text.rfind("Check: ") :]

    assert "(4.4)" not in check
    assert "check pending" not in check
