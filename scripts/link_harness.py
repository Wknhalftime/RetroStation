"""The link harness (artist model phase 4.2 PR 1, SPEC S6, S8, E4, E5; D3; design C7, C12, C23,
C51; AUD-R043, AUD-R095): ``poe link-harness``.

Runs the production ``decide()`` offline on the frozen fixtures (``backend/services/
link_fixtures``) under ``--fixtures`` and every folder below it, and writes a dated report to
``--out`` (``audit/link-harness/<date>.json``). It exits 0 when S8's gate passes, 1 otherwise.

- **Named cases** (a fixture with ``expected``, C51) are checked and never counted.
- **Coverage (C12):** the share of the queue's plays, placeholders left out (C7), on names
  ``decide()`` links any performer of.
- **Precision:** each automatic link on a sampled name is right, wrong or unlabelled by its
  labels. A link to an artist 2a's sweep made is judged beside the 200 and counts toward the 5
  when wrong (D3).
- **The gate (S8, AUD-R043):** at most 5 wrong, none unlabelled, coverage of at least 70%, and
  at least 200 random links, AUD-R043's own unit (Lance, 2026-11-29): the sample is drawn by
  names until it holds 200 automatic links.

A threshold change re-runs on the same fixtures (E5) only when they record no thresholds: an
exported fixture records the thresholds it was gathered at, and a run at any others is refused
(PR 2's D11, AUD-R096): re-export on the kept staging copy, which keeps the labels. Labels are
added only for a link nobody labelled, or when a stricter run leaves fewer than 200 random
links. The report records the thresholds it ran at, which the linker's gate compares (D16).

Usage: ``uv run poe link-harness [--fixtures DIR] [--out DIR] [--date YYYY-MM-DD]``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from backend.config import get_settings
from backend.domain.enums import LinkKind
from backend.domain.linking import Decision, LinkingThresholds, Performer, decide
from backend.services.link_fixtures import LinkFixture, LinkFixtureError, load_fixtures
from backend.services.repository_factory import build_thresholds

ROOT = Path(__file__).resolve().parents[1]
MAX_WRONG = 5  # AUD-R043: at most 5 wrong links in the sample
MIN_COVERAGE = 0.70  # C12: of the review queue's plays, placeholders left out
MIN_SAMPLE = 200  # AUD-R043's own unit: judged random automatic links (Lance, 2026-11-29)


@dataclass(frozen=True)
class _Scored:
    """One fixture and what ``decide()`` made of it."""

    fixture: LinkFixture
    decisions: list[Decision]

    @property
    def links(self) -> list[tuple[Performer, Decision]]:
        return [
            (d.performer, d)
            for d in self.decisions
            if d.kind is LinkKind.LINK and d.performer is not None
        ]

    @property
    def outcome(self) -> frozenset[tuple[LinkKind, str | None]]:
        return frozenset(
            (d.kind, None if d.performer is None else d.performer.key) for d in self.decisions
        )


@dataclass
class _Precision:
    sampled_links: int = 0
    random_links: int = 0
    wrong: int = 0
    unlabelled: int = 0
    wrong_links: list[dict[str, Any]] = field(default_factory=list)


def run(fixtures: Path, out: Path, thresholds: LinkingThresholds, today: date) -> dict[str, Any]:
    """Score every fixture, write the dated report, and return it. A fixture gathered at other
    thresholds is refused before anything runs or is written (PR 2's D11)."""
    loaded = load_fixtures(fixtures)
    wanted = asdict(thresholds)
    for fixture in loaded:
        if fixture.gathered is not None and dict(fixture.gathered) != wanted:
            raise LinkFixtureError(
                f"{fixture.path.name}: gathered at {dict(fixture.gathered)}, not at"
                f" {wanted}; re-export the fixtures at these thresholds"
            )
    scored = [_Scored(f, decide(f.evidence, thresholds)) for f in loaded]
    report = {"thresholds": asdict(thresholds), **_report(scored, today)}
    out.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    (out / f"{today.isoformat()}.json").write_text(text, encoding="utf-8")
    return report


def _report(scored: Sequence[_Scored], today: date) -> dict[str, Any]:
    queue = [s for s in scored if s.fixture.expected is None]
    precision = _precision(queue)
    coverage = _coverage(queue)
    passed = (
        precision.wrong <= MAX_WRONG
        and precision.unlabelled == 0
        and coverage["share"] >= MIN_COVERAGE
        and precision.random_links >= MIN_SAMPLE
    )
    return {
        "date": today.isoformat(),
        "precision": {
            "sampled_links": precision.sampled_links,
            "wrong": precision.wrong,
            "unlabelled": precision.unlabelled,
        },
        "coverage": coverage,
        "sources": _sources(queue),
        "wrong_links": precision.wrong_links,
        "named": _named([s for s in scored if s.fixture.expected is not None]),
        "gate": {
            "passed": passed,
            "max_wrong": MAX_WRONG,
            "min_coverage": MIN_COVERAGE,
            "min_sample": MIN_SAMPLE,
            "random_links": precision.random_links,
        },
    }


def _precision(queue: Sequence[_Scored]) -> _Precision:
    counted = _Precision()
    for scored in queue:
        fixture = scored.fixture
        if fixture.sample is None:
            continue
        for performer, decision in scored.links:
            counted.sampled_links += 1
            counted.random_links += fixture.sample == "random"
            label = fixture.labels.get(performer.key)
            if label is None:
                counted.unlabelled += 1
            elif label == "wrong":
                counted.wrong += 1
                signals = sorted(s.value for s in decision.signals)
                counted.wrong_links.append(
                    {"name": fixture.name, "performer": performer.key, "signals": signals}
                )
    counted.wrong_links.sort(key=lambda w: (w["name"], w["performer"]))
    return counted


def _coverage(queue: Sequence[_Scored]) -> dict[str, Any]:
    """C12: plays, not names; a placeholder's plays aren't the queue's (C7)."""
    names = [s for s in queue if not s.fixture.placeholder]
    queue_plays = sum(s.fixture.plays for s in names)
    linked_plays = sum(s.fixture.plays for s in names if s.links)
    share = linked_plays / queue_plays if queue_plays else 0.0
    return {"linked_plays": linked_plays, "queue_plays": queue_plays, "share": share}


def _sources(queue: Sequence[_Scored]) -> dict[str, int]:
    """E4: the queue's automatic links, counted by the signals each rests on."""
    counted = Counter(s.value for scored in queue for _p, d in scored.links for s in d.signals)
    return dict(sorted(counted.items()))


def _named(named: Sequence[_Scored]) -> dict[str, Any]:
    failed = [s.fixture.path.stem for s in named if s.outcome != s.fixture.expected]
    return {"passed": len(named) - len(failed), "failed": sorted(failed)}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run decide() on the frozen link fixtures.")
    parser.add_argument("--fixtures", type=Path, default=ROOT / "tests" / "fixtures" / "linking")
    parser.add_argument("--out", type=Path, default=ROOT / "audit" / "link-harness")
    parser.add_argument("--date", type=date.fromisoformat, default=date.today())
    args = parser.parse_args(argv)
    thresholds = build_thresholds(get_settings()).linking
    report = run(args.fixtures, args.out, thresholds, args.date)
    gate = report["gate"]
    print(json.dumps({"gate": gate, "coverage": report["coverage"], "named": report["named"]}))
    return 0 if gate["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
