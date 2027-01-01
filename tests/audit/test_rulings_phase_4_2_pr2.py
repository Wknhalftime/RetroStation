"""The ruling phase 4.2 PR 2 adds, and the marker it drops (evidence linking: the linker's wiring,
its dry run, its gate and Link check; SPEC S4, S5, S7, S9, E1, E2, E4, E5; D2, D5, D6, D11-D17).

AUD-R096 settles PR 2: the linker in the artist stage behind the ``artist_linker`` setting, its
dry run by default (D5), evidence v1 (C30), ``WAITING_FOR_MUSICBRAINZ`` (E1), the guarded write
(E2, D2), the setting's gate on the newest harness report, on save and at every run (S5, E4,
D16), Link check (S7, C23, D6, D17), the fixtures' thresholds (D11) and the dry run that follows
the setting (S9). Lance ruled PR 2's lock request on 2026-12-01: "As recommended" (D11-D17).

D11 changes AUD-R095's E5 sentence ("a threshold change re-runs on the same fixtures"): a
fixture now runs only at the thresholds it was gathered at, and a threshold change is a
re-export. So AUD-R096 supersedes AUD-R095 in part, for that sentence only.

``tests/services/test_linker_gate.py`` now exists, so AUD-R043's "check pending: 4.2" drops;
AUD-R037's stayed for 4.4, and went when 4.4 dropped its completion pass (AUD-R124).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

LEDGER = Path(__file__).resolve().parents[2] / "audit" / "rulings.jsonl"

CHECK = (
    "Check: tests/services/test_linker_writes_evidence.py (4.2),"
    " tests/integration/test_linker_pg.py (4.2), tests/services/test_linker_gate.py (4.2),"
    " tests/routers/test_link_check.py (4.2), tests/scripts/test_dry_run_linker.py (4.2)."
)


def _ruling(ruling_id: str) -> dict[str, Any]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    [entry] = [e for e in map(json.loads, lines) if e["id"] == ruling_id]
    return dict(entry)


def test_r096_settles_the_linker_its_gate_and_link_check() -> None:
    ruling = _ruling("AUD-R096")

    assert ruling["status"] == "ACTIVE"
    assert {"AUD-R018", "AUD-R043", "AUD-R095"} <= set(ruling["refs"])
    assert ruling["ruling"].endswith(CHECK)
    for words in (
        "artist_linker",
        "dry_run",
        "linker_decisions",
        "evidence v1",
        "WAITING_FOR_MUSICBRAINZ",
        "guarded",
        "harness report",
        "every run",
        "gathered",
        "Link check",
        "sweep",
        "--linker",
        "ticked",
    ):
        assert words in ruling["ruling"], words
    for words in ("D2", "D5", "D6", "As recommended", "2026-12-01"):
        assert words in ruling["rationale"], words
    for ruled in range(11, 18):
        assert f"D{ruled}" in ruling["rationale"], ruled


def test_r096_supersedes_r095_in_part_for_e5() -> None:
    """D11: a threshold change is a re-export, not a re-run on the same fixtures."""
    [entry] = _ruling("AUD-R096")["supersedes"]

    assert entry.startswith("AUD-R095 (in part): 'A threshold change re-runs on the same fixtures")
    assert "D11" in entry
    assert "re-export" in entry


def test_r043_is_no_longer_pending() -> None:
    """Its check files both exist now: the harness test (PR 1) and the gate test (PR 2)."""
    assert _ruling("AUD-R043")["ruling"].endswith(
        "Check: tests/scripts/test_link_harness.py (4.2), tests/services/test_linker_gate.py (4.2)."
    )


def test_r037_no_longer_waits_for_4_4() -> None:
    assert "check pending" not in _ruling("AUD-R037")["ruling"]
