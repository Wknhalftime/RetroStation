"""Check 2, untested promises: rulings' named checks, and SPEC rows no test pins."""

from __future__ import annotations

from scripts.drift.findings import CheckKind, Severity
from scripts.drift.promises import page_names, ruling_promises, spec_promises
from scripts.drift.specs import load_specs
from tests.fakes.drift_tree import FakeTree
from tests.scripts.drift.helpers import ledger_line, rulings

# --- rulings -------------------------------------------------------------------------------------


def test_a_named_check_missing_from_the_tree_is_a_flag() -> None:
    ledger = rulings(
        ledger_line("AUD-R083", "Retired. Check: tests/test_a.py (0c), tests/test_b.py (3b).")
    )
    tree = FakeTree({"tests/test_a.py": ""})
    (finding,) = ruling_promises(ledger, tree)
    assert (finding.check, finding.severity) == (CheckKind.UNTESTED_PROMISE, Severity.FLAG)
    assert finding.ruling_id == "AUD-R083"
    assert "tests/test_b.py (3b)" in finding.summary
    assert "tests/test_a.py" not in finding.summary


def test_a_missing_check_whose_phase_is_pending_is_expected() -> None:
    ledger = rulings(
        ledger_line(
            "AUD-R037",
            "Links. Check: tests/test_a.py (1b), tests/test_b.py (4.4); check pending: 4.",
        )
    )
    assert ruling_promises(ledger, FakeTree({"tests/test_a.py": ""})) == []


def test_a_named_test_function_must_be_defined_in_its_file() -> None:
    ledger = rulings(ledger_line("AUD-R1", "X. Check: tests/test_a.py::test_kept (1a)."))
    present = FakeTree({"tests/test_a.py": "def test_kept() -> None:\n    pass\n"})
    renamed = FakeTree({"tests/test_a.py": "def test_other() -> None:\n    pass\n"})
    assert ruling_promises(ledger, present) == []
    (finding,) = ruling_promises(ledger, renamed)
    assert "test_a.py::test_kept" in finding.summary


def test_an_active_ruling_naming_no_check_is_unpinned_info() -> None:
    ledger = rulings(
        ledger_line("AUD-R009", "PR B lands first."),
        ledger_line("AUD-048", "A fix.", status="ACTIVE-fixed"),
    )
    (finding,) = ruling_promises(ledger, FakeTree())
    assert (finding.ruling_id, finding.severity) == ("AUD-R009", Severity.INFO)
    assert "names no check" in finding.summary


def test_a_glob_names_no_file_to_look_for() -> None:
    ledger = rulings(ledger_line("AUD-R1", "X. Check: docs/tla/*.cfg."))
    assert ruling_promises(ledger, FakeTree()) == []


# --- SPEC rows -----------------------------------------------------------------------------------

_SPEC = "2026-10-28-performances-phase-3a-spec.md"
_HEADER = "| ID | Question | Recommendation | Why | Otherwise |\n|---|---|---|---|---|\n"
_REQUIREMENTS = "| ID | The finished feature… | Proved by |\n|---|---|---|\n"


def _specs(text: str) -> FakeTree:
    return FakeTree({_SPEC: text})


def test_a_decision_row_no_test_cites_is_unpinned_info() -> None:
    specs = load_specs(_specs(_HEADER + "| D4 | Which lines? | Every matched line. | x | y |\n"))
    tree = FakeTree({"tests/test_a.py": '"""Phase 3a PR 1 (SPEC D2)."""\n'})
    (finding,) = spec_promises(specs, tree)
    assert finding.severity is Severity.INFO
    assert finding.path == f"{_SPEC}:3"
    assert "SPEC 3a D4: no test pins it" in finding.summary


def test_a_decision_row_a_test_cites_by_phase_and_id_is_pinned() -> None:
    specs = load_specs(_specs(_HEADER + "| D4 | Which lines? | Every matched line. | x | y |\n"))
    tree = FakeTree({"tests/test_a.py": '"""Credit picks (phase 3a PR 3, SPEC S8, D3-D4)."""\n'})
    assert spec_promises(specs, tree) == []


def test_a_page_the_row_names_but_its_tests_never_mention_is_info() -> None:
    row = "| D5 | What happens? | Released, and goes back on Credit picks. | x | y |\n"
    specs = load_specs(_specs(_HEADER + row))
    tree = FakeTree(
        {
            "frontend/src/pages/library/CreditPicks.tsx": "",
            "tests/test_writers.py": (
                '"""Writers keep performances (phase 3a, SPEC E3, D5)."""\n'
                "from tests.integration import credit_picks_seed as cp\n"
            ),
        }
    )
    (finding,) = spec_promises(specs, tree)
    assert finding.severity is Severity.INFO
    assert "3a D5: names credit picks" in finding.summary
    assert "tests/test_writers.py" in finding.summary


def test_a_test_naming_the_page_pins_that_part() -> None:
    row = "| D5 | What happens? | Released, and goes back on Credit picks. | x | y |\n"
    specs = load_specs(_specs(_HEADER + row))
    tree = FakeTree(
        {
            "frontend/src/pages/library/CreditPicks.tsx": "",
            "tests/test_writers.py": '"""Phase 3a D5: a released line is a Credit pick again."""\n',
        }
    )
    assert spec_promises(specs, tree) == []


def test_proved_by_tests_missing_are_listed_once_per_spec() -> None:
    rows = (
        "| S8 | Proposals. | `tests/tasks/test_picks.py` (with `::test_version_lines`) |\n"
        "| S9 | A page. | `tests/routers/test_page.py` |\n"
    )
    specs = load_specs(_specs(_REQUIREMENTS + rows))
    tree = FakeTree({"tests/tasks/test_picks.py": "def test_other() -> None: ...\n"})
    (finding,) = spec_promises(specs, tree)
    assert finding.severity is Severity.INFO
    assert finding.path == _SPEC
    assert "2 Proved-by tests are not in this tree" in finding.summary
    assert "S8 tests/tasks/test_picks.py::test_version_lines" in finding.summary
    assert "S9 tests/routers/test_page.py" in finding.summary


def test_a_bare_proved_by_file_name_is_found_anywhere() -> None:
    rows = "| E1 | No MBID | `test_build_task.py::test_untagged` |\n"
    specs = load_specs(_specs(_REQUIREMENTS.replace("The finished feature…", "When…") + rows))
    tree = FakeTree({"tests/tasks/test_build_task.py": "def test_untagged() -> None: ...\n"})
    assert spec_promises(specs, tree) == []


def test_a_frontend_proof_is_checked_by_its_file() -> None:
    rows = "| S9 | A page. | `frontend/src/pages/library/CreditPicks.test.tsx::apply` |\n"
    specs = load_specs(_specs(_REQUIREMENTS + rows))
    tree = FakeTree({"frontend/src/pages/library/CreditPicks.test.tsx": "it('applies')\n"})
    assert spec_promises(specs, tree) == []


def test_a_phase_no_test_proves_or_cites_is_not_built_here() -> None:
    rows = "| S1 | Grouped queue. | `tests/routers/test_queue.py` |\n"
    tree = FakeTree({"2026-10-28-resolution-center-phase-5-spec.md": _REQUIREMENTS + rows})
    (finding,) = spec_promises(load_specs(tree), FakeTree())
    assert finding.path == "2026-10-28-resolution-center-phase-5-spec.md"
    assert "Phase 5: no test in this tree proves or cites it" in finding.summary


def test_page_names_come_from_the_page_files() -> None:
    tree = FakeTree(
        {
            "frontend/src/pages/library/CreditPicks.tsx": "",
            "frontend/src/pages/library/CreditPicks.test.tsx": "",
            "frontend/src/pages/settings/Settings.tsx": "",
        }
    )
    assert page_names(tree) == ["credit picks"]
