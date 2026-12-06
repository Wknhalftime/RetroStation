"""Check 4, ledger hygiene (pilot D6, D8).

- **A retirement with no supersedes.** A ruling that retires named code ("matches.work_id is
  retired", "do not recreate") with an empty ``supersedes``, while an older ACTIVE ruling still
  describes that code as live (flag). ARCHITECTURE.md lines still naming the code are listed too
  (info).
- **A stale "check pending".** A ruling lists a phase as pending while every check it tags with
  that phase already exists (flag): the phase landed and its entry was never removed.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from .findings import CheckKind, DriftFinding, Severity, at
from .ledger import LEDGER_PATH, Ruling, check_clause
from .promises import check_exists
from .text import clip, phase_covers, sentences
from .tree import Tree

_RETIRES = re.compile(r"\bretired?\b|\bretires\b|\bdo not recreate\b", re.IGNORECASE)
# A sentence announcing the removal ("until phase 1c drops them") doesn't describe live code.
_GOING = re.compile(
    r"\b(?:drops?|dropped|removes?|removed|deletes?|deleted|until)\b", re.IGNORECASE
)
_CHECK_TAIL = re.compile(r"\bChecks?:.*$|\bcheck pending:.*$", re.IGNORECASE | re.DOTALL)
_CODE_TOKEN = re.compile(
    r"`([^`]+)`"
    r"|\b([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)\b(?!\.\w)"
    r"|\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b"
    r"|\b([A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+)\b"
)
_NOT_CODE = re.compile(r"^(?:AUD-|test_|tests?/)|\.(?:py|md|sql|json|jsonl|tsx?)$")
_RETIRED_LEAD = re.compile(r"^\W*Retired\b[^:]*:\s*(?P<list>.+)$", re.DOTALL)
_IS_RETIRED = re.compile(r"^(?P<subject>.+?)\s+(?:is|are)\s+retired\b(?P<rest>.*)$", re.DOTALL)
_BRACKETS = re.compile(r"\([^()]*\)")
_OBJECT_OF = re.compile(r"\b(?:to|into|from|of|for|on|by|at|through|via)\s+$", re.IGNORECASE)
ARCHITECTURE = "ARCHITECTURE.md"


def _retired_list(sentence: str) -> str | None:
    """The part of *sentence* that lists what it retires, or None if it retires nothing:
    "Retired in phase 1c, do not recreate: <list>." or "<list> is retired, with <list> (…)"."""
    lead = _RETIRED_LEAD.match(sentence)
    if lead is not None:
        return lead.group("list")
    tail = _IS_RETIRED.match(sentence)
    if tail is not None:
        return f"{tail.group('subject')} {tail.group('rest')}"
    return None


def retired_names(ruling: Ruling) -> list[str]:
    """The code names *ruling* retires: the code-like words of its retirement lists, leaving out
    brackets (which describe), possessives ("X's keyword" retires the keyword, not X), the
    object of a preposition ("a write ... to auto_rejected" retires the write) and file paths."""
    body = _CHECK_TAIL.sub("", ruling.ruling)
    names: list[str] = []
    for sentence in sentences(body):
        listed = _retired_list(sentence)
        if listed is None:
            continue
        listed = _BRACKETS.sub(" ", listed.split(":", 1)[0])
        for match in _CODE_TOKEN.finditer(listed):
            token = next(g for g in match.groups() if g is not None)
            possessive = listed[match.end() : match.end() + 2] == "'s"
            described = _OBJECT_OF.search(listed[: match.start()]) is not None
            if possessive or described or _NOT_CODE.search(token) or token in names:
                continue
            names.append(token)
    return names


def _names(text: str, name: str) -> bool:
    return re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", text) is not None


def _live_mentions(ruling: Ruling, names: Sequence[str]) -> list[str]:
    """The *names* that *ruling* describes in a sentence that doesn't itself retire them."""
    body = _CHECK_TAIL.sub("", ruling.ruling)
    live = [s for s in sentences(body) if not (_RETIRES.search(s) or _GOING.search(s))]
    return [n for n in names if any(_names(s, n) for s in live)]


def missing_supersedes(rulings: Sequence[Ruling], tree: Tree) -> list[DriftFinding]:
    findings: list[DriftFinding] = []
    architecture = (tree.read(ARCHITECTURE) or "").splitlines()
    for retiring in rulings:
        if not retiring.active or retiring.supersedes:
            continue
        names = retired_names(retiring)
        if not names:
            continue
        for older in rulings:
            if older.line >= retiring.line or not older.active:
                continue
            live = _live_mentions(older, names)
            if live:
                findings.append(
                    DriftFinding(
                        CheckKind.LEDGER_HYGIENE,
                        Severity.FLAG,
                        at(LEDGER_PATH, retiring.line),
                        retiring.id,
                        f"{retiring.id} retires {', '.join(live)}, which {older.id} "
                        f"({older.status}) still describes; {retiring.id}'s supersedes is empty.",
                    )
                )
        findings.extend(_architecture_mentions(retiring, names, architecture))
    return findings


def _architecture_mentions(
    retiring: Ruling, names: Sequence[str], lines: Sequence[str]
) -> list[DriftFinding]:
    findings: list[DriftFinding] = []
    for number, line in enumerate(lines, start=1):
        # A line saying the name is gone, or the Retired table's row naming this ruling, is
        # the record of the retirement, not a stale mention.
        lowered = line.lower()
        if _RETIRES.search(line) or "no longer" in lowered or " gone" in lowered:
            continue
        if _names(line, retiring.id):
            continue
        named = [n for n in names if _names(line, n)]
        if named:
            findings.append(
                DriftFinding(
                    CheckKind.LEDGER_HYGIENE,
                    Severity.INFO,
                    at(ARCHITECTURE, number),
                    retiring.id,
                    f"Still names {', '.join(named)}, which {retiring.id} retires: "
                    f"{clip(line, 120)}",
                )
            )
    return findings


def stale_pending(rulings: Iterable[Ruling], tree: Tree) -> list[DriftFinding]:
    findings: list[DriftFinding] = []
    for ruling in rulings:
        if not ruling.active:
            continue
        clause = check_clause(ruling)
        for phase in clause.pending:
            tagged = [c for c in clause.checks if c.phase and phase_covers(phase, c.phase)]
            if tagged and all(check_exists(tree, c.path, c.test) for c in tagged):
                paths = ", ".join(c.path for c in tagged)
                findings.append(
                    DriftFinding(
                        CheckKind.LEDGER_HYGIENE,
                        Severity.FLAG,
                        at(LEDGER_PATH, ruling.line),
                        ruling.id,
                        f'{ruling.id} still says "check pending: {phase}", but phase {phase}\'s '
                        f"checks are all in the tree: {paths}",
                    )
                )
    return findings
