"""``mapping_rules`` retires (artist model phase 4.3 PR 1, SPEC S6, design C70; AUD-R109,
AUD-R110, AUD-R117).

The rule tier is gone from both matching stages, and migration 0061 drops its table:

- after the migrations, ``mapping_rules`` and ``idx_mapping_rules_priority`` are gone;
- ``backend/db/rollback_0061_mapping_rules.sql`` recreates both empty, exactly as 0003 made
  them and 0016 renamed them (columns, types, defaults, the primary key under 0003's name, and
  the index), and forgets 0061;
- 0061 runs again after the rollback, dropping a rule written meanwhile, and it deletes a
  stored ``artist_linker`` setting (D1: nothing reads it);
- the rollback clears a song's NAME_REJECTED reason (phase 4.3 R-1), which code before 4.3
  can't read, and gives a held song whose missing file was deleted LIBRARY_FILE_REMOVED, as that
  code writes on the delete;
- song matching's chains, today's and the trial's (AUD-R100), start at Tier 1: no rule tier.

The rollback and the second 0061 run share one transaction, rolled back, so the test database
keeps 0061.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.services.identity_matching_service import (
    BroadcastToLocalStrategy,
    IdentityMatchingRepos,
    ResolvedArtistMbidStrategy,
    build_song_engines,
)
from backend.services.title_scoring import v11_title_score
from tests.fakes.artists import FakeArtistRepository
from tests.fakes.broadcast_artists import FakeBroadcastArtistRepository
from tests.fakes.broadcast_track_identities import FakeBroadcastTrackIdentityRepository
from tests.fakes.library_files import FakeLibraryFileRepository
from tests.fakes.matches import FakeMatchRepository
from tests.fakes.mb_client import FakeMbClient

Conn = psycopg.Connection[Any]

_DB = Path(__file__).resolve().parents[2] / "backend" / "db"
MIGRATION = _DB / "migrations" / "0061_mapping_rules.sql"
ROLLBACK = _DB / "rollback_0061_mapping_rules.sql"

# mapping_rules as 0003 made it and 0016 renamed it: (column, type, nullable, default).
COLUMNS = [
    ("id", "uuid", "NO", "gen_random_uuid()"),
    ("source_pattern", "text", "NO", None),
    ("target_type", "text", "NO", None),
    ("target_id", "text", "NO", None),
    ("priority", "integer", "NO", "0"),
    ("created_at", "timestamp with time zone", "NO", "now()"),
]
INDEXES = {
    "global_mapping_rules_pkey": (
        "CREATE UNIQUE INDEX global_mapping_rules_pkey ON public.mapping_rules USING btree (id)"
    ),
    "idx_mapping_rules_priority": (
        "CREATE INDEX idx_mapping_rules_priority ON public.mapping_rules USING btree"
        " (priority DESC)"
    ),
}


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    """One transaction on the test database, rolled back at the end."""
    connection = psycopg.connect(migrated_db, row_factory=dict_row)
    try:
        yield connection
    finally:
        connection.rollback()
        connection.close()


def _exists(conn: Conn, relation: str) -> bool:
    row = conn.execute("SELECT to_regclass(%s) IS NOT NULL AS found", (relation,)).fetchone()
    assert row is not None
    return bool(row["found"])


def _applied(conn: Conn) -> bool:
    row = conn.execute(
        "SELECT count(*) AS n FROM schema_migrations WHERE version = '0061_mapping_rules'"
    ).fetchone()
    assert row is not None
    return bool(row["n"])


def _columns(conn: Conn) -> list[tuple[str, str, str, str | None]]:
    rows = conn.execute(
        """SELECT column_name, data_type, is_nullable, column_default
           FROM information_schema.columns
           WHERE table_schema = 'public' AND table_name = 'mapping_rules'
           ORDER BY ordinal_position"""
    ).fetchall()
    return [(r["column_name"], r["data_type"], r["is_nullable"], r["column_default"]) for r in rows]


def _indexes(conn: Conn) -> dict[str, str]:
    rows = conn.execute(
        """SELECT indexname, indexdef FROM pg_indexes
           WHERE schemaname = 'public' AND tablename = 'mapping_rules'"""
    ).fetchall()
    return {r["indexname"]: r["indexdef"] for r in rows}


def _artist_linker_rows(conn: Conn) -> int:
    row = conn.execute(
        "SELECT count(*) AS n FROM user_settings WHERE key = 'artist_linker'"
    ).fetchone()
    assert row is not None
    return int(row["n"])


@pytest.mark.integration
def test_the_migrations_leave_no_mapping_rules(conn: Conn) -> None:
    assert _applied(conn)
    assert not _exists(conn, "mapping_rules")
    assert not _exists(conn, "idx_mapping_rules_priority")


@pytest.mark.integration
def test_the_rollback_recreates_the_table_as_0016_left_it(conn: Conn) -> None:
    conn.execute(ROLLBACK.read_text(encoding="utf-8"))

    assert _columns(conn) == COLUMNS
    assert _indexes(conn) == INDEXES
    assert not _applied(conn)
    count = conn.execute("SELECT count(*) AS n FROM mapping_rules").fetchone()
    assert count is not None
    assert count["n"] == 0


@pytest.mark.integration
def test_0061_runs_again_after_the_rollback(conn: Conn) -> None:
    """A rule written after the rollback goes with the table, and so does a stored
    ``artist_linker`` row."""
    conn.execute(ROLLBACK.read_text(encoding="utf-8"))
    conn.execute(
        """INSERT INTO mapping_rules (source_pattern, target_type, target_id, priority)
           VALUES ('METALICA', 'artist', 'some-artist', 5)"""
    )
    conn.execute(
        """INSERT INTO user_settings (key, value, updated_at)
           VALUES ('artist_linker', 'linker', now())
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"""
    )

    conn.execute(MIGRATION.read_text(encoding="utf-8"))

    assert not _exists(conn, "mapping_rules")
    assert not _exists(conn, "idx_mapping_rules_priority")
    assert _artist_linker_rows(conn) == 0


@pytest.mark.integration
def test_the_rollback_clears_the_name_rejected_reason(conn: Conn) -> None:
    """Code before 4.3 can't read the NAME_REJECTED reason (phase 4.3 R-1, AUD-R120), so the
    rollback sets it back to no reason; the song's status, its detail and every other reason
    stay. That covers a held song with its match (needs_review) and one Reject Artist rejected
    while it was held (auto_rejected, which keeps the reason; here with no match). A held song
    whose missing file was deleted (Lance 2026-12-24: "Keep the hold") is needs_review with no
    match: it gets LIBRARY_FILE_REMOVED and no detail, what that code writes on the delete, so
    its queue still lists it."""
    name = conn.execute(
        """INSERT INTO broadcast_artists (original_name, normalized_name, match_status)
           VALUES ('GONE BAND', 'gone band', 'auto_rejected') RETURNING id"""
    ).fetchone()
    assert name is not None
    held_detail = "Score 100% — artist name rejected, held for your review"
    low_detail = "Score 60% — below confidence threshold"
    songs: dict[str, Any] = {}
    for title, status, reason, detail in (
        ("Held", "needs_review", "NAME_REJECTED", held_detail),
        (
            "Held Without Its File",
            "needs_review",
            "NAME_REJECTED",
            "File removed — artist name rejected, held for your review",
        ),
        ("Rejected While Held", "auto_rejected", "NAME_REJECTED", held_detail),
        ("Low Confidence", "needs_review", "LOW_CONFIDENCE", low_detail),
    ):
        song = conn.execute(
            """INSERT INTO track_identities (broadcast_artist_id, original_title,
                   normalized_title, normalized_signature, match_status, reason_code,
                   reason_detail)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (
                name["id"],
                title,
                title.lower(),
                f"gone band:{title.lower()}",
                status,
                reason,
                detail,
            ),
        ).fetchone()
        assert song is not None
        songs[title] = song["id"]
    held_file = conn.execute(
        """INSERT INTO library_files (file_path, file_status)
           VALUES ('/music/gone-band/held.flac', 'present') RETURNING id"""
    ).fetchone()
    assert held_file is not None
    conn.execute(
        "INSERT INTO matches (identity_id, library_file_id) VALUES (%s, %s)",
        (songs["Held"], held_file["id"]),
    )

    conn.execute(ROLLBACK.read_text(encoding="utf-8"))

    rows = conn.execute(
        """SELECT original_title, match_status, reason_code, reason_detail
           FROM track_identities WHERE broadcast_artist_id = %s""",
        (name["id"],),
    ).fetchall()
    assert {
        r["original_title"]: (r["match_status"], r["reason_code"], r["reason_detail"]) for r in rows
    } == {
        "Held": ("needs_review", None, held_detail),
        "Held Without Its File": ("needs_review", "LIBRARY_FILE_REMOVED", None),
        "Rejected While Held": ("auto_rejected", None, held_detail),
        "Low Confidence": ("needs_review", "LOW_CONFIDENCE", low_detail),
    }


@pytest.mark.parametrize("chain", ["today", "trial"])
def test_both_song_chains_start_at_tier_1(chain: str) -> None:
    """S6: Tier 1 (the resolved artist's MBID path) then Tier 2 (the name fallback), in both
    chains; no rule tier before them."""
    repos = IdentityMatchingRepos(
        track_identity_repo=FakeBroadcastTrackIdentityRepository(),
        broadcast_artist_repo=FakeBroadcastArtistRepository(),
        match_repo=FakeMatchRepository(),
        library_file_repo=FakeLibraryFileRepository(),
        catalog_repo=FakeArtistRepository(),
    )

    engines = build_song_engines([], repos, FakeMbClient(), trial_title_score=v11_title_score)

    engine = engines.today if chain == "today" else engines.trial
    assert engine is not None
    assert [type(s) for s in engine._strategies] == [
        ResolvedArtistMbidStrategy,
        BroadcastToLocalStrategy,
    ]
