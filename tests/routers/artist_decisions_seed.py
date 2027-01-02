"""Seeds for the shared artist names' tests (artist model phase 5 PR 4, SPEC S10 to S12).

Plain INSERTs for the library and the log, so a test says exactly what is stored. The rows of
``library_suggestions`` go in through what writes them today: its port and
``record_different_acts``. Plays go in as play events of a station's playlist, so a count of the
events and the kept counts (``station_identity_plays``, migration 0040) agree.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg

from backend.db.repositories.library_suggestions import PgLibrarySuggestionRepository
from backend.domain.enums import SuggestionReason
from backend.services.shared_name_service import record_different_acts

Conn = psycopg.Connection[Any]

T0 = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)


def seed_artist(
    conn: Conn,
    name: str,
    mbid: str | None = None,
    *,
    disambiguation: str | None = None,
    normalized: str | None = None,
    duplicate: bool = False,
) -> str:
    """An artist; its normalized name is its name in lower case unless given. *duplicate*: the
    linker recorded it as a duplicate of an artist that holds its MBID (AUD-R026)."""
    artist_id = f"artist-{uuid4()}"
    conn.execute(
        """INSERT INTO artists (id, name, sort_name, normalized_name, mbid, disambiguation, origin,
                                needs_enhancement, mb_lookup_at, mb_lookup_outcome)
           VALUES (%s, %s, %s, %s, %s, %s, %s, FALSE, %s, %s)""",
        (
            artist_id,
            name,
            name,
            normalized or name.lower(),
            mbid,
            disambiguation,
            "musicbrainz" if mbid else "local",
            T0 if duplicate else None,
            "duplicate" if duplicate else None,
        ),
    )
    return artist_id


def seed_stub(conn: Conn) -> tuple[str, str]:
    """An artist MusicBrainz hasn't named yet: its name is its MBID. Its id and its MBID."""
    artist_id, mbid = f"artist-{uuid4()}", str(uuid4())
    conn.execute(
        """INSERT INTO artists (id, name, sort_name, mbid, origin, needs_enhancement)
           VALUES (%s, %s, %s, %s, 'musicbrainz', TRUE)""",
        (artist_id, mbid, mbid, mbid),
    )
    return artist_id, mbid


def seed_files(
    conn: Conn,
    artist_id: str,
    tag: str,
    count: int = 1,
    *,
    normalized: str | None = None,
    missing: bool = False,
) -> None:
    """*count* files whose artist tag is *tag*, each credited to the artist and carrying its
    MBID when it has one, as a scan leaves them."""
    for _ in range(count):
        work_id = f"work-{uuid4()}"
        conn.execute(
            "INSERT INTO works (id, title, origin) VALUES (%s, 'Song', 'local')", (work_id,)
        )
        row = conn.execute(
            """INSERT INTO performances (work_id, version_type, length_ms)
               VALUES (%s, 'original', 200000) RETURNING id""",
            (work_id,),
        ).fetchone()
        assert row is not None
        conn.execute(
            """INSERT INTO performance_credits (performance_id, position, artist_id, role)
               VALUES (%s, 0, %s, 'main')""",
            (row["id"], artist_id),
        )
        conn.execute(
            """INSERT INTO library_files
                   (id, file_path, file_status, missing_since, work_id, performance_id,
                    track_title, artist_name, normalized_artist_name, artist_mbid, duration_ms,
                    enrichment_status, format)
               SELECT %(id)s, %(path)s, %(status)s, %(missing_since)s, %(work)s, %(performance)s,
                      'Song', %(tag)s, %(normalized)s, a.mbid, 200000, 'enriched', 'flac'
                 FROM artists a WHERE a.id = %(artist)s""",
            {
                "id": uuid4(),
                "path": f"D:/music/{uuid4()}.flac",
                "status": "missing" if missing else "present",
                "missing_since": T0 if missing else None,
                "work": work_id,
                "performance": row["id"],
                "tag": tag,
                "normalized": normalized or tag.lower(),
                "artist": artist_id,
            },
        )


def seed_shared_name(conn: Conn, normalized: str, *mbids: str) -> None:
    """The name's ``shared_name`` row, written as the scan's sweep writes it."""
    PgLibrarySuggestionRepository(conn).upsert_for_name(
        normalized, SuggestionReason.SHARED_NAME, sorted(mbids), {"shared_titles": []}
    )


def seed_different_acts(conn: Conn, normalized: str, mbid: str) -> None:
    """The name's ``different_acts`` row, written as enrichment writes it."""
    record_different_acts(PgLibrarySuggestionRepository(conn), normalized, mbid)


def seed_played_name(conn: Conn, text: str, plays: int) -> UUID:
    """A log name with one song, played *plays* times on one station."""
    name_id, song_id = uuid4(), uuid4()
    conn.execute(
        """INSERT INTO broadcast_artists (id, original_name, normalized_name, match_status)
           VALUES (%s, %s, %s, 'manual_matched')""",
        (name_id, text, text.lower()),
    )
    conn.execute(
        """INSERT INTO track_identities
               (id, broadcast_artist_id, original_title, normalized_title, normalized_signature,
                match_status)
           VALUES (%s, %s, 'One Song', 'one song', %s, 'manual_matched')""",
        (song_id, name_id, f"{name_id.hex}:one song"),
    )
    station = conn.execute(
        """INSERT INTO stations (call_letters, format_name) VALUES ('KTST', 'AOR')
           ON CONFLICT (call_letters) DO UPDATE SET call_letters = EXCLUDED.call_letters
           RETURNING id"""
    ).fetchone()
    assert station is not None
    playlist = conn.execute(
        "INSERT INTO playlists (name, content_hash, station_id) VALUES (%s, %s, %s) RETURNING id",
        (f"log-{uuid4()}.csv", uuid4().hex, station["id"]),
    ).fetchone()
    assert playlist is not None
    conn.cursor().executemany(
        "INSERT INTO play_events (identity_id, playlist_id, played_at) VALUES (%s, %s, %s)",
        [(song_id, playlist["id"], T0 + timedelta(minutes=n)) for n in range(plays)],
    )
    return name_id


def seed_link(conn: Conn, name_id: UUID, artist_id: str, state: str = "active") -> None:
    conn.execute(
        """INSERT INTO log_name_links
               (broadcast_artist_id, artist_id, mbid, state, origin, strength, evidence)
           SELECT %s, a.id, a.mbid, %s, 'manual', 100, '{"version": 0}' FROM artists a
            WHERE a.id = %s""",
        (name_id, state, artist_id),
    )
