"""The ruling phase 4.4 PR 1 adds, and the notes it makes stale (artist model phase 4.4 PR 1; SPEC
S0, S1, S1b, E5).

AUD-R123 (reserved on master by PR #332, 2026-12-31) holds the re-check after a click and the wave
through artists. A hand link, a merge or an unmerge queues ``recheck_linked_songs_task`` after its
commit; that is enough only while at most one task runs at a time (AUD-R017). A job that is killed
or refused leaves its songs until Re-run Matching, an accepted gap. Matched songs are never
re-checked (AUD-R022). It replaces AUD-R040 in part: the wave asks a second, wider question than
the one song-candidate read (AUD-R121).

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
TLA = ROOT / "docs" / "tla"
JOB = "recheck_linked_songs_task"
OLDER_MODELS = {"MatchingStatus.tla", "MBPacing.tla"}
PRONOUN = re.compile(r"\b(?:he|him|his|she|her|hers)\b", re.IGNORECASE)


def _r123() -> dict[str, Any]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    entry = {e["id"]: e for e in map(json.loads, lines)}.get("AUD-R123")
    assert entry is not None, "AUD-R123 is not in the ledger"
    return dict(entry)


def _paragraphs() -> list[str]:
    text = ARCHITECTURE.read_text(encoding="utf-8")
    return [" ".join(block.split()) for block in re.split(r"\n\s*\n", text)]


def test_r123_is_active_and_replaces_r040_in_part() -> None:
    entry = _r123()

    assert entry["status"] == "ACTIVE"
    assert entry["date"] >= "2026-12-31"
    assert {"AUD-R017", "AUD-R022", "AUD-R121"} <= set(entry["refs"])
    assert any(item.startswith("AUD-R040 (in part)") for item in entry["supersedes"])


@pytest.mark.parametrize("phrase", [JOB, "one task", "killed", "refused", "Re-run Matching"])
def test_r123_states_each_ruled_point(phrase: str) -> None:
    assert phrase in _r123()["ruling"]


def test_r123_uses_no_gendered_pronoun() -> None:
    entry = _r123()
    assert PRONOUN.findall(entry["ruling"] + " " + entry["rationale"]) == []


def test_r123_names_its_model_and_the_models_readme_lists_it() -> None:
    """A module of its own, beside the two that were there before it."""
    models = set(re.findall(r"\w+\.tla\b", _r123()["ruling"])) - OLDER_MODELS

    assert models, "AUD-R123 names no TLA+ module of its own"
    readme = (TLA / "README.md").read_text(encoding="utf-8")
    for model in models:
        assert (TLA / model).is_file(), model
        assert f"[{model}]({model})" in readme, model


def test_architecture_describes_the_job_and_cites_r123() -> None:
    """In the paragraph that names the job: rule 3 names AUD-R123 too, only to reserve it."""
    assert any(JOB in p and "AUD-R123" in p for p in _paragraphs())


@pytest.mark.parametrize(
    "stale",
    [
        "masks a standing link-reached proposal until 4.4 (D9)",
        "song matching reads the group only from 4.3, so neither action queues a re-check",
    ],
)
def test_architecture_drops_the_notes_this_pr_makes_stale(stale: str) -> None:
    """As each reads at 6b87d807, with whitespace normalized, so a re-wrapped copy still fails."""
    assert not [p for p in _paragraphs() if stale in p]
