"""Check 1, attribution: text that credits a decision to Lance (J29 target 1; pilot D4, D5).

- **Code and ARCHITECTURE.md.** A comment or docstring claiming Lance approved, ruled or chose
  something. With no quote of his words beside it, it is a flag ("the budget Lance approved");
  with a quote, info.
- **The ledger.** Each ACTIVE ruling that credits Lance is listed (info). It is a flag when the
  ruling cites a phase whose SPEC records some of the same ids (D5, R-f, PR 5c) as the
  coordinator's reading or "not a ruling", and the ruling itself never says so.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from .findings import CheckKind, DriftFinding, Severity, at
from .ledger import LEDGER_PATH, Ruling
from .sources import code_paths, notes
from .specs import SpecDoc
from .text import clip, decision_ids, phases, sentences
from .tree import Tree

_VERBS = r"(?:approved|ruled|chose|decided|agreed|accepted|signed off|OK'?d|okayed|picked)"
_CLAIM = re.compile(
    rf"\bLance(?:'s)?\s+(?:has\s+|had\s+)?{_VERBS}\b"
    rf"|\b(?:approved|ruled|chosen|decided|agreed|accepted|picked)\s+(?:on\s+)?by\s+Lance\b"
    r"|\bLance's\s+(?:words|ruling|approval|pick|budget)\b"
    r"|\bas recommended\b",
    re.IGNORECASE,
)
# In code, Lance is also the user at run time ("the changes Lance approved" in a merge preview),
# so a code claim must credit him with a design value or a ruling.
_DESIGN = (
    r"(?:budget|caps?|limits?|rules?|values?|thresholds?|defaults?|numbers?|settings?"
    r"|order|design|wording|scope|plan)"
)
_CODE_CLAIM = re.compile(
    rf"\b{_DESIGN}\s+(?:that\s+)?Lance\s+(?:has\s+|had\s+)?"
    r"(?:approved|ruled|chose|set|agreed(?:\s+to)?|picked|signed off(?:\s+on)?|OK'?d)\b"
    r"|\bLance\s+(?:has\s+|had\s+)?(?:ruled|decided)\b"
    r"|\b(?:approved|ruled|decided|chosen|agreed)\s+(?:on\s+)?by\s+Lance\b"
    r"|\bLance's\s+(?:ruling|words|budget)\b"
    r"|\bas Lance\s+(?:approved|ruled|asked|wanted|agreed)\b",
    re.IGNORECASE,
)
_QUOTE = re.compile(r"\"[^\"]{2,}\"|“[^”]{2,}”|\bLance,? \d{4}-\d{2}-\d{2}")
_LANCE_QUOTE = re.compile(r"\bLance(?:'s)?,?\s*(?:\d{4}-\d{2}-\d{2})?:?\s*[\"“][^\"”]{2,}[\"”]")
_MARKER = re.compile(r"coordinator's readings?|coordinator took|not Lance's", re.IGNORECASE)
# A claim inside a condition ("whether Lance approved it") states no approval.
_CONDITIONAL = re.compile(
    r"\b(?:whether|if|until|unless|once|when|before|after|waits? for|needs?)\s+(?:\w+\s+)?$",
    re.IGNORECASE,
)
_APPLIED_RULE = re.compile(r"\b(?:applying|under|per)\s+[CDEMRS]\d+\b")
_ACCOUNTABLE_IDS = re.compile(r"^(?:D\d+|R\d+|R\d*[a-z]?-[a-z])$")


@dataclass(frozen=True)
class CoordinatorReading:
    """A SPEC line that marks some ids as the coordinator's, not Lance's."""

    spec: str
    phase: str
    line: int
    ids: frozenset[str]
    text: str


def _claims(text: str) -> list[str]:
    return [s for s in sentences(text) if _CLAIM.search(s) or _LANCE_QUOTE.search(s)]


def code_claims(tree: Tree) -> list[DriftFinding]:
    findings: list[DriftFinding] = []
    for path in code_paths(tree):
        text = tree.read(path)
        if text is None or "Lance" not in text:
            continue
        for note in notes(path, text):
            for found in _CODE_CLAIM.finditer(note.text):
                before = note.text[max(0, found.start() - 30) : found.start()]
                if _CONDITIONAL.search(before):
                    continue
                line = note.line + note.text.count("\n", 0, found.start())
                around = note.text[max(0, found.start() - 120) : found.end() + 120]
                quoted = _QUOTE.search(around) is not None
                findings.append(
                    DriftFinding(
                        CheckKind.ATTRIBUTION,
                        Severity.INFO if quoted else Severity.FLAG,
                        at(path, line),
                        None,
                        (
                            "Claims Lance's approval with his words quoted: "
                            if quoted
                            else "Claims Lance's approval, quoting no words of his: "
                        )
                        + clip(around, 200),
                    )
                )
    return findings


def coordinator_readings(specs: Iterable[SpecDoc]) -> list[CoordinatorReading]:
    """Every SPEC line marking ids as the coordinator's reading: ids of the marker's sentence and
    the one before it, so "ruled D55–D58 …; the coordinator took the mechanics" counts."""
    readings: list[CoordinatorReading] = []
    for doc in specs:
        for number, line in enumerate(doc.lines, start=1):
            if _MARKER.search(line) is None:
                continue
            parts = sentences(line)
            for i, part in enumerate(parts):
                if _MARKER.search(part) is None:
                    continue
                # "a reading applying D10" reads under D10; D10 itself stays Lance's.
                context = _APPLIED_RULE.sub("", " ".join(parts[max(0, i - 1) : i + 1]))
                ids = {x for x in decision_ids(context) if _ACCOUNTABLE_IDS.match(x)}
                if ids:
                    readings.append(
                        CoordinatorReading(doc.name, doc.phase, number, frozenset(ids), part)
                    )
    return readings


def _disclosed_ids(ruling: Ruling) -> frozenset[str]:
    """The ids a ruling itself credits to the coordinator, in a sentence naming the coordinator."""
    return frozenset(
        x for s in sentences(ruling.text) if "coordinator" in s.lower() for x in decision_ids(s)
    )


def _ruling_ids(ruling: Ruling) -> frozenset[str]:
    return frozenset(x for x in decision_ids(ruling.text) if _ACCOUNTABLE_IDS.match(x))


def ruling_claims(
    rulings: Iterable[Ruling], readings: list[CoordinatorReading]
) -> list[DriftFinding]:
    findings: list[DriftFinding] = []
    for ruling in rulings:
        if not ruling.active:
            continue
        cited = phases(ruling.text)
        ids = _ruling_ids(ruling)
        overlaps = [
            (reading, sorted(reading.ids & ids))
            for reading in readings
            if reading.phase in cited and reading.ids & ids
        ]
        disclosed = _disclosed_ids(ruling)
        overlaps = [(r, [x for x in shared if x not in disclosed]) for r, shared in overlaps]
        overlaps = [(r, shared) for r, shared in overlaps if shared]
        if overlaps:
            where = "; ".join(
                f"{r.spec}:{r.line} ({', '.join(shared)}: {clip(r.text, 90)})"
                for r, shared in overlaps[:3]
            )
            findings.append(
                DriftFinding(
                    CheckKind.ATTRIBUTION,
                    Severity.FLAG,
                    at(LEDGER_PATH, ruling.line),
                    ruling.id,
                    f"{ruling.id} cites ids beside which its SPEC records the coordinator's "
                    f"readings, and doesn't say which details are the coordinator's; check "
                    f"which are Lance's: {where}",
                )
            )
            continue
        claims = _claims(ruling.text)
        if claims:
            findings.append(
                DriftFinding(
                    CheckKind.ATTRIBUTION,
                    Severity.INFO,
                    at(LEDGER_PATH, ruling.line),
                    ruling.id,
                    f"{ruling.id} credits Lance: {clip(' / '.join(claims), 200)}",
                )
            )
    return findings
