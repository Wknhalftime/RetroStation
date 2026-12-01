"""Builders for the drift checker's tests: ledger lines and rulings."""

from __future__ import annotations

import json

from scripts.drift.ledger import Ruling, parse_ledger


def ledger_line(
    rid: str,
    ruling: str,
    *,
    status: str = "ACTIVE",
    rationale: str = "",
    supersedes: list[str] | None = None,
) -> str:
    return json.dumps(
        {
            "id": rid,
            "status": status,
            "date": "2026-11-01",
            "refs": [],
            "ruling": ruling,
            "rationale": rationale,
            "supersedes": supersedes or [],
        }
    )


def rulings(*lines: str) -> tuple[Ruling, ...]:
    return parse_ledger("\n".join(lines))
