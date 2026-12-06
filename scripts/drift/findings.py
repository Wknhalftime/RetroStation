"""A drift finding, in the shape of ``DriftFinding`` in docs/research/jev-routing/interfaces.ts.

The six fields are kept as that file names them. The four deterministic checks add their own
``check`` values; ``evidence`` is always null because no model answers here. A ``path`` carries a
line as ``file:line`` when one is known.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum


class CheckKind(StrEnum):
    ATTRIBUTION = "attribution"
    UNTESTED_PROMISE = "untested_promise"
    CLAIMED_REUSE = "claimed_reuse"
    LEDGER_HYGIENE = "ledger_hygiene"


class Severity(StrEnum):
    """Never "block": the checker widens review, it never gates (J8)."""

    INFO = "info"
    FLAG = "flag"


@dataclass(frozen=True)
class DriftFinding:
    check: CheckKind
    severity: Severity
    path: str | None
    ruling_id: str | None
    summary: str

    def to_json(self) -> str:
        return json.dumps(
            {
                "check": str(self.check),
                "severity": str(self.severity),
                "path": self.path,
                "rulingId": self.ruling_id,
                "summary": self.summary,
                "evidence": None,
            },
            ensure_ascii=False,
        )


def at(path: str, line: int | None) -> str:
    """``path:line``, or the path alone when the line is unknown."""
    return path if line is None else f"{path}:{line}"
