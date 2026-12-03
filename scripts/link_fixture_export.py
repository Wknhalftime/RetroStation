"""The harness's fixtures, exported from a copy (artist model phase 4.2 PR 2, SPEC S6, S7, E5;
D3, D11; design C7, C12, C51; readings H-a, H-e, R-h).

    python scripts/link_fixture_export.py --dsn <copy> --out <folder>

One fixture per name the linker reads (R-h: every undecided name, a listed one marked as a
placeholder, C7), in the format ``backend/services/link_fixtures`` reads: its name, its plays,
its sample and labels (Lance's over Claude's; none for a link nobody labelled), the
``decide()`` input the task would gather (``gather_evidence``, from the cache alone, as the
dry run reads it), and the thresholds it was gathered at (D11), at which alone the harness will
run it. A sampled name goes under ``sample/``, every other under ``queue/``; a re-export
replaces both folders. A sampled name no longer undecided on the copy is refused before
anything is written, since its label would never reach the gate. It only reads the copy: one
REPEATABLE READ, READ ONLY transaction (0b's ``snapshot_read``).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate_common  # noqa: E402

if __name__ == "__main__":
    gate_common.guard_from_argv(sys.argv[1:])  # S10: before the backend imports below

from dry_run_matching import ReadOnlyMusicBrainzCache  # noqa: E402

from backend.config import get_settings  # noqa: E402
from backend.db.repositories.broadcast_artists import PgBroadcastArtistRepository  # noqa: E402
from backend.db.repositories.link_evidence import PgLinkEvidenceRepository  # noqa: E402
from backend.db.repositories.log_name_placeholders import (  # noqa: E402
    PgLogNamePlaceholderRepository,
)
from backend.domain.enums import MatchStatus  # noqa: E402
from backend.services.link_evidence import EvidenceSources, gather_evidence  # noqa: E402
from backend.services.link_fixtures import FixtureRecord, fixture_doc  # noqa: E402
from backend.services.repository_factory import build_thresholds  # noqa: E402

type Conn = Any

_UNDECIDED = [
    MatchStatus.PENDING.value,
    MatchStatus.NEEDS_REVIEW.value,
    MatchStatus.AUTO_REJECTED.value,
]

_PLAYS = """
SELECT ti.broadcast_artist_id AS id, coalesce(sum(sip.play_count), 0)::bigint AS plays
  FROM track_identities ti
  LEFT JOIN station_identity_plays sip ON sip.identity_id = ti.id
 GROUP BY ti.broadcast_artist_id
"""

_SAMPLED = """
SELECT s.broadcast_artist_id AS id, s.source, s.target_key,
       coalesce(l.label, c.label) AS label
  FROM link_check_sample s
  LEFT JOIN link_check_labels c ON c.sample_id = s.id AND c.labelled_by = 'claude'
  LEFT JOIN link_check_labels l ON l.sample_id = s.id AND l.labelled_by = 'lance'
"""


def _slug(name: str, name_id: str) -> str:
    words = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "name"
    return f"{words[:60]}-{name_id[:8]}"


def export(conn: Conn, out: Path) -> int:
    """Write every fixture; how many."""
    names_repo = PgBroadcastArtistRepository(conn)
    names = [
        names_repo._row_to_model(row)
        for row in conn.execute(
            "SELECT * FROM broadcast_artists WHERE match_status = ANY(%s) ORDER BY id",
            (_UNDECIDED,),
        ).fetchall()
    ]
    listed = PgLogNamePlaceholderRepository(conn).listed({n.normalized_name for n in names})
    plays = {str(r["id"]): int(r["plays"]) for r in conn.execute(_PLAYS).fetchall()}
    samples: dict[str, str] = {}
    labels: dict[str, dict[str, str]] = {}
    for row in conn.execute(_SAMPLED).fetchall():
        name_id = str(row["id"])
        samples[name_id] = row["source"]
        if row["label"] is not None:
            labels.setdefault(name_id, {})[row["target_key"]] = row["label"]
    _refuse_a_decided_sample(samples, {str(n.id) for n in names})
    thresholds = build_thresholds(get_settings()).linking
    sources = EvidenceSources(
        evidence=PgLinkEvidenceRepository(conn), cache=ReadOnlyMusicBrainzCache(conn)
    )
    files: list[tuple[Path, str]] = []
    for name in names:
        name_id = str(name.id)
        evidence = gather_evidence(name.id, name.original_name, sources, thresholds)
        record = FixtureRecord(
            name_id=name_id,
            name=name.original_name,
            plays=plays.get(name_id, 0),
            placeholder=name.normalized_name in listed,
            sample=samples.get(name_id),
            labels=labels.get(name_id, {}),
        )
        folder = out / ("sample" if record.sample is not None else "queue")
        doc = fixture_doc(record, evidence, thresholds)
        text = json.dumps(doc, indent=1, ensure_ascii=False) + "\n"
        files.append((folder / f"{_slug(name.original_name, name_id)}.json", text))
    _write(out, files)
    return len(files)


def _refuse_a_decided_sample(samples: Mapping[str, str], undecided: set[str]) -> None:
    """Every sampled name must reach the fixtures, or its label never reaches the gate: a
    wrong sweep-made link would go uncounted, or the random links fall short of 200."""
    missing = sorted(set(samples) - undecided)
    if missing:
        raise SystemExit(
            f"{len(missing)} sampled name(s) are no longer undecided on this copy, so their"
            f" labels would not reach the harness: {', '.join(missing[:10])}"
        )


def _write(out: Path, files: Sequence[tuple[Path, str]]) -> None:
    """A re-export replaces sample/ and queue/, so a name decided since leaves no stale file;
    anything else under *out* is left alone."""
    for sub in ("sample", "queue"):
        for old in (out / sub).glob("*.json"):
            old.unlink()
    for path, text in files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    gate_common.point_at(args.dsn)
    with gate_common.snapshot_read(args.dsn) as conn, gate_common.quiet_logging():
        written = export(conn, args.out)
    print(f"link fixtures: {written} written under {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
