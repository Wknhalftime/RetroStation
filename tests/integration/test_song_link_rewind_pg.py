"""PgBroadcastTrackIdentityRepository as the SongLinkRewindRepository (artist model phase 4.3
PR 2a, SPEC D13, D15; AUD-R121): the cases in ``tests/song_link_rewind_cases.py``, run here on
PostgreSQL and in ``tests/fakes/test_song_link_rewind_fake.py`` on the fakes.

On PostgreSQL the rewind also keeps what the fake holds no place for: a rewound song's match
row (the suggestion the next run may replace) and its rejected files (``rejected_file_ids``,
AUD-R022), so a file Lance rejected for the song stays ruled out, and D15(b) still sees that
the song has a rejection on record. A case song marked ``suggested`` (the held cases) gets a
match row here; the fake holds none, so only this run tells a held line with a standing
suggestion from one without (``reason_only_review_lines_are_rewound`` seeds the latter: the
coordinator's ruling on ask 6 of the lock request, 2026-12-27, T6).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import DictRow, dict_row

from backend.db.repositories.broadcast_track_identities import PgBroadcastTrackIdentityRepository
from tests.song_link_rewind_cases import (
    LINKED,
    PLAYLIST_CASES,
    REWIND_CASES,
    NameSpec,
    PlaylistsCase,
    RewindCase,
    SongSpec,
)

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row) as connection:
        yield connection
        # The per-test reset does not empty log_name_placeholders (it holds the migrations'
        # seeded names), so a listed name seeded here would leak into the worker's next test.
        connection.rollback()
        connection.execute("DELETE FROM log_name_placeholders WHERE added_by = 'curator'")


class _World:
    def __init__(self, conn: Conn, names: dict[str, NameSpec]) -> None:
        self.conn = conn
        station = conn.execute(
            "INSERT INTO stations (call_letters, format_name) VALUES ('KRWD', 'AOR') RETURNING id"
        ).fetchone()
        assert station is not None
        self.station_id = station["id"]
        self.name_ids: dict[str, UUID] = {}
        self.song_ids: dict[str, UUID] = {}
        self.playlist_ids: dict[str, UUID] = {}
        for label, spec in names.items():
            normalized = f"name {label}"
            row = conn.execute(
                """INSERT INTO broadcast_artists (original_name, normalized_name, match_status)
                   VALUES (%s, %s, %s) RETURNING id""",
                (label.upper(), normalized, spec.status),
            ).fetchone()
            assert row is not None
            self.name_ids[label] = UUID(str(row["id"]))
            if spec.listed:
                conn.execute(
                    """INSERT INTO log_name_placeholders (normalized_name, added_by)
                       VALUES (%s, 'curator')""",
                    (normalized,),
                )

    def playlist(self, label: str) -> UUID:
        if label not in self.playlist_ids:
            row = self.conn.execute(
                """INSERT INTO playlists (name, content_hash, station_id)
                   VALUES (%s, %s, %s) RETURNING id""",
                (f"{label}.csv", uuid4().hex, self.station_id),
            ).fetchone()
            assert row is not None
            self.playlist_ids[label] = UUID(str(row["id"]))
        return self.playlist_ids[label]

    def song(self, label: str, spec: SongSpec, rejected: tuple[UUID, ...] = ()) -> UUID:
        decided = spec.status != "pending"
        row = self.conn.execute(
            """INSERT INTO track_identities
                   (broadcast_artist_id, original_title, normalized_title, normalized_signature,
                    match_status, match_tier, reason_code, reason_detail, rejected_file_ids)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (
                self.name_ids[spec.name],
                label,
                label,
                uuid4().hex,
                spec.status,
                "local_file_fuzzy" if decided else None,
                spec.reason,
                None if spec.reason is None else f"detail of {label}",
                list(rejected),
            ),
        ).fetchone()
        assert row is not None
        song_id = UUID(str(row["id"]))
        self.song_ids[label] = song_id
        if spec.suggested:
            self.conn.execute(
                # A presentable score (85.7, above the 56 floor): the line is likely by its
                # score, not only by its reason.
                """INSERT INTO matches (identity_id, library_file_id, confidence_score)
                   VALUES (%s, %s, 85.7)""",
                (song_id, self.file()),
            )
        for playlist in spec.playlists:
            self.conn.execute(
                """INSERT INTO play_events (identity_id, playlist_id, played_at)
                   VALUES (%s, %s, '2026-11-01T08:00:00Z')""",
                (song_id, self.playlist(playlist)),
            )
        return song_id

    def file(self) -> UUID:
        row = self.conn.execute(
            """INSERT INTO library_files
                   (file_path, file_status, track_title, normalized_title, format, duration_ms)
               VALUES (%s, 'present', 'kiss', 'kiss', 'flac', 200000) RETURNING id""",
            (f"D:/music/{uuid4()}.flac",),
        ).fetchone()
        assert row is not None
        return UUID(str(row["id"]))

    def state(self, label: str) -> tuple[str, str | None]:
        row = self._row(label)
        return row["match_status"], row["reason_code"]

    def _row(self, label: str) -> dict[str, Any]:
        row = self.conn.execute(
            """SELECT match_status, match_tier, reason_code, reason_detail, rejected_file_ids
                 FROM track_identities WHERE id = %s""",
            (self.song_ids[label],),
        ).fetchone()
        assert row is not None
        return dict(row)

    def rewind(self) -> PgBroadcastTrackIdentityRepository:
        return PgBroadcastTrackIdentityRepository(self.conn)


@pytest.mark.parametrize("case", list(REWIND_CASES.values()), ids=list(REWIND_CASES))
def test_rewind_on_link(conn: Conn, case: RewindCase) -> None:
    world = _World(conn, case.names)
    for label, spec in case.songs.items():
        world.song(label, spec)
    before = {label: world.state(label) for label in case.songs}
    # Typed as returning object so the check below may look at what a None command gives back.
    rewind_on_link: Callable[[UUID], object] = world.rewind().rewind_on_link

    # A write command returns nothing (the rulings' CQRS constraint).
    assert rewind_on_link(world.name_ids[LINKED]) is None

    assert {label: world.state(label) for label in case.songs} == {**before, **case.after}


def test_a_rewound_song_loses_its_tier_and_detail(conn: Conn) -> None:
    world = _World(conn, {LINKED: NameSpec()})
    world.song("low", SongSpec(status="needs_review", reason="LOW_CONFIDENCE"))

    world.rewind().rewind_on_link(world.name_ids[LINKED])

    row = world._row("low")
    assert (row["match_status"], row["match_tier"], row["reason_code"], row["reason_detail"]) == (
        "pending",
        None,
        None,
        None,
    )


def test_a_rewound_song_keeps_its_match_row_and_its_rejected_files(conn: Conn) -> None:
    """D13 rewinds the status only, as ``rewind_undecided`` does: the match row stays (the
    next run replaces it), and so do the files Lance rejected for the song."""
    world = _World(conn, {LINKED: NameSpec()})
    rejected = world.file()
    suggested = world.file()
    song_id = world.song(
        "low", SongSpec(status="needs_review", reason="LOW_CONFIDENCE"), rejected=(rejected,)
    )
    conn.execute(
        "INSERT INTO matches (identity_id, library_file_id) VALUES (%s, %s)",
        (song_id, suggested),
    )

    world.rewind().rewind_on_link(world.name_ids[LINKED])

    assert world._row("low")["rejected_file_ids"] == [rejected]
    rows = conn.execute(
        "SELECT library_file_id FROM matches WHERE identity_id = %s", (song_id,)
    ).fetchall()
    assert [row["library_file_id"] for row in rows] == [suggested]


def test_a_rejected_song_rewound_keeps_its_rejection_on_record(conn: Conn) -> None:
    """The rulings note's edge: a song Lance once rejected that a re-check left auto_rejected
    still carries its rejected file; D13 may rewind it, and the file stays on record, so the
    next run sees the rejection (D15(b))."""
    world = _World(conn, {LINKED: NameSpec()})
    rejected = world.file()
    world.song(
        "once_rejected",
        SongSpec(status="auto_rejected", reason="NO_CANDIDATES"),
        rejected=(rejected,),
    )

    world.rewind().rewind_on_link(world.name_ids[LINKED])

    assert world.state("once_rejected") == ("pending", None)
    assert world._row("once_rejected")["rejected_file_ids"] == [rejected]


@pytest.mark.parametrize("case", list(PLAYLIST_CASES.values()), ids=list(PLAYLIST_CASES))
def test_playlists_with_pending_songs(conn: Conn, case: PlaylistsCase) -> None:
    """contract.md:40-41, :57-59 (D13, AUD-R121): the query answers every playlist that plays a
    pending song of the names asked, and it is a read (the rulings' CQRS constraint): no song
    row changes, read back on the query's own transaction. Guard: the two cases expecting no
    playlist (no_names_no_playlists, a_listed_names_pending_line_is_no_work) hold on the stub
    base, as does the read-only check in every case."""
    world = _World(conn, case.names)
    for label, spec in case.songs.items():
        world.song(label, spec)
    for label in case.expected:
        world.playlist(label)
    asked = [world.name_ids[label] for label in case.asked]
    before = {label: world._row(label) for label in case.songs}

    found = world.rewind().playlists_with_pending_songs(asked)

    assert found == {world.playlist_ids[label] for label in case.expected}
    assert {label: world._row(label) for label in case.songs} == before
