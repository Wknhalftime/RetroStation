"""Check 1, attribution: claims of Lance's approval in code, and in rulings against the SPECs."""

from __future__ import annotations

from scripts.drift.attribution import code_claims, coordinator_readings, ruling_claims
from scripts.drift.findings import CheckKind, Severity
from scripts.drift.specs import SpecDoc
from tests.fakes.drift_tree import FakeTree
from tests.scripts.drift.helpers import ledger_line, rulings


def _spec(name: str, *lines: str) -> SpecDoc:
    from scripts.drift.specs import phase_of

    phase = phase_of(name)
    assert phase is not None
    return SpecDoc(name, phase, lines, ())


# --- code ----------------------------------------------------------------------------------------


def test_a_design_value_credited_to_lance_with_no_quote_is_a_flag() -> None:
    tree = FakeTree(
        {
            "backend/services/limits.py": (
                '"""The caps. They are the budget Lance approved, not a setting."""\nCAP = 2600\n'
            )
        }
    )
    (finding,) = code_claims(tree)
    assert finding.check is CheckKind.ATTRIBUTION
    assert finding.severity is Severity.FLAG
    assert finding.path == "backend/services/limits.py:1"
    assert "budget Lance approved" in finding.summary


def test_a_claim_quoting_lances_words_is_info() -> None:
    tree = FakeTree(
        {"backend/a.py": '# The order Lance approved ("Payoff first", 2026-11-21).\nX = 1\n'}
    )
    (finding,) = code_claims(tree)
    assert finding.severity is Severity.INFO
    assert finding.path == "backend/a.py:1"


def test_the_line_counts_from_the_start_of_a_docstring() -> None:
    tree = FakeTree({"backend/a.py": 'X = 1\n"""One.\n\nTwo: Lance ruled it so."""\n'})
    (finding,) = code_claims(tree)
    assert finding.path == "backend/a.py:4"


def test_lance_as_the_user_at_run_time_is_not_a_claim() -> None:
    tree = FakeTree(
        {
            "backend/routers/works.py": (
                'def merge() -> None:\n    """Merge with the air-play changes Lance approved."""\n'
            ),
            "backend/domain/merges.py": '"""Whether Lance approved it."""\n',
        }
    )
    assert code_claims(tree) == []


def test_a_condition_on_a_ruling_is_not_a_claim() -> None:
    tree = FakeTree({"backend/a.py": "# Nothing runs until Lance ruled on the caps.\n"})
    assert code_claims(tree) == []


def test_architecture_md_is_read_line_by_line() -> None:
    tree = FakeTree({"ARCHITECTURE.md": "# Fill\n\nThe caps Lance approved stay in code.\n"})
    (finding,) = code_claims(tree)
    assert finding.path == "ARCHITECTURE.md:3"


def test_test_files_and_the_checkers_own_files_are_not_read() -> None:
    tree = FakeTree(
        {
            "tests/test_a.py": "# the budget Lance approved\n",
            "scripts/drift/attribution.py": "# the budget Lance approved\n",
        }
    )
    assert code_claims(tree) == []


# --- rulings -------------------------------------------------------------------------------------

_FILL_SPEC = "2026-10-28-musicbrainz-fill-phase-4-1-spec.md"


def test_a_ruling_crediting_lance_is_listed_as_info() -> None:
    ledger = rulings(
        ledger_line("AUD-R009", "PR B lands first.", rationale="Lance chose PR B first."),
        ledger_line("AUD-R010", "No async layer yet.", rationale="Found in pass 6."),
    )
    (finding,) = ruling_claims(ledger, [])
    assert (finding.ruling_id, finding.severity) == ("AUD-R009", Severity.INFO)
    assert finding.path == "audit/rulings.jsonl:1"
    assert "Lance chose PR B first" in finding.summary


def test_a_ruling_citing_ids_the_spec_marks_as_the_coordinators_reading_is_a_flag() -> None:
    spec = _spec(
        _FILL_SPEC,
        "# Fill",
        "**The caps (the coordinator's reading of D5, from the builder's proposal):** 2,600.",
    )
    ledger = rulings(
        ledger_line("AUD-R091", "Cache fill, phase 4.1 PR 2 (D3, D5): payoff 2,600 per run.")
    )
    (finding,) = ruling_claims(ledger, coordinator_readings([spec]))
    assert (finding.ruling_id, finding.severity) == ("AUD-R091", Severity.FLAG)
    assert f"{_FILL_SPEC}:2 (D5:" in finding.summary


def test_the_sentence_before_the_marker_names_the_ids_it_covers() -> None:
    spec = _spec(
        "2026-10-28-work-merges-phase-3b-spec.md",
        "**Status:** Its scope check ruled D55–D58 the same day; the coordinator took the "
        "mechanics as recommended (Undo deletes the pair).",
    )
    ledger = rulings(ledger_line("AUD-R089", "Keep apart (phase 3b PR 5c, SPEC D40, D57)."))
    (finding,) = ruling_claims(ledger, coordinator_readings([spec]))
    assert finding.severity is Severity.FLAG
    assert "D57" in finding.summary


def test_a_ruling_that_credits_the_coordinator_for_those_ids_is_not_flagged() -> None:
    spec = _spec(_FILL_SPEC, "The caps (the coordinator's reading of D5) per run.")
    ledger = rulings(
        ledger_line(
            "AUD-R091",
            "Phase 4.1 caps (D5). The coordinator set D5's caps from the builder's count.",
        )
    )
    assert [f.severity for f in ruling_claims(ledger, coordinator_readings([spec]))] == []


def test_a_coordinator_sentence_naming_other_ids_does_not_disclose_these() -> None:
    spec = _spec(_FILL_SPEC, "The caps (the coordinator's reading of D5) per run.")
    ledger = rulings(
        ledger_line(
            "AUD-R091",
            "Phase 4.1 caps (D5). The coordinator read the search words (D7) from the notes.",
        )
    )
    (finding,) = ruling_claims(ledger, coordinator_readings([spec]))
    assert finding.severity is Severity.FLAG


def test_a_reading_that_applies_a_ruled_id_does_not_mark_that_id() -> None:
    spec = _spec(_FILL_SPEC, "The coordinator's reading, applying D10: a refusal is no miss.")
    ledger = rulings(ledger_line("AUD-R093", "Phase 4.1 pause (D10)."))
    assert ruling_claims(ledger, coordinator_readings([spec])) == []


def test_a_reading_in_another_phase_does_not_count() -> None:
    spec = _spec(_FILL_SPEC, "The caps (the coordinator's reading of D5) per run.")
    ledger = rulings(ledger_line("AUD-R076", "Credit picks, phase 3a PR 3 (D5)."))
    assert ruling_claims(ledger, coordinator_readings([spec])) == []


def test_a_superseded_ruling_is_not_checked() -> None:
    ledger = rulings(
        ledger_line("AUD-R007", "Order.", status="SUPERSEDED", rationale="Lance chose it.")
    )
    assert ruling_claims(ledger, []) == []
