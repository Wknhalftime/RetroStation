"""Link check's sample and Claude's labels, on a copy (artist model phase 4.2 PR 2, SPEC S7; D3,
D6, D8; reading R-c).

    python scripts/link_check_sample.py draw --dsn <copy> --dry-run <file> [--seed N]
    python scripts/link_check_sample.py labels --dsn <copy> --labels <file>

``draw`` reads a linker dry run (``dry_run_matching.py --stage artist --linker``) and writes the
sample into ``link_check_sample``: names drawn in a seeded random order until their automatic
links reach 200 (D8), every link of a drawn name joining; then every other name linking an
artist 2a's sweep made (D3's recompute), with all its links, as ``sweep_made``. A sample is
drawn once.

``labels`` writes Claude's labels (a JSON list of ``{"sample", "label", "sure", "basis"}``)
into ``link_check_labels``. Each rests on a source the linker doesn't read (D6):
``recordings``, ``artist_entry`` or ``file_tags``; a label with none is refused and nothing is
written. A link whose target is sweep-made is stored unsure (S7). Once round 1 is open an
import is refused; once every row is labelled, round 1 opens.

Both refuse a database without "bench" in its name (S10) before anything runs.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate_common  # noqa: E402

if __name__ == "__main__":
    gate_common.guard_from_argv(sys.argv[1:])  # S10: before the backend imports below

from backend.db.repositories.link_check import PgLinkCheckRepository  # noqa: E402
from backend.domain.enums import LabelledBy, LinkCheckSource, LinkLabel  # noqa: E402
from backend.domain.link_check import Label, SampleLink, sweep_made  # noqa: E402
from backend.services.link_check_service import open_first_round  # noqa: E402

SAMPLE_SIZE = 200  # D8: judged random automatic links, AUD-R043's own unit
BASES = frozenset({"recordings", "artist_entry", "file_tags"})  # D6: what the linker doesn't read


def _links(name_id: str, entry: Mapping[str, Any], source: LinkCheckSource) -> list[SampleLink]:
    found = []
    for decision in entry.get("decisions", []):
        if decision.get("kind") != "link" or not decision.get("key"):
            continue
        key = str(decision["key"])
        kind, _, value = key.partition(":")
        found.append(
            SampleLink(
                broadcast_artist_id=UUID(name_id),
                log_name=str(entry["name"]),
                target_key=key,
                target_mbid=value if kind == "mbid" else None,
                target_name=str(decision.get("name") or key),
                evidence=dict(decision.get("evidence") or {}),
                source=source,
            )
        )
    return found


def draw(
    entries: Mapping[str, Mapping[str, Any]], swept: frozenset[str], size: int, seed: int
) -> list[SampleLink]:
    """The sample: random names until their automatic links reach *size*, then every other
    name's links when one targets a sweep-made artist (*swept*: performer keys)."""
    order = sorted(entries)
    random.Random(seed).shuffle(order)
    sample: list[SampleLink] = []
    drawn: set[str] = set()
    for name_id in order:
        if len(sample) >= size:
            break
        drawn.add(name_id)
        sample += _links(name_id, entries[name_id], LinkCheckSource.RANDOM)
    for name_id in order:
        if name_id in drawn:
            continue
        links = _links(name_id, entries[name_id], LinkCheckSource.SWEEP_MADE)
        if any(link.target_key in swept for link in links):
            sample += links
    return sample


def _draw(conn: psycopg.Connection[Any], dry_run: Path, seed: int) -> int:
    repo = PgLinkCheckRepository(conn)
    if repo.rows():
        raise SystemExit("a sample is already drawn on this copy: it is drawn once")
    doc = json.loads(dry_run.read_text(encoding="utf-8"))
    entries = doc["sections"]["artist-stage"]
    if any("decisions" not in entry for entry in entries.values()):
        raise SystemExit(
            f"{dry_run.name} is not a linker run: draw from"
            " `dry_run_matching.py --stage artist --linker` (R-c)"
        )
    links = draw(entries, repo.sweep_made(), SAMPLE_SIZE, seed)
    repo.add_sample(links)
    conn.commit()
    print(f"link check sample: {len(links)} links drawn (seed {seed})")
    return 0


def _checked(labels: Sequence[Mapping[str, Any]], known: set[UUID]) -> list[dict[str, Any]]:
    """Every label, checked before anything is written (D6)."""
    checked = []
    for item in labels:
        sample_id = UUID(str(item["sample"]))
        basis = tuple(str(b) for b in item.get("basis") or ())
        if sample_id not in known:
            raise SystemExit(f"label for {sample_id}: no such row in the sample")
        if item.get("label") not in {"right", "wrong"}:
            raise SystemExit(f"label for {sample_id}: 'label' must be right or wrong")
        if not BASES & set(basis):
            raise SystemExit(
                f"label for {sample_id}: it must rest on {sorted(BASES)}, not only on {basis}"
            )
        checked.append({"id": sample_id, "label": item["label"], "sure": bool(item.get("sure"))})
        checked[-1]["basis"] = basis
    return checked


def _labels(conn: psycopg.Connection[Any], labels_file: Path) -> int:
    repo = PgLinkCheckRepository(conn)
    rows = {row.id: row for row in repo.rows()}
    if any(row.shown_round is not None for row in rows.values()):
        raise SystemExit("Link check's first round is open: Claude's labels can't change now")
    labels = _checked(json.loads(labels_file.read_text(encoding="utf-8")), set(rows))
    swept = repo.sweep_made()
    now = datetime.now(UTC)
    for item in labels:
        sure = item["sure"] and not sweep_made(rows[item["id"]], swept)
        repo.add_label(
            item["id"],
            Label(LinkLabel(item["label"]), LabelledBy.CLAUDE, now, sure, item["basis"]),
        )
    open_first_round(repo)
    conn.commit()
    print(f"link check labels: {len(labels)} written")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    draw_cmd = commands.add_parser("draw", help="draw the sample from a --linker dry run")
    draw_cmd.add_argument("--dsn", required=True)
    draw_cmd.add_argument("--dry-run", type=Path, required=True)
    draw_cmd.add_argument("--seed", type=int, default=0)
    labels_cmd = commands.add_parser("labels", help="write Claude's labels")
    labels_cmd.add_argument("--dsn", required=True)
    labels_cmd.add_argument("--labels", type=Path, required=True)
    args = parser.parse_args(argv)
    gate_common.require_bench(args.dsn)
    with psycopg.connect(args.dsn, row_factory=dict_row) as conn:
        if args.command == "draw":
            return _draw(conn, args.dry_run, args.seed)
        return _labels(conn, args.labels)


if __name__ == "__main__":
    sys.exit(main())
