"""The ledger reader: records, and each ruling's check clause."""

from __future__ import annotations

import pytest

from scripts.drift.ledger import LedgerError, NamedCheck, check_clause, parse_ledger
from scripts.drift.text import decision_ids, phase_covers, sentences
from tests.scripts.drift.helpers import ledger_line, rulings


def test_parse_keeps_fields_and_line_numbers() -> None:
    parsed = rulings(ledger_line("AUD-R001", "One."), "", ledger_line("AUD-R002", "Two."))
    assert [(r.id, r.line, r.active) for r in parsed] == [
        ("AUD-R001", 1, True),
        ("AUD-R002", 3, True),
    ]


def test_parse_rejects_a_record_missing_a_field() -> None:
    with pytest.raises(LedgerError, match="line 1: ruling"):
        parse_ledger('{"id": "AUD-R1", "status": "ACTIVE", "date": "x", "rationale": ""}')


def test_parse_rejects_text_that_is_not_json() -> None:
    with pytest.raises(LedgerError, match="line 1"):
        parse_ledger("not json")


def test_check_clause_reads_phase_tags_tests_and_pending() -> None:
    (ruling,) = rulings(
        ledger_line(
            "AUD-R044",
            "Deploys. Check: tests/test_a.py (0a), tests/scripts/test_gate.py::test_copy (0b), "
            "tests/test_c.py (7); check pending: 0b, 7.",
        )
    )
    clause = check_clause(ruling)
    assert clause.checks == (
        NamedCheck("tests/test_a.py", None, "0a"),
        NamedCheck("tests/scripts/test_gate.py", "test_copy", "0b"),
        NamedCheck("tests/test_c.py", None, "7"),
    )
    assert clause.pending == ("0b", "7")


def test_check_clause_keeps_a_note_in_brackets_as_no_phase() -> None:
    (ruling,) = rulings(ledger_line("AUD-R104", "Pacing. Check: docs/tla/M.tla (MC_*.cfg)."))
    assert check_clause(ruling).checks == (NamedCheck("docs/tla/M.tla", None, None),)


def test_check_clause_reads_the_plural_form_and_dotted_phases() -> None:
    (ruling,) = rulings(
        ledger_line(
            "AUD-R100", "Scoring. Checks: tests/a.py, tests/b.py (4.2); check pending: 4.2."
        )
    )
    clause = check_clause(ruling)
    assert [c.path for c in clause.checks] == ["tests/a.py", "tests/b.py"]
    assert clause.pending == ("4.2",)


def test_a_ruling_with_no_check_has_an_empty_clause() -> None:
    (ruling,) = rulings(ledger_line("AUD-R009", "PR B lands first."))
    clause = check_clause(ruling)
    assert clause.checks == ()
    assert clause.pending == ()


def test_decision_ids_spell_out_ranges_with_either_dash() -> None:
    assert decision_ids("D55–D58 and S3-S4, R-f") == {
        "D55",
        "D56",
        "D57",
        "D58",
        "S3",
        "S4",
        "R-f",
    }


def test_phase_covers_minor_and_lettered_phases() -> None:
    assert phase_covers("4", "4.3")
    assert phase_covers("0", "0a")
    assert not phase_covers("4", "40")
    assert not phase_covers("4.1", "4")


def test_sentences_split_before_a_digit_led_sentence() -> None:
    assert sentences("Retired: a. 3a's D8 counted it.") == ["Retired: a.", "3a's D8 counted it."]
