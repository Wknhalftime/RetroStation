"""The phase SPECs (``docs/superpowers/specs/*phase-*-spec.md``, git-ignored, main checkout only).

A SPEC's tables hold its promises: requirement rows (S1, S2, ...) and edge-case rows (E1, ...)
with a "Proved by" cell naming tests, and decision rows (D1, ...), which name none. A SPEC with
no phase in its file name is not read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .tree import Tree

_PHASE_FILE = re.compile(r"phase-(?P<major>\d)(?:-(?P<minor>\d))?(?P<letter>[a-z])?-spec\.md$")
_ROW_ID = re.compile(r"^(?P<id>[DES]\d+[a-z]?)$")


@dataclass(frozen=True)
class SpecRow:
    spec: str  # the SPEC's file name
    phase: str
    id: str
    line: int
    text: str  # the row's cells after the id, joined
    proved_by: str | None  # the "Proved by" cell, when the table has one


@dataclass(frozen=True)
class SpecDoc:
    name: str
    phase: str
    lines: tuple[str, ...]
    rows: tuple[SpecRow, ...]


def phase_of(file_name: str) -> str | None:
    """The phase a SPEC's file name gives: "...-phase-4-1-spec.md" is 4.1, "...-3a-spec.md" 3a."""
    match = _PHASE_FILE.search(file_name)
    if match is None:
        return None
    minor = f".{match.group('minor')}" if match.group("minor") else ""
    return f"{match.group('major')}{minor}{match.group('letter') or ''}"


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _rows(name: str, phase: str, lines: tuple[str, ...]) -> tuple[SpecRow, ...]:
    rows: list[SpecRow] = []
    proved_col: int | None = None
    for number, line in enumerate(lines, start=1):
        if not line.lstrip().startswith("|"):
            proved_col = None
            continue
        cells = _cells(line)
        if cells and cells[0] == "ID":
            lowered = [c.lower() for c in cells]
            proved_col = lowered.index("proved by") if "proved by" in lowered else None
            continue
        match = _ROW_ID.match(cells[0]) if cells else None
        if match is None:
            continue
        proved = cells[proved_col] if proved_col is not None and proved_col < len(cells) else None
        body = [c for i, c in enumerate(cells[1:], start=1) if i != proved_col]
        rows.append(SpecRow(name, phase, match.group("id"), number, " | ".join(body), proved))
    return tuple(rows)


def load_specs(tree: Tree) -> tuple[SpecDoc, ...]:
    """Every phase SPEC in *tree*, in name order."""
    docs: list[SpecDoc] = []
    for name in sorted(tree.paths()):
        phase = phase_of(name)
        text = tree.read(name) if phase is not None else None
        if phase is None or text is None:
            continue
        lines = tuple(text.splitlines())
        docs.append(SpecDoc(name, phase, lines, _rows(name, phase, lines)))
    return tuple(docs)
