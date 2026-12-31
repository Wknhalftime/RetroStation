"""The ruling phase 4.3 PR 2a adds, what it replaces in part, and the marker it drops (artist
model phase 4.3 PR 2a; SPEC S1, S2, S7, E1, E2, E5, D9, D13, D15, D16, D17).

AUD-R121 (reserved on master by PR #309, 2026-12-27, D17) holds 2a's song matching through
links: one song-candidate rule for a matched name (same-name files stay candidates; a file
reached only through a link displaces one only with a strictly higher score, and a tie goes to
review), Step B over every linked MBID, and D13: a link reopens the name's undecided songs in
every playlist, and song matching is queued for the playlists that play them. It records
Lance's rulings of 2026-12-27 by their labels ("Ask me first (Recommended)", "Two PRs
(Recommended)", "Yes, open it (Recommended)") and says which picks were the coordinator's
(asks 2, 3, 4 and 6, section (j), and ask 5's overruling), so that they read as the
coordinator's, which Lance may overrule, and not as Lance's. It refers to Lance as they. It
states D9 (the queue's mask follows current links), and ARCHITECTURE.md says so too.

It replaces three rulings in part, which keep their words: AUD-R028 (Step B's one artist MBID),
AUD-R029 (what rewinds a song: a link now does too) and AUD-R120 (its "no linker write rewinds
songs", correction 1). AUD-R040's two 4.3 check files now exist, and since phase 4.4 PR 1 its
4.4 one too, so its "check pending" is gone.

The phrases pinned are short on purpose: the ruling's words are the build's, and this test
checks only that each ruled point is there.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "audit" / "rulings.jsonl"
PRONOUN = re.compile(r"\b(?:he|him|his)\b", re.IGNORECASE)


def _ledger() -> dict[str, dict[str, Any]]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    return {entry["id"]: entry for entry in map(json.loads, lines)}


def _r121() -> dict[str, Any]:
    entry = _ledger().get("AUD-R121")
    assert entry is not None, "AUD-R121 is not in the ledger"
    return entry


def test_r121_is_active_and_follows_r120() -> None:
    ids = list(_ledger())
    entry = _r121()

    assert ids[ids.index("AUD-R120") + 1] == "AUD-R121"
    assert entry["status"] == "ACTIVE"
    assert entry["date"] >= "2026-12-27"
    assert {"AUD-R028", "AUD-R029", "AUD-R040", "AUD-R120"} <= set(entry["refs"])


@pytest.mark.parametrize(
    "phrase",
    [
        "D13",
        "every playlist",
        "manual_rejected",
        "strictly higher",
        "AMBIGUOUS_GAP",
        "REJECTED_FILE_ON_RECORD",
        "every linked MBID",
        "song_candidates",
        "song_rewind",
        "identity_matching_task",
        "no run id",
        "current links",
    ],
)
def test_r121_states_each_ruled_point(phrase: str) -> None:
    assert phrase in _r121()["ruling"]


@pytest.mark.parametrize(
    "label",
    ["Ask me first (Recommended)", "Two PRs (Recommended)", "Yes, open it (Recommended)"],
)
def test_r121_records_lances_rulings_by_their_labels(label: str) -> None:
    assert label in _r121()["rationale"]


def test_r121_says_which_picks_were_the_coordinators() -> None:
    rationale = _r121()["rationale"]

    assert "coordinator" in rationale
    for ask in ("ask 2", "ask 3", "ask 4", "ask 6", "section (j)", "ask 5"):
        assert ask in rationale, ask


@pytest.mark.parametrize("pick", ["L1", "L2", "L3"])
def test_r121_names_the_lock_reviews_picks_as_the_coordinators(pick: str) -> None:
    """The coordinator's lock review of 2026-12-27 (phase-4-3-pr2a-lock-rulings.md, T7) made
    three picks Lance may overrule, labelled apart from the plan check's ask numbers: L1 (a
    link-only file that is missing from disk is no candidate), L2 (a dropped link-only copy
    still counts against a link-only winner) and L3 (two linked acts tie across steps, also
    when every tied file is same-name). The rationale names each."""
    rationale = _r121()["rationale"]

    assert pick in rationale, pick


@pytest.mark.parametrize("field", ["ruling", "rationale"])
def test_r121_refers_to_lance_as_they(field: str) -> None:
    """Whole words only, any case (a sentence may start with "He"), so a word that merely
    contains "he" or "his" does not trip it."""
    found = PRONOUN.findall(_r121()[field])

    assert found == [], found


def test_architecture_says_the_queues_mask_follows_current_links() -> None:
    """D9: ARCHITECTURE.md gains a line that the queue's mask follows current links. The
    line is written after the lock, so this checks only that one paragraph names the queue
    and says "current links"."""
    text = (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    paragraphs = [" ".join(block.split()).lower() for block in re.split(r"\n\s*\n", text)]

    assert any("queue" in p and "current links" in p for p in paragraphs)


@pytest.mark.parametrize(
    "stale",
    ["No linker write rewinds songs", "PR 1 has no rewind on a linker link"],
)
def test_architecture_drops_pr1s_no_rewind_on_link_text(stale: str) -> None:
    """D13 (CLAUDE.md: "If the code and the note disagree, fix one of them in the same PR"):
    once a link reopens the name's songs, ARCHITECTURE.md no longer says a linker link
    rewinds nothing. Whitespace is normalized, so a re-wrapped copy of PR 1's sentence still
    trips it. Case is kept, so the doc may still quote R120's superseded "In PR 1 no linker
    write rewinds songs" as history (contract.md:387). The doc's wording is written after
    the lock: this pins only that PR 1's two sentences are gone (contract.md:378-380 and
    :393-394 pin only the D9 line and rule 3 among the docs; this is CLAUDE.md's code-and-note
    rule)."""
    text = (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    flat = " ".join(text.split())

    assert stale not in flat


def test_architecture_describes_the_rewind_on_link() -> None:
    """D13: one paragraph of ARCHITECTURE.md names the port the artist stage calls
    (``song_rewind``) and its method (``rewind_on_link``), so the note describes the rewind a
    link now makes (contract.md:73-74 names the field). Only those two identifiers are pinned
    (the wording is post-lock)."""
    text = (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    paragraphs = [" ".join(block.split()) for block in re.split(r"\n\s*\n", text)]

    assert any("rewind_on_link" in p and "song_rewind" in p for p in paragraphs)


@pytest.mark.parametrize("replaced", ["AUD-R028", "AUD-R029", "AUD-R120"])
def test_r121_replaces_three_rulings_in_part(replaced: str) -> None:
    assert any(item.startswith(f"{replaced} (in part)") for item in _r121()["supersedes"])


def test_r040_is_no_longer_pending() -> None:
    """AUD-R040's two 4.3 check files exist (test_one_candidate_rule.py and
    test_rejection_covers_work.py), and phase 4.4 PR 1 added its last one
    (test_wave_through_artists.py), so its marker is gone."""
    ruling = _ledger()["AUD-R040"]["ruling"]

    assert ruling.endswith("tests/services/test_wave_through_artists.py (4.4).")
    assert "check pending" not in ruling
    for path in (
        "tests/services/test_one_candidate_rule.py",
        "tests/services/test_rejection_covers_work.py",
        "tests/services/test_wave_through_artists.py",
    ):
        assert (ROOT / path).is_file(), path
