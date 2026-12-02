"""The linker's gate (artist model phase 4.2 PR 2, SPEC S5, S8, E4; D16; AUD-R043, AUD-R096).

The gate is the newest harness report in ``REPORTS`` (``audit/link-harness/<date>.json``, newest
by the date in its name, the folder ``poe link-harness`` writes to). It passes only when that
report's own gate passed, it was made at the thresholds asked about, and the named cases ran
and none failed (a run on a folder holding none of them, ``--fixtures`` narrowed to the sample,
opens nothing). No report, or one the gate can't read, is no pass. ``setting_rules`` asks it
on every save of ``artist_linker``, and ``linker_mode`` at every run (D16).
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from backend.domain.linking import LinkingThresholds

REPORTS = Path(__file__).resolve().parents[2] / "audit" / "link-harness"


def _newest(folder: Path) -> Path | None:
    reports = sorted(folder.glob("*.json")) if folder.is_dir() else []
    return reports[-1] if reports else None


def _read(path: Path) -> dict[str, Any] | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return doc if isinstance(doc, dict) else None


def harness_passed(thresholds: LinkingThresholds) -> bool:
    """Whether the newest report in ``REPORTS`` passed, at *thresholds*, with named cases run
    and none failing."""
    newest = _newest(REPORTS)
    doc = None if newest is None else _read(newest)
    if doc is None:
        return False
    gate, named = doc.get("gate"), doc.get("named")
    if not isinstance(gate, dict) or not isinstance(named, dict):
        return False
    ran = named.get("passed")
    return (
        gate.get("passed") is True
        and doc.get("thresholds") == asdict(thresholds)
        and named.get("failed") == []
        and isinstance(ran, int)
        and not isinstance(ran, bool)
        and ran > 0
    )
