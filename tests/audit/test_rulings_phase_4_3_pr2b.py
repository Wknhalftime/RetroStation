"""The ruling phase 4.3 PR 2b adds (artist model phase 4.3 PR 2b; SPEC S3, E3, E5, D6, D16, D18).

AUD-R122 (reserved on master by PR #309, 2026-12-27, D17) holds 2b's S3: a new automatic match
of a linked name stores its credit's performance at once, a default stores nothing, and a line
whose act has no performance that plays by itself goes to review as NO_PERFORMANCE_BY_PERFORMER
(M21: never another act's cover). It records Lance's rulings of 2026-12-30 by their labels ("Play
it right away (Recommended)", "Send to my review (Recommended)") and says that ask 9 was the
coordinator's, which Lance may overrule. It refers to Lance with no gendered pronoun.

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
PRONOUN = re.compile(r"\b(?:he|him|his|she|her|hers)\b", re.IGNORECASE)


def _ledger() -> dict[str, dict[str, Any]]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    return {entry["id"]: entry for entry in map(json.loads, lines)}


def _r122() -> dict[str, Any]:
    entry = _ledger().get("AUD-R122")
    assert entry is not None, "AUD-R122 is not in the ledger"
    return entry


def test_r122_is_active_and_follows_r121() -> None:
    ids = list(_ledger())
    entry = _r122()

    assert ids[ids.index("AUD-R121") + 1] == "AUD-R122"
    assert entry["status"] == "ACTIVE"
    assert entry["date"] >= "2026-12-30"
    assert {"AUD-R039", "AUD-R100", "AUD-R121"} <= set(entry["refs"])
    assert entry["supersedes"] == []


@pytest.mark.parametrize(
    "phrase",
    [
        "choose_performance",
        "active link",
        "no Apply",
        "preferred copy",
        "SongMatchService",
        "stores nothing",
        "NO_PERFORMANCE_BY_PERFORMER",
        "never another act's cover",
        "names a version",
        "shares an artist",
        "no work",
        "no master",
        "library.performances_built",
        "song_performances",
        "trial_result",
    ],
)
def test_r122_states_each_ruled_point(phrase: str) -> None:
    assert phrase in _r122()["ruling"]


@pytest.mark.parametrize(
    "label", ["Play it right away (Recommended)", "Send to my review (Recommended)"]
)
def test_r122_records_lances_rulings_by_their_labels(label: str) -> None:
    assert label in _r122()["rationale"]


def test_r122_says_ask_9_was_the_coordinators() -> None:
    assert "Ask 9 is the coordinator's" in _r122()["rationale"]


def test_r122_uses_no_gendered_pronoun() -> None:
    entry = _r122()
    assert PRONOUN.findall(entry["ruling"] + " " + entry["rationale"]) == []


def test_architecture_cites_r122() -> None:
    assert "AUD-R122" in ARCHITECTURE.read_text(encoding="utf-8")
