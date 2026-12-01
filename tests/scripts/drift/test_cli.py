"""The command: all checks together, the change scope, the report, and exit code 0 always."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from scripts.drift.cli import (
    Inputs,
    Scope,
    changed_rulings,
    main,
    rulings_in_change,
    run_checks,
    touched_specs,
)
from scripts.drift.findings import CheckKind, DriftFinding, Severity
from scripts.drift.report import summary, write_findings
from scripts.drift.specs import SpecDoc
from tests.fakes.drift_tree import FakeTree
from tests.scripts.drift.helpers import ledger_line, rulings


def _finding(path: str | None, ruling_id: str | None = None) -> DriftFinding:
    return DriftFinding(CheckKind.ATTRIBUTION, Severity.FLAG, path, ruling_id, "x")


def test_run_checks_runs_every_check() -> None:
    ledger = rulings(
        ledger_line("AUD-R1", "A rule.", rationale="Lance chose it."),
        ledger_line("AUD-R2", "X. Check: tests/test_gone.py (1a)."),
    )
    tree = FakeTree({"backend/a.py": "# the caps Lance approved\n"})
    found = run_checks(Inputs(tree, ledger, ()))
    assert {(f.check, f.severity) for f in found} == {
        (CheckKind.ATTRIBUTION, Severity.FLAG),
        (CheckKind.ATTRIBUTION, Severity.INFO),
        (CheckKind.UNTESTED_PROMISE, Severity.FLAG),
        (CheckKind.UNTESTED_PROMISE, Severity.INFO),
    }


def test_a_ruling_is_in_the_change_when_the_change_touches_its_named_checks() -> None:
    ledger = rulings(
        ledger_line("AUD-R1", "X. Check: tests/test_a.py (1a)."),
        ledger_line("AUD-R2", "Y. Check: tests/test_b.py (2a)."),
    )
    assert rulings_in_change(ledger, frozenset({"tests/test_b.py"})) == {"AUD-R2"}


def test_changed_rulings_are_the_added_and_the_edited() -> None:
    before = rulings(ledger_line("AUD-R1", "One."), ledger_line("AUD-R2", "Two."))
    now = rulings(
        ledger_line("AUD-R1", "One."),
        ledger_line("AUD-R2", "Two, amended."),
        ledger_line("AUD-R3", "Three."),
    )
    assert changed_rulings(now, before) == {"AUD-R2", "AUD-R3"}


def test_scope_holds_changed_files_rulings_and_touched_specs() -> None:
    scope = Scope(frozenset({"backend/a.py"}), frozenset({"AUD-R2"}), frozenset({"s-spec.md"}))
    assert scope.holds(_finding("backend/a.py:3"))
    assert not scope.holds(_finding("backend/b.py:3"))
    assert scope.holds(_finding("audit/rulings.jsonl:2", "AUD-R2"))
    assert not scope.holds(_finding("audit/rulings.jsonl:1", "AUD-R1"))
    assert scope.holds(_finding("s-spec.md:4"))
    assert not scope.holds(_finding(None))


def test_a_spec_is_in_the_change_when_a_changed_file_cites_its_phase() -> None:
    specs = (
        SpecDoc("2026-10-28-performances-phase-3a-spec.md", "3a", (), ()),
        SpecDoc("2026-10-28-work-merges-phase-3b-spec.md", "3b", (), ()),
    )
    tree = FakeTree(
        {
            "backend/a.py": '"""Credit picks (phase 3a PR 3)."""\n',
            "tests/scripts/drift/test_x.py": '"""phase 3b"""\n',
        }
    )
    changed = frozenset({"backend/a.py", "tests/scripts/drift/test_x.py"})
    assert touched_specs(specs, changed, tree) == {"2026-10-28-performances-phase-3a-spec.md"}


def test_findings_are_written_one_json_object_a_line_in_the_interfaces_shape(
    tmp_path: Path,
) -> None:
    out = tmp_path / "drift" / "findings.jsonl"
    write_findings([_finding("backend/a.py:3", "AUD-R1")], out)
    (line,) = out.read_text(encoding="utf-8").splitlines()
    assert json.loads(line) == {
        "check": "attribution",
        "severity": "flag",
        "path": "backend/a.py:3",
        "rulingId": "AUD-R1",
        "summary": "x",
        "evidence": None,
    }


def test_the_summary_lists_flags_in_full_and_counts_the_rest() -> None:
    infos = [
        DriftFinding(CheckKind.UNTESTED_PROMISE, Severity.INFO, f"p{i}", None, f"i{i}")
        for i in range(10)
    ]
    text = summary([_finding("backend/a.py:3"), *infos], heading="H", outside=4, out=None)
    assert "FLAGS (1): for review, nothing is blocked" in text
    assert "(4 more outside this change; --all lists them)" in text
    assert "… and 2 more in the findings file" in text


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "audit").mkdir(parents=True)
    (root / "backend").mkdir()
    _git(root, "init", "-q", "-b", "master")
    _git(root, "config", "user.email", "drift@example.invalid")
    _git(root, "config", "user.name", "drift")
    (root / "audit" / "rulings.jsonl").write_text(
        ledger_line("AUD-R1", "Old. Check: tests/test_gone.py (1a).")
        + "\n"
        + ledger_line("AUD-R2", "New. Check: tests/test_new.py (2a); check pending: 2a.")
        + "\n",
        encoding="utf-8",
    )
    (root / "backend" / "a.py").write_text("X = 1\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    _git(root, "checkout", "-q", "-b", "feature")
    # The change adds a claim, and phase 2a's test without touching the ledger line.
    (root / "backend" / "a.py").write_text("# the caps Lance approved\nX = 2\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_new.py").write_text("X = 1\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "change")
    return root


def test_main_reports_only_the_change_by_default(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(repo)
    out = repo.parent / "findings.jsonl"
    assert main(["--ref", "feature", "--out", str(out)]) == 0
    written = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [(f["check"], f["path"]) for f in written] == [
        ("attribution", "backend/a.py:1"),
        ("ledger_hygiene", "audit/rulings.jsonl:2"),
    ]
    printed = capsys.readouterr().out
    assert "more outside this change" in printed


def test_main_lists_everything_with_all(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(repo)
    out = repo.parent / "findings.jsonl"
    assert main(["--ref", "feature", "--all", "--out", str(out)]) == 0
    checks = {json.loads(line)["check"] for line in out.read_text(encoding="utf-8").splitlines()}
    assert checks == {"attribution", "untested_promise", "ledger_hygiene"}


def test_main_reads_the_working_tree_by_default(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    (repo / "backend" / "b.py").write_text("# Lance ruled the order.\n", encoding="utf-8")
    out = repo.parent / "findings.jsonl"
    assert main(["--out", str(out)]) == 0
    paths = {json.loads(line)["path"] for line in out.read_text(encoding="utf-8").splitlines()}
    assert {"backend/a.py:1", "backend/b.py:1"} <= paths


def test_the_summary_lists_ledger_wide_info_as_one_line_of_ids() -> None:
    infos = [
        DriftFinding(
            CheckKind.UNTESTED_PROMISE, Severity.INFO, f"audit/rulings.jsonl:{i}", f"R{i}", "x"
        )
        for i in (1, 2)
    ]
    spec_row = DriftFinding(CheckKind.UNTESTED_PROMISE, Severity.INFO, "s.md:3", None, "row")
    text = summary([*infos, spec_row], heading="H", outside=0, out=None)
    assert "2 rulings, naming no check: R1, R2" in text
    assert "s.md:3" in text


def test_main_exits_zero_when_it_cannot_run(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(repo)
    assert main(["--ref", "no-such-ref", "--out", str(repo.parent / "f.jsonl")]) == 0
    assert "drift check could not run" in capsys.readouterr().err
