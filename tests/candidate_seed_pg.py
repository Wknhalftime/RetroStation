"""``CandidateWorld`` on PostgreSQL (artist model phase 4.3 PR 2a, SPEC S1: the candidate rule's
cases "run against the fake and PostgreSQL"): the identity stage with the Pg repositories the
identity task builds, ``PgSongCandidateRepository`` among them, on the test database. MusicBrainz
is the fake client, as on the fakes.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import DictRow

from backend.db.repositories.artists import PgArtistRepository
from backend.db.repositories.broadcast_artists import PgBroadcastArtistRepository
from backend.db.repositories.broadcast_track_identities import PgBroadcastTrackIdentityRepository
from backend.db.repositories.library_files import PgLibraryFileRepository
from backend.db.repositories.log_name_links import PgLogNameLinkRepository
from backend.db.repositories.log_name_placeholders import PgLogNamePlaceholderRepository
from backend.db.repositories.matches import PgMatchRepository
from backend.db.repositories.song_candidates import PgSongCandidateRepository
from backend.domain.catalog import Artist
from backend.domain.enums import (
    EnrichmentStatus,
    LogNameLinkOrigin,
    LogNameLinkState,
    MatchStatus,
    MatchTier,
    ReasonCode,
)
from backend.domain.library import AudioMetadata, LibraryFile
from backend.services.identity_matching_service import (
    IdentityMatchingRepos,
    match_identities_for_playlist,
)
from backend.services.normalization import (
    compute_normalized_signature,
    normalize_artist,
    normalize_title,
)
from tests.candidate_seed import T0, TITLE, CandidateWorld, Outcome, has_field, new_work
from tests.matching_seed import seed_pg_link

type Conn = psycopg.Connection[DictRow]


class PgCandidateWorld(CandidateWorld):
    def __init__(self, conn: Conn) -> None:
        super().__init__()
        self.conn = conn
        self.files = PgLibraryFileRepository(conn)
        self.works: set[str] = set()
        station = conn.execute(
            "INSERT INTO stations (call_letters, format_name) VALUES ('KCND', 'AOR') RETURNING id"
        ).fetchone()
        assert station is not None
        row = conn.execute(
            """INSERT INTO playlists (name, content_hash, station_id)
               VALUES ('candidates.csv', %s, %s) RETURNING id""",
            (uuid4().hex, station["id"]),
        ).fetchone()
        assert row is not None
        self.playlist_id = UUID(str(row["id"]))

    def name(self, spelling: str, status: MatchStatus = MatchStatus.AUTO_MATCHED) -> UUID:
        row = self.conn.execute(
            """INSERT INTO broadcast_artists (original_name, normalized_name, match_status)
               VALUES (%s, %s, %s) RETURNING id""",
            (spelling, normalize_artist(spelling), status.value),
        ).fetchone()
        assert row is not None
        return UUID(str(row["id"]))

    def song(self, name_id: UUID, title: str = TITLE, rejected: tuple[UUID, ...] = ()) -> UUID:
        name = self.conn.execute(
            "SELECT normalized_name FROM broadcast_artists WHERE id = %s", (name_id,)
        ).fetchone()
        assert name is not None
        row = self.conn.execute(
            """INSERT INTO track_identities
                   (broadcast_artist_id, original_title, normalized_title, normalized_signature,
                    match_status, rejected_file_ids)
               VALUES (%s, %s, %s, %s, 'pending', %s) RETURNING id""",
            (
                name_id,
                title,
                normalize_title(title),
                compute_normalized_signature(name["normalized_name"], title),
                list(rejected),
            ),
        ).fetchone()
        assert row is not None
        song_id = UUID(str(row["id"]))
        self.conn.execute(
            """INSERT INTO play_events (identity_id, playlist_id, played_at)
               VALUES (%s, %s, '2026-11-01T08:00:00Z')""",
            (song_id, self.playlist_id),
        )
        return song_id

    def artist(self, label: str, mbid: str | None) -> Artist:
        artist_id = f"artist-{label}-{uuid4().hex[:6]}"
        self.conn.execute(
            """INSERT INTO artists (id, name, sort_name, normalized_name, mbid)
               VALUES (%s, %s, %s, %s, %s)""",
            (artist_id, label, label, normalize_artist(label), mbid),
        )
        return Artist(id=artist_id, name=label, sort_name=label, mbid=mbid)

    def link(
        self,
        name_id: UUID,
        artist: Artist,
        *,
        origin: LogNameLinkOrigin = LogNameLinkOrigin.AUTOMATIC,
        state: LogNameLinkState = LogNameLinkState.ACTIVE,
        strength: int = 100,
        at: datetime = T0,
    ) -> None:
        # The link adapter writes under a SAVEPOINT, which needs a transaction block; the world's
        # connection is autocommit, so each adapter call opens its own.
        with self.conn.transaction():
            seed_pg_link(
                self.conn,
                name_id,
                artist.id,
                origin=origin,
                state=state,
                strength=strength,
                created_at=at,
            )

    def merge(self, artist: Artist, into: Artist) -> None:
        self.conn.execute(
            "INSERT INTO artist_merges (artist_id, primary_id) VALUES (%s, %s)",
            (artist.id, into.id),
        )

    def _work(self, work: str) -> None:
        if work not in self.works:
            self.conn.execute("INSERT INTO works (id, title) VALUES (%s, 'poison')", (work,))
            self.works.add(work)

    def credit(self, work: str, artist: Artist) -> None:
        self._work(work)
        row = self.conn.execute(
            """INSERT INTO performances (work_id, version_type, length_ms)
               VALUES (%s, 'original', 200000) RETURNING id""",
            (work,),
        ).fetchone()
        assert row is not None
        self.conn.execute(
            """INSERT INTO performance_credits
                   (performance_id, position, artist_id, mbid, credited_name, role)
               VALUES (%s, 0, %s, %s, %s, 'main')""",
            (row["id"], artist.id, artist.mbid, artist.name),
        )

    def file(
        self,
        artist_name: str,
        title: str = TITLE,
        *,
        mbid: str | None = None,
        album_mbid: str | None = None,
        work: str | None = None,
        recording: str | None = None,
        file_id: UUID | None = None,
        missing: bool = False,
    ) -> UUID:
        work_id = work or new_work()
        self._work(work_id)
        file = self.files.upsert(
            LibraryFile(
                # A fixed id is safe across parametrized runs: each test gets a clean database.
                id=file_id or uuid4(),
                file_path=f"D:/music/{uuid4().hex}.flac",
                format="flac",
                enrichment_status=EnrichmentStatus.ENRICHED,
                work_id=work_id,
                audio=AudioMetadata(
                    recording_mbid=recording,
                    artist_mbid=mbid,
                    album_artist_mbid=album_mbid,
                    track_title=title,
                    normalized_title=normalize_title(title),
                    artist_name=artist_name,
                    normalized_artist_name=normalize_artist(artist_name),
                ),
            )
        )
        if missing:
            # The upsert writes every file present; the scan marks one missing like this.
            self.conn.execute(
                """UPDATE library_files SET file_status = 'missing', missing_since = now()
                    WHERE id = %s""",
                (file.id,),
            )
        return file.id

    def set_status(
        self, song_id: UUID, status: MatchStatus, tier: MatchTier, reason: ReasonCode
    ) -> None:
        self.conn.execute(
            """UPDATE track_identities SET match_status = %s, match_tier = %s, reason_code = %s
                WHERE id = %s""",
            (status.value, tier.value, reason.value, song_id),
        )

    def rewind(self, name_id: UUID) -> None:
        with self.conn.transaction():
            PgBroadcastTrackIdentityRepository(self.conn).rewind_on_link(name_id)

    def run(self) -> None:
        extra: dict[str, object] = (
            {"song_candidates": PgSongCandidateRepository(self.conn)}
            if has_field("song_candidates")
            else {}
        )
        repos = IdentityMatchingRepos(
            track_identity_repo=PgBroadcastTrackIdentityRepository(self.conn),
            broadcast_artist_repo=PgBroadcastArtistRepository(self.conn),
            match_repo=PgMatchRepository(self.conn),
            library_file_repo=self.files,
            catalog_repo=PgArtistRepository(self.conn),
            recording_search_reach=self.files,
            link_repo=PgLogNameLinkRepository(self.conn),
            placeholders=PgLogNamePlaceholderRepository(self.conn),
            **extra,  # type: ignore[arg-type]
        )
        with self.conn.transaction():
            match_identities_for_playlist(
                playlist_id=self.playlist_id, repos=repos, mb_client=self.mb
            )

    def outcome(self, song_id: UUID) -> Outcome:
        row = self.conn.execute(
            "SELECT match_status, reason_code FROM track_identities WHERE id = %s", (song_id,)
        ).fetchone()
        assert row is not None
        reason = row["reason_code"]
        return MatchStatus(row["match_status"]), None if reason is None else ReasonCode(reason)

    def shown(self, song_id: UUID) -> UUID | None:
        row = self.conn.execute(
            "SELECT library_file_id FROM matches WHERE identity_id = %s", (song_id,)
        ).fetchone()
        return None if row is None else UUID(str(row["library_file_id"]))

    def tier(self, song_id: UUID) -> MatchTier | None:
        row = self.conn.execute(
            "SELECT match_tier FROM track_identities WHERE id = %s", (song_id,)
        ).fetchone()
        assert row is not None
        return None if row["match_tier"] is None else MatchTier(row["match_tier"])

    def score(self, song_id: UUID) -> float | None:
        row = self.conn.execute(
            "SELECT confidence_score FROM matches WHERE identity_id = %s", (song_id,)
        ).fetchone()
        return None if row is None else float(row["confidence_score"])
