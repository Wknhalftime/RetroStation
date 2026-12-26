"""Acceptance: scripts/dry_run_title_scoring.py shows trial mode's effect without writing
(SPEC 2026-11-01, S12).

Before trial mode ships, Lance reads which songs it would move. The script scores every song a
matching run would score, with today's scorer and in trial mode, through a read-only
connection, and writes three CSV reports:
- frozen_check.csv: the product's V11.1 against the frozen v11.py, pair by pair (``--frozen``;
  without it, the header only);
- changed_songs.csv: every song whose trial-mode outcome or file differs from today's;
- accepted_songs.csv: where each song Lance matched by hand lands in trial mode.
It also prints the average V11.1 time per pair (E6). Its contents are checked by Lance; this test
checks the reports exist, name the right songs and that nothing is written.

Phase 4.3 R-1 (AUD-R120): a song of a rejected name that would auto-match is held for review,
and the hold is sticky. The reports hold a song as Re-run Matching would (decision 0,
2026-12-24: "not held"): it rewinds an auto_rejected name to pending first, so that name's
songs are not held, and never rewinds a manual_rejected one, so its songs are held in both
columns; a song already held is decided again only once its name is matched, so it changes
only then.
"""

from __future__ import annotations

import csv
import importlib
import sys
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import dict_row, tuple_row

from backend.services.normalization import (
    compute_normalized_signature,
    normalize_artist,
    normalize_title,
)
from tests.matching_seed import seed_pg_link

pytestmark = pytest.mark.integration

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
_REPORTS = {"frozen_check.csv", "changed_songs.csv", "accepted_songs.csv"}
_TABLES = ("broadcast_artists", "track_identities", "library_files", "matches")


@pytest.fixture(scope="module")
def dry_run() -> ModuleType:
    if str(_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(_SCRIPTS))
    return importlib.import_module("dry_run_title_scoring")


def _seed(conn: psycopg.Connection[Any]) -> None:
    """One resolved artist with untagged files (Step C only, no MusicBrainz call): "Big Log"
    auto-matched to "Big Love", which trial mode sends to review, and "Heartbeat", which Lance
    matched by hand to "Heart Beat"."""
    artist_id = uuid4()
    name = normalize_artist("Robert Plant")
    conn.execute(
        """INSERT INTO broadcast_artists (id, original_name, normalized_name, match_status)
           VALUES (%s, 'Robert Plant', %s, 'auto_matched')""",
        (artist_id, name),
    )
    # Linked to an artist whose MBID no file carries: Step A finds nothing and Step B has
    # nothing to add. Seeded as artist model phase 1a seeds a link (tests/matching_seed.py).
    conn.row_factory = dict_row  # the adapters read rows by column name
    with conn.transaction():  # and the stub's write takes a savepoint
        seed_pg_link(conn, artist_id, str(uuid4()))
    conn.row_factory = tuple_row  # _counts reads them by position
    files: dict[str, UUID] = {}
    for title in ("Big Love", "Ship Of Fools", "Heart Beat"):
        files[title] = uuid4()
        conn.execute(
            """INSERT INTO library_files (id, file_path, track_title, normalized_title,
                   artist_name, normalized_artist_name, enrichment_status)
               VALUES (%s, %s, %s, %s, 'Robert Plant', %s, 'enriched')""",
            (files[title], f"D:\\Music\\{title}.flac", title, normalize_title(title), name),
        )
    for title, status, file_title in (
        ("Big Log", "auto_matched", "Big Love"),
        ("Heartbeat", "manual_matched", "Heart Beat"),
    ):
        song_id = uuid4()
        norm = normalize_title(title)
        conn.execute(
            """INSERT INTO track_identities (id, broadcast_artist_id, original_title,
                   normalized_title, normalized_signature, match_status, match_tier)
               VALUES (%s, %s, %s, %s, %s, %s, 'local_file_fuzzy')""",
            (song_id, artist_id, title, norm, compute_normalized_signature(name, norm), status),
        )
        conn.execute(
            """INSERT INTO matches (identity_id, library_file_id, confidence_score, match_tier)
               VALUES (%s, %s, 80, 'local_file_fuzzy')""",
            (song_id, files[file_title]),
        )


def _counts(conn: psycopg.Connection[Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table in _TABLES:
        row = conn.execute(f"SELECT count(*) FROM {table}").fetchone()  # noqa: S608
        assert row is not None
        counts[table] = row[0]
    return counts


def test_reports_without_writes(dry_run: ModuleType, migrated_db: str, tmp_path: Path) -> None:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        _seed(conn)
        before = _counts(conn)

    assert dry_run.main(["--database-url", migrated_db, "--out", str(tmp_path)]) == 0

    assert {p.name for p in tmp_path.iterdir()} == _REPORTS
    changed = (tmp_path / "changed_songs.csv").read_text(encoding="utf-8")
    assert "Big Log" in changed
    assert "Heartbeat" not in changed  # a hand-decided song is not re-scored
    assert "Heartbeat" in (tmp_path / "accepted_songs.csv").read_text(encoding="utf-8")
    with psycopg.connect(migrated_db) as conn:
        assert _counts(conn) == before


def _seed_name(
    conn: psycopg.Connection[Any],
    name: str,
    name_status: str,
    song_status: str,
    reason: str | None,
) -> None:
    """A name that is not matched, with untagged files of its own: song matching decides its
    song "Big Log" by name and title (Tier 2), where today's scorer auto-matches it to
    "Big Love" and trial mode sends it to review (the scorers disagree)."""
    artist_id = uuid4()
    norm_name = normalize_artist(name)
    conn.execute(
        """INSERT INTO broadcast_artists (id, original_name, normalized_name, match_status)
           VALUES (%s, %s, %s, %s)""",
        (artist_id, name, norm_name, name_status),
    )
    for title in ("Big Love", "Ship Of Fools"):
        conn.execute(
            """INSERT INTO library_files (id, file_path, track_title, normalized_title,
                   artist_name, normalized_artist_name, enrichment_status)
               VALUES (%s, %s, %s, %s, %s, %s, 'enriched')""",
            (
                uuid4(),
                f"D:\\Music\\{name}\\{title}.flac",
                title,
                normalize_title(title),
                name,
                norm_name,
            ),
        )
    norm = normalize_title("Big Log")
    conn.execute(
        """INSERT INTO track_identities (id, broadcast_artist_id, original_title,
               normalized_title, normalized_signature, match_status, reason_code)
           VALUES (%s, %s, 'Big Log', %s, %s, %s, %s)""",
        (
            uuid4(),
            artist_id,
            norm,
            compute_normalized_signature(norm_name, norm),
            song_status,
            reason,
        ),
    )


def test_a_rejected_names_songs_as_re_run_matching_would_decide_them(
    dry_run: ModuleType,
    migrated_db: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A song held for review whose name is not matched (needs_review / NAME_REJECTED) is shown
    as once its name is matched, and changes only then. Any other song of an auto_rejected
    name, pending or in review for another reason, is decided as for a pending name, as Re-run
    Matching rewinds the name first. A manual_rejected name's song is held in both columns, so
    trial mode changes nothing there. The summary counts each."""
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        _seed(conn)
        _seed_name(conn, "Held Band", "auto_rejected", "needs_review", "NAME_REJECTED")
        _seed_name(conn, "Old Band", "auto_rejected", "needs_review", "LOW_CONFIDENCE")
        _seed_name(conn, "New Band", "auto_rejected", "pending", None)
        _seed_name(conn, "Kept Band", "manual_rejected", "pending", None)

    assert dry_run.main(["--database-url", migrated_db, "--out", str(tmp_path)]) == 0

    with (tmp_path / "changed_songs.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = {row["artist"]: row for row in csv.DictReader(f)}
    columns = ("db_status", "takes_effect", "today_status", "trial_status")
    assert {artist: tuple(row[c] for c in columns) for artist, row in rows.items()} == {
        "Robert Plant": ("auto_matched", dry_run.NEVER, "auto_matched", "needs_review"),
        "Held Band": ("needs_review", dry_run.WHEN_DECIDED, "auto_matched", "needs_review"),
        "Old Band": ("needs_review", dry_run.NEXT_RECHECK, "auto_matched", "needs_review"),
        "New Band": ("pending", dry_run.NEXT_RECHECK, "auto_matched", "needs_review"),
    }
    assert (
        "2 take effect at the next re-check, 1 when the name is matched, unless Lance decides "
        "them first (held, R-1), 1 never"
    ) in capsys.readouterr().out


def test_connection_is_read_only(dry_run: ModuleType, migrated_db: str) -> None:
    with (
        dry_run.connect_read_only(migrated_db) as conn,
        pytest.raises(psycopg.errors.ReadOnlySqlTransaction),
    ):
        conn.execute(
            "INSERT INTO broadcast_artists (original_name, normalized_name) VALUES ('x', 'x')"
        )
