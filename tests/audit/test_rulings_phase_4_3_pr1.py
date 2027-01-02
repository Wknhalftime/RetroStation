"""The rulings phase 4.3 PR 1 adds, what they replace in part, and the marker they drop (artist
model phase 4.3 PR 1: the retirements; SPEC S6, S8, S9, D1, D2, D7, D8, D10; C70, AUD-R045).

AUD-R109 to AUD-R119 each retire one group of names (D10: one ruling per group), in AUD-R045's
words: retired in phase 4.3, do not recreate, with the reason and the check, which is the 0c
scan and the 4.3 test of rows (``tests/test_retired_names_phase_4_3.py``). AUD-R120 holds PR 1's
behaviour: the artist stage is the linker, always, and it writes only while the harness gate
holds (D1); otherwise it records its decisions, writes nothing else, and the names stay pending,
so song matching decides their lines by name (ask 1, option A). Its text also records R-1
(2026-12-24): a rejected name's song that would auto-match is held for review, and the hold is
sticky.

Five older rulings keep their words and are replaced in part (as AUD-R096 did to AUD-R095):
AUD-R072's clause on a mapping rule's answer (by AUD-R109), AUD-R090's (3) and AUD-R105's
artist-stage hold (by AUD-R112), AUD-R026's clause on the old stage's fuzzy pass (by AUD-R115)
and AUD-R096's setting, its modes and its dry run's flag (by AUD-R117, AUD-R118 and AUD-R120).
AUD-R117 records correction 9: ``PUT /settings/{key}`` can store the retired key again, and
nothing reads it.

``tests/integration/test_deferred_retry_retired_pg.py`` now exists, so AUD-R038's "check
pending: 4.3" drops.

Master reserved AUD-R109 to AUD-R120 for the artist model (master PR #302), then AUD-R121 and
AUD-R122 (master PR #309, 2026-12-27: phase 4.3 PR 2's two rulings, SPEC D17), then AUD-R123
to AUD-R126 (master PR #332, 2026-12-31: phase 4.4's re-checks and additions, and the main
copy a song merge keeps), then AUD-R127 to AUD-R138 (master PR #337, 2027-01-01: phase 5's
Resolution Center and shared artist names), so this branch's ARCHITECTURE.md rule 3 reads as
master's does, line for line, and AUD-R120 is followed only by those eighteen, in order, as far
as they exist (these two checks moved here from AUD-R108's audit test; relocked in phase 4.3
PR 2a, which adds AUD-R121, in phase 4.4 PR 1, which adds AUD-R123, and in phase 5 PR 1, which
adds AUD-R127).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "audit" / "rulings.jsonl"
ARCHITECTURE = ROOT / "ARCHITECTURE.md"

RULE_3 = [
    "3. **Decisions live in `audit/rulings.jsonl`.** A ruling left PROPOSED for more than a "
    "week is",
    "   treated as rejected. AUD-R032 to AUD-R099 are reserved for the artist model, which reaches",
    "   master in one merge and adds rulings in each phase. AUD-R105 to AUD-R108 are the artist",
    "   model's too (the MusicBrainz client obeying Retry-After, the cache fill's adaptive waits,",
    "   lookups that read the local MusicBrainz copy first, and the cache fill's name searches "
    "that",
    "   read the local search service first). AUD-R109 to AUD-R120 are the artist model's too "
    "(phase",
    "   4.3's retirements of the old artist stage and the mapping-rule table, and the always-on",
    "   linker). AUD-R121 and AUD-R122 are the artist model's too (phase 4.3's song matching",
    "   through links, and the performance a match stores). AUD-R123 to AUD-R126 are the artist",
    "   model's too (phase 4.4's re-checks and additions, and the main copy a song merge keeps).",
    "   AUD-R127 to AUD-R138 are the artist model's too (phase 5's Resolution Center and shared "
    "artist",
    "   names), so the next ruling on master is AUD-R139.",
]

RETIREMENTS = [f"AUD-R{n}" for n in range(109, 120)]
# Each ruling replaced in part, as it stood at 7539e5bd: the sha256 of its parsed entry,
# dumped with sorted keys (so the line's own bytes and endings don't matter).
REPLACED_IN_PART = {
    "AUD-R026": "da256ff388e6c33124bb90ed507de924571222922eedce8eceb5562159a1c5af",
    "AUD-R072": "b412e97b57f8eb08ecccdb4e876f469af68bccd419b80433a753bc54943eefa0",
    "AUD-R090": "b29008bd0ba530f47df85f1977576e832eb5bf85a39b6fa9aa860d6a9c5f04b1",
    "AUD-R096": "6e31a46d55555b2a4984ac6113a8c15a81650e77304f4d61e0229a5ee938f688",
    "AUD-R105": "8b3a456b1a889699ad9b915ad28aabc5498478f6299d2cf0b8dcd4928f5ed83c",
}
WORDS = "Retired in phase 4.3, do not recreate"
CHECK = "Check: tests/test_retired_names.py (0c), tests/test_retired_names_phase_4_3.py (4.3)."
R120_CHECK = (
    "Check: tests/services/test_linker_always_on.py (4.3),"
    " tests/integration/test_linker_always_on_pg.py (4.3),"
    " tests/integration/test_deferred_retry_retired_pg.py (4.3),"
    " tests/integration/test_mapping_rules_retired_pg.py (4.3),"
    " tests/test_retired_names_phase_4_3.py (4.3)."
)

# Each older ruling a 4.3 ruling replaces in part, named first in one of its supersedes entries.
SUPERSEDES = {
    "AUD-R109": ["AUD-R072"],
    "AUD-R110": [],
    "AUD-R111": [],
    "AUD-R112": ["AUD-R090", "AUD-R105"],
    "AUD-R113": [],
    "AUD-R114": [],
    "AUD-R115": ["AUD-R026"],
    "AUD-R116": [],
    "AUD-R117": ["AUD-R096"],
    "AUD-R118": ["AUD-R096"],
    "AUD-R119": [],
    "AUD-R120": ["AUD-R096"],
}


def _ledger() -> dict[str, dict[str, Any]]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    return {e["id"]: e for e in map(json.loads, lines) if e}


def _ruling(ruling_id: str) -> dict[str, Any]:
    return dict(_ledger()[ruling_id])


@pytest.mark.parametrize("ruling_id", RETIREMENTS)
def test_each_retirement_follows_r045(ruling_id: str) -> None:
    ruling = _ruling(ruling_id)

    assert ruling["status"] == "ACTIVE"
    assert "AUD-R045" in ruling["refs"]
    assert ruling["ruling"].startswith(WORDS), ruling["ruling"][:80]
    assert ruling["ruling"].endswith(CHECK)
    assert "phase 4.3" in ruling["rationale"]


def test_r117_says_the_key_can_be_stored_again_and_nothing_reads_it() -> None:
    """Correction 9: PUT /settings/{key} can re-create the retired row, which is harmless."""
    ruling = _ruling("AUD-R117")["ruling"]

    assert "PUT /settings/{key}" in ruling
    assert "nothing reads it" in ruling


def test_r120_settles_the_linker_always_on() -> None:
    ruling = _ruling("AUD-R120")

    assert ruling["status"] == "ACTIVE"
    assert {"AUD-R038", "AUD-R096"} <= set(ruling["refs"])
    assert ruling["ruling"].endswith(R120_CHECK)
    for words in (
        "always",
        "harness",
        "thresholds",
        "linker_decisions",
        "pending",
        "Tier 2",
        "DEFERRED_RETRY",
        "0061",
        "no linker write rewinds songs",
        "#222",
        "D13",
    ):
        assert words in ruling["ruling"], words
    for words in ("D1", "D8", "option A", "2026-12-22"):
        assert words in ruling["rationale"], words


def test_r120_records_r_1_before_its_check() -> None:
    """Phase 4.3 R-1 (Lance, 2026-12-24: "Hold for review", then "Do the recommended") is
    recorded by amending AUD-R120's text, not by a new number: the hold, its two statuses, that
    it is sticky and how it ends, all before the check, which stays as it was."""
    ruling = _ruling("AUD-R120")
    text = ruling["ruling"]
    r_1 = text[: text.index("Check: ")]

    assert text.endswith(R120_CHECK)
    for words in (
        '"Hold for review"',
        '"Do the recommended"',
        "2026-12-24",
        "auto_rejected",
        "manual_rejected",
        "NAME_REJECTED",
        "sticky",
        "A manual match releases it at once",
        "PR 2 adds it, D13",
        "The name itself is not held",
        "rollback_0061 clears the NAME_REJECTED reason",
    ):
        assert words in r_1, words
    for words in ('"Hold for review"', '"Do the recommended"', "2026-12-24"):
        assert words in ruling["rationale"], words


def test_r120_records_lances_follow_up_r_1_rulings_before_its_check() -> None:
    """Lance's rulings of 2026-12-24 on the R-1 follow-ups, through the coordinator, the option
    labels quoted: the Reject confirmation's copy (1), TitlePanel's songs matched by hand (2),
    with the Unmatch it offers, which Lance's ruling of 2026-12-26 keeps reachable once the last
    held song is approved (the undo gap, "Yes, in the fold"), and the two actions that could
    end the hold (3a, 3b), 3a extending AUD-R029's likely rule. All before the check."""
    ruling = _ruling("AUD-R120")
    text = ruling["ruling"]
    r_1 = text[: text.index("Check: ")]

    assert text.endswith(R120_CHECK)
    for words in (
        '"Keep it, fix the copy (Recommended)"',
        '"Show approved ones too (Recommended)"',
        'approving the last of them leaves the name, and that Unmatch, behind "Show N artists'
        ' with no likely match"',
        '"Yes, in the fold"',
        "tests/routers/test_queue_approved_held_songs.py",
        '"Keep the hold (Recommended)"',
        '"Yes, Unmatch ends it (Recommended)"',
        "missing file keeps it held",
        "counting it as likely as AUD-R029 counts LIBRARY_FILE_REMOVED",
        "Unmatch on the name ends the hold",
    ):
        assert words in r_1, words
    assert "AUD-R029" in ruling["refs"]
    for words in ("3a", "3b", "2026-12-24", "2026-12-26"):
        assert words in ruling["rationale"], words


@pytest.mark.parametrize(("ruling_id", "older"), sorted(SUPERSEDES.items()))
def test_each_4_3_ruling_replaces_only_its_older_rulings_in_part(
    ruling_id: str, older: list[str]
) -> None:
    entries = _ruling(ruling_id)["supersedes"]

    assert [e.split(" ", 1)[0] for e in entries] == older
    assert all(e.split(" ", 2)[1] == "(in" and "(in part)" in e for e in entries), entries


def test_the_rulings_replaced_in_part_keep_their_words() -> None:
    """Replaced in part, never rewritten: each stays ACTIVE, keeps its own check, and reads
    word for word as it did at 7539e5bd (its parsed entry's digest is unchanged)."""
    ledger = _ledger()

    for older, digest in REPLACED_IN_PART.items():
        assert ledger[older]["status"] == "ACTIVE", older
        canonical = json.dumps(ledger[older], sort_keys=True, ensure_ascii=False)
        assert hashlib.sha256(canonical.encode("utf-8")).hexdigest() == digest, older
    assert (
        "Check: tests/services/test_linker_writes_evidence.py (4.2)"
        in (ledger["AUD-R096"]["ruling"])
    )


def test_r111_records_the_artist_stages_summary_event_going() -> None:
    """The old stage's mb_task_summary event (task_type artist_matching) goes with it, and
    the ledger says so (the coordinator's review, U3)."""
    rationale = _ruling("AUD-R111")["rationale"]

    assert "mb_task_summary" in rationale
    assert "artist_matching" in rationale


def test_r038_is_no_longer_pending() -> None:
    """S9 as D8 redefines it: no name is deferred any more, and its 4.3 check exists."""
    ruling = _ruling("AUD-R038")["ruling"]

    assert ruling.endswith("tests/integration/test_deferred_retry_retired_pg.py (4.3).")
    assert "check pending" not in ruling


def test_r120_is_followed_only_by_the_rulings_master_reserved() -> None:
    """After AUD-R120 come only the rulings master reserved for the artist model: AUD-R121 and
    AUD-R122 (#309, D17), AUD-R123 to AUD-R126 (#332), then AUD-R127 to AUD-R138 (#337). Each
    once, in order; one may still be missing while a later one is there, as phase 4.4's and
    phase 5's PRs land in their own order."""
    reserved = [f"AUD-R{n}" for n in range(121, 139)]
    ids = [json.loads(line)["id"] for line in LEDGER.read_text(encoding="utf-8").splitlines()]
    after = ids[ids.index("AUD-R120") + 1 :]

    assert after == [ruling_id for ruling_id in reserved if ruling_id in after]


def test_rule_3_reads_as_masters() -> None:
    lines = ARCHITECTURE.read_text(encoding="utf-8").splitlines()
    [start] = [n for n, line in enumerate(lines) if line.startswith("3. **Decisions live in")]

    assert lines[start : start + len(RULE_3)] == RULE_3
    assert not lines[start + len(RULE_3)].startswith("   ")  # nothing more in the item
