"""Small text readers the checks share: decision ids, phase labels, PR labels, sentences."""

from __future__ import annotations

import re

_ID_RANGE = re.compile(r"\b([CDEMRS])(\d+)(?:\s*(?:-|–|to)\s*\1?(\d+))?\b")
_LETTERED_ID = re.compile(r"\bR\d*[a-z]?-[a-z]\b")
_PHASE = re.compile(r"\bphase (\d(?:\.\d)?[a-z]?)\b", re.IGNORECASE)
_PR_LABEL = re.compile(r"\b(?:PR|Start) (\d+[a-z]?)\b")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9*(\"“])")
_MAX_RANGE = 60


def decision_ids(text: str) -> frozenset[str]:
    """The SPEC and design ids *text* names, ranges spelled out: "D55–D58" is D55 to D58."""
    found: set[str] = set()
    for match in _ID_RANGE.finditer(text):
        letter, first, last = match.group(1), int(match.group(2)), match.group(3)
        end = int(last) if last is not None else first
        if end < first or end - first > _MAX_RANGE:
            end = first
        found.update(f"{letter}{n}" for n in range(first, end + 1))
    found.update(_LETTERED_ID.findall(text))
    return frozenset(found)


def phases(text: str) -> frozenset[str]:
    """The phase labels *text* cites ("phase 3b", "phase 4.1")."""
    return frozenset(label.lower() for label in _PHASE.findall(text))


def pr_labels(text: str) -> frozenset[str]:
    """The PR labels *text* cites ("PR 5c", "Start 5c")."""
    return frozenset(_PR_LABEL.findall(text))


def sentences(text: str) -> list[str]:
    """*text* cut into sentences, roughly: a stop followed by a capital or an opening mark."""
    return [s for s in _SENTENCE_END.split(text) if s.strip()]


def phase_covers(pending: str, tag: str) -> bool:
    """Whether *tag* belongs to phase *pending*: "4" covers "4.3", and "0" covers "0a"."""
    lettered = len(tag) == len(pending) + 1 and tag.startswith(pending) and tag[-1].isalpha()
    return tag == pending or tag.startswith(pending + ".") or lettered


def clip(text: str, limit: int = 160) -> str:
    """*text* on one line, cut to *limit* characters."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"
