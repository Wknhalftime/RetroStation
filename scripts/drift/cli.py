"""``drift_check.py``: run the four checks over a tree and report. It always exits 0 (J8)."""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .attribution import code_claims, coordinator_readings, ruling_claims
from .findings import CheckKind, DriftFinding, Severity
from .hygiene import missing_supersedes, stale_pending
from .ledger import LEDGER_PATH, LedgerError, Ruling, check_clause, parse_ledger
from .promises import ruling_promises, spec_promises
from .report import summary, write_findings
from .reuse import claimed_reuse
from .sources import is_own
from .specs import SpecDoc, load_specs
from .text import phases
from .tree import DirTree, GitTree, Tree, TreeError, changed_paths

SPECS_SUBDIR = Path("docs/superpowers/specs")


@dataclass(frozen=True)
class Inputs:
    tree: Tree
    rulings: tuple[Ruling, ...]
    specs: tuple[SpecDoc, ...]


def run_checks(inputs: Inputs) -> list[DriftFinding]:
    """Every check, in the order the report lists them."""
    readings = coordinator_readings(inputs.specs)
    return [
        *code_claims(inputs.tree),
        *ruling_claims(inputs.rulings, readings),
        *ruling_promises(inputs.rulings, inputs.tree),
        *spec_promises(inputs.specs, inputs.tree),
        *claimed_reuse(inputs.tree),
        *missing_supersedes(inputs.rulings, inputs.tree),
        *stale_pending(inputs.rulings, inputs.tree),
    ]


def changed_rulings(now: Sequence[Ruling], before: Sequence[Ruling]) -> frozenset[str]:
    """The rulings added or edited since *before*."""
    old = {r.id: (r.status, r.ruling, r.rationale, r.supersedes) for r in before}
    return frozenset(
        r.id for r in now if old.get(r.id) != (r.status, r.ruling, r.rationale, r.supersedes)
    )


@dataclass(frozen=True)
class Scope:
    """What "this change" covers: files changed since the base, rulings edited, SPECs touched."""

    paths: frozenset[str]
    rulings: frozenset[str]
    specs: frozenset[str]

    def holds(self, finding: DriftFinding) -> bool:
        if finding.ruling_id is not None and finding.ruling_id in self.rulings:
            return True
        file = (finding.path or "").rsplit(":", 1)[0] if finding.path else ""
        if file == LEDGER_PATH:
            return False
        return file in self.paths or file in self.specs


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", check=False
    )
    if done.returncode != 0:
        raise TreeError(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout.strip()


def _default_specs_dir(repo: Path) -> Path:
    """The main checkout's SPECs: they are git-ignored, so a worktree has none of its own."""
    common = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    return common.parent / SPECS_SUBDIR


def touched_specs(specs: Sequence[SpecDoc], changed: frozenset[str], tree: Tree) -> frozenset[str]:
    """The SPECs whose phase a changed file cites ("phase 3a"): the SPECs are git-ignored, so
    the change itself has to say which ones it works on."""
    cited: set[str] = set()
    for path in changed:
        if not is_own(path):
            cited |= phases(tree.read(path) or "")
    return frozenset(doc.name for doc in specs if doc.phase in cited)


def rulings_in_change(rulings: Sequence[Ruling], changed: frozenset[str]) -> frozenset[str]:
    """The rulings whose named checks the change adds, edits or removes: adding a phase's tests
    can make its "check pending" stale without touching the ledger line."""
    return frozenset(
        r.id for r in rulings if any(c.path in changed for c in check_clause(r).checks)
    )


def _scope(repo: Path, base: str, ref: str | None, inputs: Inputs) -> Scope:
    paths = changed_paths(repo, base, ref)
    with GitTree(repo, base) as before:
        edited = changed_rulings(inputs.rulings, parse_ledger(before.read(LEDGER_PATH) or ""))
    rulings = edited | rulings_in_change(inputs.rulings, paths)
    return Scope(paths, rulings, touched_specs(inputs.specs, paths, inputs.tree))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Flag drift between rulings, SPECs and code. Never blocks, never edits."
    )
    parser.add_argument("--ref", help="git ref to read (default: the working tree)")
    parser.add_argument("--base", default="master", help="list findings changed since this")
    parser.add_argument("--all", action="store_true", help="list every finding, not the change")
    parser.add_argument("--specs-dir", type=Path, help="phase SPECs (default: main checkout)")
    parser.add_argument("--out", type=Path, help="findings file (default: in the git dir)")
    return parser


def _findings(
    repo: Path, args: argparse.Namespace, stack: ExitStack
) -> tuple[list[DriftFinding], int]:
    """The findings to show, and how many more lie outside the change."""
    tree: Tree = (
        stack.enter_context(GitTree(repo, args.ref)) if args.ref else DirTree(repo, git_listed=True)
    )
    specs_dir: Path = args.specs_dir or _default_specs_dir(repo)
    inputs = Inputs(
        tree,
        parse_ledger(tree.read(LEDGER_PATH) or ""),
        load_specs(DirTree(specs_dir, git_listed=False)),
    )
    findings = run_checks(inputs)
    if not inputs.specs:
        findings.append(
            DriftFinding(
                CheckKind.UNTESTED_PROMISE,
                Severity.INFO,
                None,
                None,
                f"No phase SPECs at {specs_dir}: SPEC rows were not checked.",
            )
        )
    if args.all:
        return findings, 0
    scope = _scope(repo, args.base, args.ref, inputs)
    shown = [f for f in findings if scope.holds(f)]
    return shown, len(findings) - len(shown)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        with ExitStack() as stack:
            repo = Path(_git(Path.cwd(), "rev-parse", "--show-toplevel"))
            shown, outside = _findings(repo, args, stack)
            git_dir = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-dir"))
            out: Path = args.out or git_dir / "drift" / "findings.jsonl"
            write_findings(shown, out)
    except (TreeError, LedgerError, OSError) as err:
        print(f"drift check could not run: {err}", file=sys.stderr)
        return 0
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    target = args.ref or "the working tree"
    scope_text = "every finding" if args.all else f"changes since {args.base}"
    heading = f"Drift check of {target} ({scope_text}), {stamp}"
    print(summary(shown, heading=heading, outside=outside, out=out))
    return 0
