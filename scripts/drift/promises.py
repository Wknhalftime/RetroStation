"""Check 2, untested promises: agreed behaviour that no test pins (J29 target 3; pilot D1).

- **Rulings.** An ACTIVE ruling's named checks must exist, unless the phase that brings them is
  still listed as "check pending" (flag). An ACTIVE ruling naming no check is unpinned (info).
- **SPEC rows.** A requirement or edge-case row's "Proved by" tests must exist (flag). A
  decision row is pinned when a test cites it (its phase and its id, as test docstrings do); if
  none does, it is unpinned (info). A row naming a page ("Credit picks") whose pinning tests never
  name that page is pinned only in part (info). A SPEC whose phase no test cites yet is not built
  in this tree: one info line, and its rows are not checked.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from .findings import CheckKind, DriftFinding, Severity, at
from .ledger import LEDGER_PATH, NamedCheck, Ruling, check_clause
from .sources import test_paths
from .specs import SpecDoc, SpecRow
from .text import clip, decision_ids, phase_covers
from .tree import Tree

_BACKTICKED = re.compile(r"`([^`]+)`")
_PAGE = re.compile(r"^frontend/src/pages/.+/(?P<name>[A-Z]\w+)\.tsx$")
_CAMEL = re.compile(r"[A-Z][a-z0-9]+")
_IMPORT_LINE = re.compile(r"^\s*(?:from\s+\S+\s+)?import\b.*$", re.MULTILINE)
_TEST_PHASE = re.compile(r"\bphase (\d(?:\.\d)?[a-z]?)\b|\b(\d(?:\.\d)?[a-z]?)'s\b", re.IGNORECASE)


def _defines(text: str, name: str) -> bool:
    return (
        re.search(rf"^\s*(?:async\s+)?(?:def|class)\s+{re.escape(name)}\b", text, re.M) is not None
    )


def check_exists(tree: Tree, path: str, test: str | None) -> bool:
    if path not in tree.paths():
        return False
    if test is None:
        return True
    text = tree.read(path)
    return text is not None and _defines(text, test)


def ruling_promises(rulings: Iterable[Ruling], tree: Tree) -> list[DriftFinding]:
    findings: list[DriftFinding] = []
    for ruling in rulings:
        if not ruling.active:
            continue
        clause = check_clause(ruling)
        where = at(LEDGER_PATH, ruling.line)
        if not clause.checks:
            if ruling.status == "ACTIVE":
                findings.append(
                    DriftFinding(
                        CheckKind.UNTESTED_PROMISE,
                        Severity.INFO,
                        where,
                        ruling.id,
                        f"{ruling.id} names no check, so nothing pins it: "
                        f"{clip(ruling.ruling, 140)}",
                    )
                )
            continue
        missing = [c for c in clause.checks if not _expected_or_present(c, clause.pending, tree)]
        if missing:
            names = ", ".join(_label(c) for c in missing)
            findings.append(
                DriftFinding(
                    CheckKind.UNTESTED_PROMISE,
                    Severity.FLAG,
                    where,
                    ruling.id,
                    f"{ruling.id} names checks this tree lacks, and their phase is not listed "
                    f"as pending: {names}",
                )
            )
    return findings


def _label(check: NamedCheck) -> str:
    name = f"{check.path}::{check.test}" if check.test else check.path
    return f"{name} ({check.phase})" if check.phase else name


def _expected_or_present(check: NamedCheck, pending: tuple[str, ...], tree: Tree) -> bool:
    if check.phase is not None and any(phase_covers(p, check.phase) for p in pending):
        return True
    if "*" in check.path:
        return True  # a glob names no one file to look for
    return check_exists(tree, check.path, check.test)


# --- SPEC rows -----------------------------------------------------------------------------------


@dataclass
class _TestIndex:
    """Which phases and ids each test file cites, and the page names it mentions."""

    tree: Tree
    paths: list[str]
    cites: dict[str, tuple[frozenset[str], frozenset[str], str]] = field(default_factory=dict)

    def load(self) -> None:
        for path in self.paths:
            text = self.tree.read(path) or ""
            cited = frozenset((a or b).lower() for a, b in _TEST_PHASE.findall(text))
            # A page counts as named only outside imports: importing a seed helper named after
            # a page says nothing about what the test checks.
            body = _IMPORT_LINE.sub("", text)
            flat = re.sub(r"[_\-\s]+", " ", body.lower())
            self.cites[path] = (cited, decision_ids(text), flat)

    def citing(self, phase: str, row_id: str) -> list[str]:
        return [
            path
            for path, (phases, ids, _) in self.cites.items()
            if row_id in ids and any(phase_covers(phase, p) or p == phase for p in phases)
        ]

    def cites_phase(self, phase: str) -> bool:
        return any(
            any(phase_covers(phase, p) for p in phases) for phases, _, _ in self.cites.values()
        )

    def names(self, path: str, page: str) -> bool:
        """Whether the test mentions *page*, singular or plural, spaced or run together."""
        flat = self.cites.get(path, (frozenset(), frozenset(), ""))[2]
        stem = page.removesuffix("s")
        return stem in flat or stem.replace(" ", "") in flat


def page_names(tree: Tree) -> list[str]:
    """The app's page names, from the page files: CreditPicks.tsx is "credit picks"."""
    names = set()
    for path in tree.paths():
        match = _PAGE.match(path)
        if match is not None:
            words = _CAMEL.findall(match.group("name"))
            if len(words) > 1:
                names.add(" ".join(w.lower() for w in words))
    return sorted(names)


def _proved_by_tests(cell: str, tree: Tree) -> list[tuple[str, str | None]]:
    """The (file, test) pairs a "Proved by" cell names. "::x" reuses the last file; a bare file
    name is looked up anywhere in the tree; a name cut with "…" is skipped (it names no file)."""
    named: list[tuple[str, str | None]] = []
    last: str | None = None
    for token in _BACKTICKED.findall(cell):
        file_part, _, test = token.partition("::")
        file_part = file_part.strip()
        if not file_part or file_part == "…":
            if last is not None and test:
                named.append((last, test))
            continue
        if "…" in file_part or not re.search(r"\.(?:py|tsx?)$", file_part):
            continue
        if "/" not in file_part:
            found = sorted(p for p in tree.paths() if p.endswith("/" + file_part))
            if not found:
                named.append((f"(anywhere)/{file_part}", test or None))
                continue
            file_part = found[0]
        last = file_part
        named.append((file_part, test or None))
    return named


def _proof_exists(tree: Tree, path: str, test: str | None) -> bool:
    """A Python test by its def; a frontend test (its cases are strings) by its file alone."""
    return check_exists(tree, path, None if path.endswith((".ts", ".tsx")) else test)


def spec_promises(specs: Iterable[SpecDoc], tree: Tree) -> list[DriftFinding]:
    """SPEC rows pinned only in part first (the rarest and most specific), then each SPEC's
    notes, then rows nothing pins."""
    index = _TestIndex(tree, test_paths(tree))
    index.load()
    pages = page_names(tree)
    partial: list[DriftFinding] = []
    notes: list[DriftFinding] = []
    unpinned: list[DriftFinding] = []
    for doc in specs:
        proofs = {r.id: _proved_by_tests(r.proved_by or "", tree) for r in doc.rows}
        present = any(_proof_exists(tree, p, None) for named in proofs.values() for p, _ in named)
        if not present and not index.cites_phase(doc.phase):
            notes.append(
                _spec_note(
                    doc,
                    f"Phase {doc.phase}: no test in this tree proves or cites it, so its "
                    f"{len(doc.rows)} rows were not checked (not built here).",
                )
            )
            continue
        missing: list[str] = []
        for row in doc.rows:
            lacking = [(p, t) for p, t in proofs[row.id] if not _proof_exists(tree, p, t)]
            missing += [f"{row.id} {p}::{t}" if t else f"{row.id} {p}" for p, t in lacking]
            pinning = _pinning(row, proofs[row.id], index)
            if pinning is None:
                continue  # its proofs are all missing: listed once for the SPEC
            if not pinning:
                unpinned.append(_finding(row, f"no test pins it ({clip(row.text, 140)})"))
                continue
            gap = _page_gap(row, pinning, index, pages)
            if gap is not None:
                partial.append(gap)
        if missing:
            notes.append(
                _spec_note(
                    doc,
                    f"Phase {doc.phase}: {len(missing)} Proved-by tests are not in this tree "
                    f"(not built yet, renamed or dropped): {clip('; '.join(missing), 300)}",
                )
            )
    return partial + notes + unpinned


def _spec_note(doc: SpecDoc, summary: str) -> DriftFinding:
    return DriftFinding(CheckKind.UNTESTED_PROMISE, Severity.INFO, doc.name, None, summary)


def _finding(row: SpecRow, says: str) -> DriftFinding:
    return DriftFinding(
        CheckKind.UNTESTED_PROMISE,
        Severity.INFO,
        at(row.spec, row.line),
        None,
        f"SPEC {row.phase} {row.id}: {says}",
    )


def _pinning(
    row: SpecRow, proofs: list[tuple[str, str | None]], index: _TestIndex
) -> list[str] | None:
    """The tests that pin *row*: its Proved-by files present, else the tests citing it. None
    when it names proofs and none of them is in the tree."""
    if row.proved_by is None:
        return index.citing(row.phase, row.id)
    present = sorted({p for p, _ in proofs if p in index.cites})
    return None if proofs and not present else present


def _page_gap(
    row: SpecRow, pinning: list[str], index: _TestIndex, pages: list[str]
) -> DriftFinding | None:
    """A finding when *row* names a page that none of its pinning tests mention."""
    text = row.text.lower()
    unnamed = [
        page
        for page in pages
        if re.search(rf"\b{re.escape(page)}\b", text)
        and not any(index.names(p, page) for p in pinning)
    ]
    if not unnamed:
        return None
    return _finding(
        row,
        f"names {', '.join(unnamed)}, but no test pinning it does "
        f"({', '.join(pinning[:3])}): {clip(row.text, 120)}",
    )
