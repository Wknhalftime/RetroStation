"""The rulings ledger, ``audit/rulings.jsonl``, read-only (the ledger stays Lance's).

Besides the records, this reads each ruling's check clause: "Check: tests/a.py (0a),
tests/b.py::test_x (3b); check pending: 7." names the tests that pin the ruling, each tagged with
the phase that brings it, and the phases whose tests are still to come.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

LEDGER_PATH = "audit/rulings.jsonl"

_CHECK_CLAUSE = re.compile(r"\bChecks?:\s*(?P<body>[^;]*?)\s*(?:;|\.(?=\s|$)|$)")
_PENDING = re.compile(
    r"\bcheck pending:\s*(?P<phases>\d(?:\.\d)?[a-z]?(?:\s*(?:,|and)\s*\d(?:\.\d)?[a-z]?)*)"
)
_PHASE_TOKEN = re.compile(r"\d(?:\.\d)?[a-z]?")
_ITEM = re.compile(
    r"^`?(?P<path>[\w./*-]+\.[A-Za-z]+)(?:::(?P<test>\w+))?`?(?:\s*\((?P<tag>[^)]*)\))?"
)
_PHASE_TAG = re.compile(r"^\d(?:\.\d)?[a-z]?$")


class LedgerError(Exception):
    """A ledger line is not a ruling record."""


@dataclass(frozen=True)
class Ruling:
    id: str
    status: str
    date: str
    ruling: str
    rationale: str
    refs: tuple[str, ...]
    supersedes: tuple[str, ...]
    line: int

    @property
    def text(self) -> str:
        return f"{self.ruling} {self.rationale}"

    @property
    def active(self) -> bool:
        return self.status.startswith("ACTIVE")


@dataclass(frozen=True)
class NamedCheck:
    path: str
    test: str | None
    phase: str | None  # None when the bracket holds a note, not a phase ("(MC_*.cfg)")


@dataclass(frozen=True)
class CheckClause:
    checks: tuple[NamedCheck, ...]
    pending: tuple[str, ...]


def _strings(value: object, field: str, line: int) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise LedgerError(f"line {line}: {field} is not a list of strings")
    return tuple(str(v) for v in value)


def _string(record: dict[str, object], field: str, line: int) -> str:
    value = record.get(field)
    if not isinstance(value, str):
        raise LedgerError(f"line {line}: {field} is missing or not a string")
    return value


def parse_ledger(text: str) -> tuple[Ruling, ...]:
    rulings: list[Ruling] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            record: object = json.loads(raw)
        except json.JSONDecodeError as err:
            raise LedgerError(f"line {number}: {err}") from err
        if not isinstance(record, dict):
            raise LedgerError(f"line {number}: not a JSON object")
        rulings.append(
            Ruling(
                id=_string(record, "id", number),
                status=_string(record, "status", number),
                date=_string(record, "date", number),
                ruling=_string(record, "ruling", number),
                rationale=_string(record, "rationale", number),
                refs=_strings(record.get("refs", []), "refs", number),
                supersedes=_strings(record.get("supersedes", []), "supersedes", number),
                line=number,
            )
        )
    return tuple(rulings)


def _split_items(body: str) -> list[str]:
    """*body* split at commas outside brackets."""
    items: list[str] = []
    depth, start = 0, 0
    for i, char in enumerate(body):
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            items.append(body[start:i])
            start = i + 1
    items.append(body[start:])
    return [item.strip() for item in items if item.strip()]


def check_clause(ruling: Ruling) -> CheckClause:
    """The tests *ruling* names as its check, and the phases it lists as pending."""
    checks: list[NamedCheck] = []
    for clause in _CHECK_CLAUSE.finditer(ruling.text):
        for item in _split_items(clause.group("body")):
            match = _ITEM.match(item)
            if match is None:
                continue
            tag = match.group("tag")
            phase = tag.strip() if tag is not None and _PHASE_TAG.match(tag.strip()) else None
            checks.append(NamedCheck(match.group("path"), match.group("test"), phase))
    pending: list[str] = []
    for found in _PENDING.finditer(ruling.text):
        pending.extend(_PHASE_TOKEN.findall(found.group("phases")))
    return CheckClause(tuple(checks), tuple(dict.fromkeys(pending)))
