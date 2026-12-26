"""E2E integration test: full library pipeline.

Tests the complete flow:
  ingest KAZR CSV → artist matching → insert library file → identity matching

Verifies that at least one identity gets AUTO_MATCHED when a library file
exists for a matched artist.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.db.repositories.artists import PgArtistRepository
from backend.db.repositories.broadcast_artists import PgBroadcastArtistRepository
from backend.db.repositories.broadcast_days import PgBroadcastDayRepository
from backend.db.repositories.broadcast_play_events import PgBroadcastPlayEventRepository
from backend.db.repositories.broadcast_playlists import PgBroadcastPlaylistRepository
from backend.db.repositories.broadcast_stations import PgBroadcastStationRepository
from backend.db.repositories.broadcast_track_identities import PgBroadcastTrackIdentityRepository
from backend.db.repositories.library_files import PgLibraryFileRepository
from backend.db.repositories.log_name_links import PgLogNameLinkRepository
from backend.db.repositories.matches import PgMatchRepository
from backend.db.repositories.recordings import PgRecordingRepository
from backend.domain.broadcast import BroadcastStation
from backend.domain.catalog import Recording
from backend.domain.enums import EnrichmentStatus
from backend.domain.library import AudioMetadata, LibraryFile
from backend.services.artist_matching_service import (
    ArtistMatchingRepos,
    match_artists_for_playlist,
)
from backend.services.identity_matching_service import (
    IdentityMatchingRepos,
    match_identities_for_playlist,
)
from backend.services.ingestion_service import ingest_csv
from backend.services.normalization import normalize_title
from tests.fakes.mb_client import FakeMbClient
from tests.integration.song_together_seed import credit_work
from tests.linker_rig import credit_file, pg_linker_inputs, pin_link_gate, task_thresholds

FIXTURE_PATH = Path(__file__).parent.parent / "fixtures" / "KAZR-FakeData.csv"
METALLICA_ID = "artist-metallica-lib"
METALLICA_MBID = "0a000000-0000-4000-8000-00000000e2e1"


@pytest.mark.slow
def test_library_pipeline_auto_match(
    migrated_db: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Full pipeline: ingest → artist match → library file → identity match.

    After inserting a library file for the Metallica MBID that matches
    a known identity title from the KAZR fixture, at least one identity
    should be AUTO_MATCHED.
    """
    pin_link_gate(monkeypatch, tmp_path / "link-harness", task_thresholds())
    with psycopg.connect(migrated_db, row_factory=dict_row) as conn:
        # --- Setup ---
        station = PgBroadcastStationRepository(conn).create(
            BroadcastStation(
                id=uuid4(),
                call_letters="KAZR-LIB-E2E",
                name="KAZR Library E2E",
            )
        )

        # --- Step 1: Ingest CSV ---
        file_bytes = FIXTURE_PATH.read_bytes()
        result = ingest_csv(
            file_bytes=file_bytes,
            file_name="KAZR-LIB-E2E.csv",
            station_id=str(station.id),
            playlist_repo=PgBroadcastPlaylistRepository(conn),
            broadcast_artist_repo=PgBroadcastArtistRepository(conn),
            track_identity_repo=PgBroadcastTrackIdentityRepository(conn),
            play_event_repo=PgBroadcastPlayEventRepository(conn),
            broadcast_day_repo=PgBroadcastDayRepository(conn),
        )
        conn.commit()

        from uuid import UUID

        playlist_id = UUID(result.playlist_id)

        assert result.rows_processed >= 3166
        assert result.artists_created >= 100

        # --- Step 2: Artist matching ---
        # The artist stage is the linker (phase 4.3, S8), its gate pinned passing. Metallica
        # is in the catalog, and a file of one of METALLICA's played titles credits it, so the
        # linker's owned-song anchor links the name (C67). Another of its titles is the one
        # this test's library file holds later.
        metallica_titles = [
            row["normalized_title"]
            for row in conn.execute(
                "SELECT DISTINCT li.normalized_title FROM track_identities li"
                " JOIN broadcast_artists la ON la.id = li.broadcast_artist_id"
                " WHERE la.normalized_name = 'metallica' ORDER BY li.normalized_title"
            ).fetchall()
        ]
        assert len(metallica_titles) >= 2, "the fixture plays two Metallica titles"
        anchor_title = metallica_titles[-1]
        conn.execute(
            "INSERT INTO artists (id, name, sort_name, normalized_name, mbid)"
            " VALUES (%s, 'Metallica', 'Metallica', 'metallica', %s)",
            (METALLICA_ID, METALLICA_MBID),
        )
        credit_file(conn, anchor_title, METALLICA_ID)
        conn.commit()

        match_artists_for_playlist(
            playlist_id=playlist_id,
            repos=ArtistMatchingRepos(
                broadcast_artist_repo=PgBroadcastArtistRepository(conn),
                artist_repo=PgArtistRepository(conn),
                link_repo=PgLogNameLinkRepository(conn),
                linker=pg_linker_inputs(conn),
            ),
        )
        conn.commit()

        # Confirm Metallica was matched
        metallica_rows = conn.execute(
            "SELECT la.id FROM broadcast_artists la WHERE la.normalized_name = 'metallica'"
        ).fetchall()
        assert len(metallica_rows) >= 1, "Metallica log_artist not found"
        metallica_log_id = metallica_rows[0]["id"]

        # The linker's link is a log_name_links row to the catalog Metallica.
        artist_link_row = conn.execute(
            "SELECT artist_id, mbid, state FROM log_name_links WHERE broadcast_artist_id = %s",
            (metallica_log_id,),
        ).fetchone()
        assert artist_link_row is not None, "No link found for Metallica"
        assert (artist_link_row["artist_id"], artist_link_row["state"]) == (
            METALLICA_ID,
            "active",
        )
        linked_artist_id = artist_link_row["artist_id"]

        # --- Step 3: A Metallica identity from the fixture, not the anchor's title ---
        target_identity = conn.execute(
            "SELECT li.id, li.original_title FROM track_identities li"
            " WHERE li.broadcast_artist_id = %s AND li.normalized_title = %s LIMIT 1",
            (metallica_log_id, metallica_titles[0]),
        ).fetchone()
        assert target_identity is not None, "No identities found for Metallica"
        target_title = target_identity["original_title"]

        # --- Step 4: Insert canonical Artist + Work + Recording + library file ---
        # A match line's work is its file's work (3b PR 5b, S7), so the
        # auto-matcher can only report a work the file is on. Seed a real Work,
        # link the Recording to it, and set lib_file.work_id.
        # The linker linked Metallica's broadcast row to the catalog Metallica.
        # ResolvedArtistMbidStrategy reads its MBID and proceeds to the library
        # lookup. The work goes on it: a performance of it credits Metallica (a
        # work's artists since S7).
        work_mbid = "mbid-work-" + uuid4().hex[:8]
        conn.execute(
            "INSERT INTO works (id, title) VALUES (%s, %s)",
            (work_mbid, target_title),
        )
        credit_work(conn, work_mbid, linked_artist_id)
        recording_mbid = "mbid-rec-" + uuid4().hex[:8]
        recording = Recording(
            id=recording_mbid,
            title=target_title,
            work_id=work_mbid,
            needs_enhancement=False,
        )
        PgRecordingRepository(conn).upsert(recording)

        # Use the normalized title on the library file so fuzzy scoring
        # against identity.normalized_title is an exact match (score = 100).
        # This exercises the unconditional MB_AUTO_LINK_SCORE gate so the
        # lone-candidate has_competitor guard doesn't intervene.
        lib_file = LibraryFile(
            id=uuid4(),
            file_path=f"/music/metallica/{target_title.lower().replace(' ', '_')}.flac",
            format="flac",
            enrichment_status=EnrichmentStatus.ENRICHED,
            recording_id=recording_mbid,
            work_id=work_mbid,
            audio=AudioMetadata(
                artist_mbid=METALLICA_MBID,
                track_title=normalize_title(target_title),
                artist_name="Metallica",
                normalized_artist_name="metallica",
            ),
        )
        PgLibraryFileRepository(conn).upsert(lib_file)
        conn.commit()

        # --- Step 5: Identity matching ---
        work_ids = match_identities_for_playlist(
            playlist_id=playlist_id,
            repos=IdentityMatchingRepos(
                track_identity_repo=PgBroadcastTrackIdentityRepository(conn),
                broadcast_artist_repo=PgBroadcastArtistRepository(conn),
                match_repo=PgMatchRepository(conn),
                library_file_repo=PgLibraryFileRepository(conn),
                catalog_repo=PgArtistRepository(conn),
                link_repo=PgLogNameLinkRepository(conn),
            ),
            mb_client=FakeMbClient({}),
        )
        conn.commit()

        # --- Verify: at least one identity is AUTO_MATCHED ---
        auto_matched_rows = conn.execute(
            "SELECT count(*) AS cnt FROM track_identities WHERE match_status = 'auto_matched'"
        ).fetchone()
        assert auto_matched_rows is not None
        assert auto_matched_rows["cnt"] >= 1, (
            "Expected at least one AUTO_MATCHED identity after library file insert"
        )

        # The matched identity's match row should reference the library file
        match_row = conn.execute(
            "SELECT m.library_file_id FROM matches m "
            "JOIN track_identities li ON li.id = m.identity_id "
            "WHERE li.match_status = 'auto_matched' AND li.id = %s",
            (target_identity["id"],),
        ).fetchone()
        assert match_row is not None, "No match row found for AUTO_MATCHED identity"
        assert match_row["library_file_id"] == lib_file.id

        # work_ids returned should contain the seeded work_mbid — the
        # auto-matcher emits real works(id) refs only (no recording_id
        # stand-ins): the works of the matched files.
        assert work_mbid in work_ids
