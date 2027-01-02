"""Seeds for the "By artist" view's tests (artist model phase 5 PR 1, SPEC S1, S2).

Plain INSERTs, so a test says exactly what is stored. Plays go in as play events of a playlist
that has a station: a count of the events and the kept counts (``station_identity_plays``,
migration 0040) then agree, and the tests don't say which one the view reads.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg

Conn = psycopg.Connection[Any]

T0 = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)
MATCHED = "manual_matched"


def seed_name(conn: Conn, text: str, status: str = MATCHED) -> UUID:
    """A log name; its normalized name is its text in lower case."""
    name_id = uuid4()
    conn.execute(
        "INSERT INTO broadcast_artists (id, original_name, normalized_name, match_status)"
        " VALUES (%s, %s, %s, %s)",
        (name_id, text, text.lower(), status),
    )
    return name_id


def seed_artist(
    conn: Conn, name: str, mbid: str | None = None, disambiguation: str | None = None
) -> str:
    artist_id = str(uuid4())
    conn.execute(
        "INSERT INTO artists (id, name, sort_name, mbid, disambiguation, origin,"
        " needs_enhancement) VALUES (%s, %s, %s, %s, %s, %s, FALSE)",
        (artist_id, name, name, mbid, disambiguation, "musicbrainz" if mbid else "local"),
    )
    return artist_id


def seed_stub(conn: Conn) -> tuple[str, str]:
    """An artist MusicBrainz hasn't named yet, as the matcher stores one: its name is its MBID.
    Returns its id and its MBID."""
    mbid = str(uuid4())
    return seed_artist(conn, mbid, mbid), mbid


def seed_link(
    conn: Conn,
    name_id: UUID,
    artist_id: str,
    *,
    state: str = "active",
    origin: str = "manual",
    at: datetime = T0,
    evidence: dict[str, object] | None = None,
) -> None:
    conn.execute(
        """INSERT INTO log_name_links
               (broadcast_artist_id, artist_id, mbid, state, origin, strength, evidence,
                created_at)
           SELECT %s, a.id, a.mbid, %s, %s, 100, %s, %s FROM artists a WHERE a.id = %s""",
        (name_id, state, origin, json.dumps({"version": 0, **(evidence or {})}), at, artist_id),
    )


def seed_merge(conn: Conn, artist_id: str, into: str) -> None:
    conn.execute(
        "INSERT INTO artist_merges (artist_id, primary_id) VALUES (%s, %s)", (artist_id, into)
    )


def unmerge(conn: Conn, artist_id: str) -> None:
    conn.execute("DELETE FROM artist_merges WHERE artist_id = %s", (artist_id,))


def seed_song(
    conn: Conn, name_id: UUID, title: str, status: str = MATCHED, *, plays: int = 0
) -> UUID:
    """A song of the log name, played *plays* times on one station."""
    song_id = uuid4()
    conn.execute(
        """INSERT INTO track_identities
               (id, broadcast_artist_id, original_title, normalized_title, normalized_signature,
                match_status)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (song_id, name_id, title, title.lower(), f"{name_id.hex}:{title.lower()}", status),
    )
    if plays:
        station = conn.execute(
            """INSERT INTO stations (call_letters, format_name) VALUES ('KTST', 'AOR')
               ON CONFLICT (call_letters) DO UPDATE SET call_letters = EXCLUDED.call_letters
               RETURNING id"""
        ).fetchone()
        assert station is not None
        playlist = conn.execute(
            "INSERT INTO playlists (name, content_hash, station_id) VALUES (%s, %s, %s)"
            " RETURNING id",
            (f"log-{uuid4()}.csv", uuid4().hex, station["id"]),
        ).fetchone()
        assert playlist is not None
        conn.cursor().executemany(
            "INSERT INTO play_events (identity_id, playlist_id, played_at) VALUES (%s, %s, %s)",
            [(song_id, playlist["id"], T0 + timedelta(minutes=n)) for n in range(plays)],
        )
    return song_id


def seed_played_name(conn: Conn, text: str, plays: int, status: str = MATCHED) -> UUID:
    """A log name with one song, matched and played *plays* times: nothing to review."""
    name_id = seed_name(conn, text, status)
    seed_song(conn, name_id, "One Song", plays=plays)
    return name_id
