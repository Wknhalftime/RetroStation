"""Check 4, ledger hygiene: retirements with no supersedes, and stale "check pending"."""

from __future__ import annotations

from scripts.drift.findings import CheckKind, Severity
from scripts.drift.hygiene import missing_supersedes, retired_names, stale_pending
from tests.fakes.drift_tree import FakeTree
from tests.scripts.drift.helpers import ledger_line, rulings

_OLD = ledger_line(
    "AUD-R051",
    "Retired in phase 0c, do not recreate: work_move_service.realign_match_works. "
    "Every move takes a file's matches with it (matches.move_to_work, place_ungrouped_file).",
)
_NEW = ledger_line(
    "AUD-R083",
    "matches.work_id is retired, with idx_matches_work_id and the match repository's "
    "move_to_work (phase 3b PR 5b, SPEC S7). Retired in phase 3b, do not recreate. "
    "Check: tests/test_retired_names.py (0c).",
)


def test_retired_names_come_from_the_retirement_lists() -> None:
    (ruling,) = rulings(_NEW)
    assert retired_names(ruling) == ["matches.work_id", "idx_matches_work_id", "move_to_work"]


def test_retired_names_leave_out_possessives_objects_and_brackets() -> None:
    (ruling,) = rulings(
        ledger_line(
            "AUD-R077",
            "Retired in phase 3b, do not recreate: choose_performance's work_artist keyword, "
            "with its feeder (WorkCredits.artist_id), and the write of a song to auto_rejected. "
            "3a's D8 counted choose_performance's keyword.",
        )
    )
    assert retired_names(ruling) == ["work_artist"]


def test_an_older_ruling_still_describing_retired_code_is_a_flag() -> None:
    (finding,) = missing_supersedes(rulings(_OLD, _NEW), FakeTree())
    assert (finding.check, finding.severity) == (CheckKind.LEDGER_HYGIENE, Severity.FLAG)
    assert finding.ruling_id == "AUD-R083"
    assert finding.path == "audit/rulings.jsonl:2"
    assert "retires move_to_work, which AUD-R051 (ACTIVE) still describes" in finding.summary


def test_a_retirement_with_supersedes_set_is_not_flagged() -> None:
    new = ledger_line(
        "AUD-R083", "matches.work_id is retired, with move_to_work.", supersedes=["AUD-R051"]
    )
    assert missing_supersedes(rulings(_OLD, new), FakeTree()) == []


def test_a_sentence_announcing_the_removal_is_not_a_live_mention() -> None:
    old = ledger_line("AUD-R035", "Rows stay, unread, until phase 1c drops matches.work_id.")
    assert missing_supersedes(rulings(old, _NEW), FakeTree()) == []


def test_a_later_ruling_is_not_checked_against_an_earlier_retirement() -> None:
    assert missing_supersedes(rulings(_NEW, _OLD), FakeTree()) == []


def test_architecture_lines_still_naming_retired_code_are_info() -> None:
    tree = FakeTree(
        {
            "ARCHITECTURE.md": (
                "- a match on the work (`matches.work_id`);\n"
                "- `matches.work_id` is gone (0055).\n"
                "| `idx_matches_work_id` | none | 3b | AUD-R083 |\n"
            )
        }
    )
    (finding,) = missing_supersedes(rulings(_NEW), tree)
    assert (finding.severity, finding.path) == (Severity.INFO, "ARCHITECTURE.md:1")
    assert "Still names matches.work_id" in finding.summary


def test_a_pending_phase_whose_checks_all_exist_is_stale() -> None:
    ruling = ledger_line(
        "AUD-R044",
        "Deploys. Check: tests/test_lint.py (0a), tests/scripts/test_gate.py (0b), "
        "tests/scripts/test_cutover.py (7); check pending: 0b, 7.",
    )
    tree = FakeTree({"tests/test_lint.py": "", "tests/scripts/test_gate.py": ""})
    (finding,) = stale_pending(rulings(ruling), tree)
    assert (finding.check, finding.severity) == (CheckKind.LEDGER_HYGIENE, Severity.FLAG)
    assert 'still says "check pending: 0b"' in finding.summary
    assert "tests/scripts/test_gate.py" in finding.summary


def test_a_pending_phase_with_no_tagged_check_is_not_judged() -> None:
    ruling = ledger_line("AUD-R1", "X. Check: tests/test_a.py (1a); check pending: 5.")
    assert stale_pending(rulings(ruling), FakeTree({"tests/test_a.py": ""})) == []
