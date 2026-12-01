"""Check 3, claimed reuse: a docstring says a function applies another module's rule."""

from __future__ import annotations

from scripts.drift.findings import CheckKind, Severity
from scripts.drift.reuse import claimed_reuse
from tests.fakes.drift_tree import FakeTree

_PAGES = (
    '"""Unmapped versions: the Library page of every unmapped version text."""\n'
    "from backend.domain.version_rules import reads_as_version\n"
    "def page() -> None:\n"
    "    reads_as_version()\n"
)
_RULES = (
    '"""What each version text reads as."""\n'
    "from backend.domain.reader import read_version\n"
    "def reads_as_version() -> bool:\n"
    "    return read_version() != 0\n"
)
_READER = '"""The log reader."""\ndef read_version() -> int:\n    return 0\n'


def _tree(picks: str) -> FakeTree:
    return FakeTree(
        {
            "backend/routers/versions.py": _PAGES,
            "backend/domain/version_rules.py": _RULES,
            "backend/domain/reader.py": _READER,
            "backend/domain/picks.py": picks,
        }
    )


def test_a_phrase_claim_whose_modules_the_function_never_calls_is_a_flag() -> None:
    picks = (
        "from backend.domain.reader import read_version\n"
        "def names_a_version(text: str) -> bool:\n"
        '    """Whether the text reads as a version (2b\'s Unmapped page predicate)."""\n'
        "    return read_version() != 0\n"
    )
    (finding,) = claimed_reuse(_tree(picks))
    assert (finding.check, finding.severity) == (CheckKind.CLAIMED_REUSE, Severity.FLAG)
    assert finding.path == "backend/domain/picks.py:3"
    assert "names_a_version" in finding.summary
    assert "'Unmapped'" in finding.summary
    assert "backend.domain.reader" in finding.summary


def test_calling_a_function_of_a_module_the_page_imports_clears_the_claim() -> None:
    picks = (
        "from backend.domain.version_rules import reads_as_version\n"
        "def names_a_version(text: str) -> bool:\n"
        '    """Whether the text reads as a version (2b\'s Unmapped page predicate)."""\n'
        "    return reads_as_version()\n"
    )
    assert claimed_reuse(_tree(picks)) == []


def test_a_code_claim_the_function_never_refers_to_is_a_flag() -> None:
    picks = (
        'def plan() -> None:\n    """Groups as by ``read_version``\'s rule."""\n    return None\n'
    )
    (finding,) = claimed_reuse(_tree(picks))
    assert finding.severity is Severity.FLAG
    assert "never refers to read_version (defined in backend/domain/reader.py)" in (finding.summary)


def test_a_code_claim_the_function_refers_to_holds() -> None:
    picks = (
        "from backend.domain import reader\n"
        "def plan() -> int:\n"
        '    """Groups by ``read_version``\'s rule."""\n'
        "    return reader.read_version()\n"
    )
    assert claimed_reuse(_tree(picks)) == []


def test_a_claim_that_describes_rather_than_applies_is_info() -> None:
    picks = (
        "def plan() -> None:\n"
        '    """What ``read_version``\'s check finds, listed."""\n'
        "    return None\n"
    )
    (finding,) = claimed_reuse(_tree(picks))
    assert finding.severity is Severity.INFO


def test_a_comment_inside_the_function_is_read_too() -> None:
    picks = "def plan() -> None:\n    x = 1  # per read_version's rule\n    return None\n"
    (finding,) = claimed_reuse(_tree(picks))
    assert finding.path == "backend/domain/picks.py:2"


def test_spec_ids_and_lowercase_phrases_name_no_code() -> None:
    picks = (
        "def plan() -> None:\n"
        '    """By S2\'s rule, C59\'s rule and the view\'s rule."""\n'
        "    return None\n"
    )
    assert claimed_reuse(_tree(picks)) == []


def test_a_code_name_defined_nowhere_is_not_checked() -> None:
    picks = (
        "def plan() -> None:\n"
        '    """By play_file_resolution\'s rule (a SQL view)."""\n'
        "    return None\n"
    )
    assert claimed_reuse(_tree(picks)) == []
