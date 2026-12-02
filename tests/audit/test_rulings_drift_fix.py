"""The ledger's corrections from the artist model's drift audit (2026-12-01, findings D2, D4 to
D8; the drift-fix PR, Lance 2026-12-02: "As recommended").

- D6: AUD-R083 retires the match's own work and AUD-R084 the work repository's artist read, so
  each supersedes in part what AUD-R051, AUD-R080 and AUD-R061 still say of them.
- D7: 4.1 D1 ("Merge list", AUD-R092 (4)) overrode the work-link merge AUD-R032 and AUD-R079
  name, so AUD-R092 supersedes them in part beside AUD-R080 and AUD-R091.
- D8: 0b merged (#210), so AUD-R044's check has only phase 7 pending.
- D4: AUD-R091's caps are the coordinator's reading of D5's count, and its rationale says so.
- D5: AUD-R089's rationale says who decided what: Lance D40 and D55 to D58, and Q8 when he
  confirmed it (2026-12-02); the coordinator the scope check's other mechanics.
- D2: AUD-R076's version line is the Unmapped page's predicate.

Each "(in part)" entry quotes the superseded ruling's own words, still in it, and every ruling
named here stays ACTIVE. Quotes are read from the ledger, not written out here, so no retired name
appears in this file.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

LEDGER = Path(__file__).resolve().parents[2] / "audit" / "rulings.jsonl"

# An "(in part)" entry: the ruling's id, then its own words in single quotes.
_IN_PART = re.compile(r"^(?P<id>AUD-R\d{3}) \(in part\): '(?P<words>[^']+)': ")


def _ruling(ruling_id: str) -> dict[str, Any]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    [entry] = [e for e in map(json.loads, lines) if e["id"] == ruling_id]
    return dict(entry)


def _quoted(ruling_id: str) -> list[tuple[str, str]]:
    """(superseded id, its quoted words) of each of *ruling_id*'s "(in part)" entries."""
    entries = [_IN_PART.match(s) for s in _ruling(ruling_id)["supersedes"]]
    assert all(entries), _ruling(ruling_id)["supersedes"]
    return [(m["id"], m["words"]) for m in entries if m is not None]


@pytest.mark.parametrize(
    ("newer", "older"),
    [
        ("AUD-R083", ["AUD-R051", "AUD-R080", "AUD-R080"]),
        ("AUD-R084", ["AUD-R061"]),
    ],
)
def test_d6_the_retirements_supersede_what_they_retire(newer: str, older: list[str]) -> None:
    quoted = _quoted(newer)

    assert sorted(ruling_id for ruling_id, _ in quoted) == older
    for ruling_id, words in quoted:
        assert words in _ruling(ruling_id)["ruling"], (ruling_id, words)


def test_d6_the_match_quotes_name_the_work_moves_and_the_deletion_rule() -> None:
    """R080 loses two clauses: split's and reassign's first step, and the match among the
    deletion rule's references."""
    words = [w for ruling_id, w in _quoted("AUD-R083") if ruling_id == "AUD-R080"]

    assert any(w.startswith("split and reassign first point a match") for w in words)
    assert any("recording, match, work-target match" in w for w in words)


def test_d7_r092_supersedes_the_work_link_merge_in_part() -> None:
    quoted = dict(_quoted("AUD-R092"))

    assert {"AUD-R032", "AUD-R079"} <= set(quoted)
    for ruling_id in ("AUD-R032", "AUD-R079"):
        assert quoted[ruling_id] in _ruling(ruling_id)["ruling"], ruling_id
    assert "M29" in quoted["AUD-R032"]
    assert "musicbrainz work link" in quoted["AUD-R079"]
    assert "D7" in _ruling("AUD-R092")["rationale"]


def test_d8_r044_has_only_phase_7_pending() -> None:
    assert _ruling("AUD-R044")["ruling"].endswith("check pending: 7.")


def test_d4_r091_says_who_set_the_caps() -> None:
    rationale = _ruling("AUD-R091")["rationale"]

    assert "the coordinator's reading of D5" in rationale
    assert "builder's proposal" in rationale
    assert "D5's read-only count (2026-11-21) set the caps" not in rationale


def test_d5_r089_says_who_decided_what() -> None:
    """Lance ruled D40 and D55 to D58 and confirmed Q8 (2026-12-02); the coordinator took the
    scope check's other mechanics, Q3, Q4, Q6, Q7 and Q11, as recommended."""
    rationale = _ruling("AUD-R089")["rationale"]
    coordinator = rationale.index("The coordinator took")
    lance_q8 = rationale.index("Lance confirmed Q8")

    lance_ruled = ("D40", "D55", "D56", "D57", "D58")
    answers = (
        '"Add it, own PR"',
        '"Every pair"',
        '"Notice, never applied"',
        '"Merge goes through"',
        '"Yes, keep the link"',
    )
    for words in (*lance_ruled, *answers):
        assert rationale.index(words) < coordinator, words
    mechanics = (
        "Undo deletes the pair",
        "204",
        "re-points",
        "refuses",
        "while the work left exists",
        'COLLATE "C"',
        "(Q3)",
        "(Q4)",
        "(Q6)",
        "(Q7)",
        "(Q11)",
    )
    for words in mechanics:
        assert coordinator < rationale.index(words) < lance_q8, words
    for words in ("the writer sets the note", "no input box", "2026-12-02", '"As recommended"'):
        assert words in rationale[lance_q8:], words
    for question in ("Q7", "Q8", "Q11"):
        assert rationale.count(question) == 1, question


def test_d2_r076_reads_a_version_as_the_unmapped_page_does() -> None:
    ruling = _ruling("AUD-R076")["ruling"]
    rationale = _ruling("AUD-R076")["rationale"]

    assert "the Unmapped page's predicate" in ruling
    assert "a line naming a version read_log_version recognises" not in ruling
    assert '"D2 go ahead with fix"' in rationale


@pytest.mark.parametrize(
    "ruling_id",
    [
        "AUD-R032",
        "AUD-R044",
        "AUD-R051",
        "AUD-R061",
        "AUD-R076",
        "AUD-R079",
        "AUD-R080",
        "AUD-R083",
        "AUD-R084",
        "AUD-R089",
        "AUD-R091",
        "AUD-R092",
    ],
)
def test_every_ruling_named_here_stays_active(ruling_id: str) -> None:
    assert _ruling(ruling_id)["status"] == "ACTIVE"
