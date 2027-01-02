"""The rulings phase 5 PR 4 adds, and the marker it drops (artist model phase 5; SPEC S10 to S12).

AUD-R134 and AUD-R135 (reserved on master by PR #337, 2027-01-01). AUD-R134 is Lance's "Small page":
a shared name is merged or kept separate, and a file on the wrong act is fixed by its tags. It
narrows AUD-R046, whose page also decided files, and AUD-R124, whose "decide one by hand" now means
the tags. AUD-R135 puts the artists the linker recorded as duplicates on the same page, as AUD-R073
said phase 5 would. AUD-R046 no longer waits for phase 5.

The phrases pinned are short on purpose: the rulings' words are the build's, and this test checks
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
PAGE_TEST = "tests/routers/test_artist_decisions.py"
RETAG_TEST = "tests/integration/test_retag_moves_the_credit_pg.py"
PRONOUN = re.compile(r"\b(?:he|him|his|she|her|hers)\b", re.IGNORECASE)
NEW = ["AUD-R134", "AUD-R135"]


def _ledger() -> dict[str, dict[str, Any]]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    return {e["id"]: e for e in map(json.loads, lines)}


def _entry(ruling_id: str) -> dict[str, Any]:
    entry = _ledger().get(ruling_id)
    assert entry is not None, f"{ruling_id} is not in the ledger"
    return entry


def _check(ruling_id: str) -> str:
    """The ruling's check, its last words."""
    text = str(_entry(ruling_id)["ruling"])
    return text[text.rfind("Check: ") :]


@pytest.mark.parametrize("ruling_id", NEW)
def test_each_new_ruling_is_active_and_names_its_check(ruling_id: str) -> None:
    entry = _entry(ruling_id)

    assert entry["status"] == "ACTIVE"
    assert entry["date"] >= "2027-01-01"
    assert f"{PAGE_TEST} (5)" in _check(ruling_id)
    assert "tests/audit/test_rulings_phase_5_pr4.py (5)" in _check(ruling_id)
    assert "pending" not in _check(ruling_id)


def test_r134_rests_on_the_retag_test() -> None:
    assert f"{RETAG_TEST} (5)" in _check("AUD-R134")


@pytest.mark.parametrize(
    "phrase", ["Merge", "Keep separate", "remembered", "two or more merge groups", "tags"]
)
def test_r134_states_each_ruled_point(phrase: str) -> None:
    assert phrase in _entry("AUD-R134")["ruling"]


def test_r134_quotes_lances_answer() -> None:
    assert '"Small page' in _entry("AUD-R134")["rationale"]


@pytest.mark.parametrize(
    ("older", "clause"),
    [
        ("AUD-R046", "files needing review stay on a name-only artist"),
        ("AUD-R124", "Lance can still decide one by hand"),
    ],
)
def test_r134_narrows_two_rulings_which_keep_their_words(older: str, clause: str) -> None:
    replaced = [e for e in _entry("AUD-R134")["supersedes"] if e.startswith(f"{older} (in part)")]

    assert len(replaced) == 1
    assert clause in replaced[0]
    assert _entry(older)["status"] == "ACTIVE"
    assert clause in _entry(older)["ruling"]


@pytest.mark.parametrize("phrase", ["duplicate", "until it is merged", "Merge only"])
def test_r135_states_each_ruled_point(phrase: str) -> None:
    assert phrase in _entry("AUD-R135")["ruling"]


def test_r135_cites_the_ruling_that_asked_for_it() -> None:
    assert "AUD-R073" in _entry("AUD-R135")["refs"]


@pytest.mark.parametrize("ruling_id", NEW)
def test_the_new_rulings_use_no_gendered_pronoun(ruling_id: str) -> None:
    entry = _entry(ruling_id)
    text = " ".join([entry["ruling"], entry["rationale"], *entry["supersedes"]])
    assert PRONOUN.findall(text) == []


def test_r046_no_longer_waits_for_phase_5() -> None:
    check = _check("AUD-R046")

    assert f"{PAGE_TEST} (5)" in check
    assert "pending" not in check


def test_architecture_describes_the_page_and_no_longer_awaits_it() -> None:
    text = ARCHITECTURE.read_text(encoding="utf-8")
    paragraphs = [" ".join(block.split()) for block in re.split(r"\n\s*\n", text)]

    assert any(
        "/library/artist-decisions" in p and "AUD-R134" in p and "AUD-R135" in p for p in paragraphs
    )
    awaited = r"phase 5's artist decisions page|its page comes in phase 5"
    assert re.findall(awaited, " ".join(text.split()), re.IGNORECASE) == []
