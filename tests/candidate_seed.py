"""A song-matching world for phase 4.3 PR 2a's candidate tests (SPEC S1, S2, S7, E1, E5, D15;
AUD-R121): log names, their links, the catalog, merges, files, credits and songs, and the
identity stage run through its public entry point, ``match_identities_for_playlist``, with the
one song-candidate read wired as the identity task wires ``PgSongCandidateRepository``.

``CandidateWorld`` is the interface; ``FakeCandidateWorld`` (here) holds the fakes, and
``PgCandidateWorld`` (``tests/candidate_seed_pg.py``) the Pg repositories on the test database.
SPEC S1 runs ``tests/services/test_one_candidate_rule.py`` on both.

Every song is played on one playlist. A file is "under the name" when its artist name is the
log name's spelling (same-name, C16); otherwise it is reached, if at all, only through a link.
Files get a work of their own unless a test names one, so two files are of one work only when
a test says so.

Today's title scores of the broadcast title "Poison", which the cases are built on (today's
scorer, ``_score_candidates``): "Poison" 100, "Poisons" 92.3, "Poisoned" 85.7, "Poison Ivy"
75, "Venom" 18.2.
"""

from __future__ import annotations

import dataclasses
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from uuid import UUID, uuid4

from backend.domain.broadcast import BroadcastArtist, BroadcastTrackIdentity
from backend.domain.catalog import Artist, ArtistMerge, MergeArtist
from backend.domain.enums import (
    EnrichmentStatus,
    FileStatus,
    LogNameLinkOrigin,
    LogNameLinkState,
    MatchStatus,
    MatchTier,
    ReasonCode,
)
from backend.domain.library import AudioMetadata, LibraryFile
from backend.domain.matching import LogNameLink
from backend.services.identity_matching_service import (
    IdentityMatchingRepos,
    match_identities_for_playlist,
)
from backend.services.normalization import (
    compute_normalized_signature,
    normalize_artist,
    normalize_title,
)
from backend.services.title_scoring import v11_title_score
from tests.fakes.artist_merges import FakeArtistMergeRepository
from tests.fakes.artists import FakeArtistRepository
from tests.fakes.broadcast_artists import FakeBroadcastArtistRepository
from tests.fakes.broadcast_track_identities import FakeBroadcastTrackIdentityRepository
from tests.fakes.library_files import FakeLibraryFileRepository
from tests.fakes.log_name_links import FakeLogNameLinkRepository
from tests.fakes.matches import FakeMatchRepository
from tests.fakes.mb_client import FakeMbClient
from tests.fakes.recording_search_reach import FakeRecordingSearchReach
from tests.fakes.song_candidates import FakePerformanceCredits, FakeSongCandidateRepository
from tests.fakes.song_link_rewind import FakeSongLinkRewind

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
TITLE = "Poison"

Outcome = tuple[MatchStatus, ReasonCode | None]
AUTO: Outcome = (MatchStatus.AUTO_MATCHED, None)
TIE: Outcome = (MatchStatus.NEEDS_REVIEW, ReasonCode.AMBIGUOUS_GAP)
LOW: Outcome = (MatchStatus.NEEDS_REVIEW, ReasonCode.LOW_CONFIDENCE)
HIDDEN: Outcome = (MatchStatus.AUTO_REJECTED, ReasonCode.LOW_CONFIDENCE)
# Nothing at all for the song: Tier 2's code (a pending or rejected name, matched by name) ...
NO_CANDIDATES: Outcome = (MatchStatus.AUTO_REJECTED, ReasonCode.NO_CANDIDATES)
# ... and Tier 1's (a matched name with an active link), as today and as locked tests pin.
NO_LOCAL: Outcome = (MatchStatus.AUTO_REJECTED, ReasonCode.NO_LOCAL_FILES)

# Fixed file ids for ties whose shown file a test asserts. Today's ranking breaks equal scores
# by file id, ascending: give the expected shown file LATE_ID and the other tied file EARLY_ID,
# so a pick by id order always shows the wrong file.
EARLY_ID = UUID("00000000-0000-4000-8000-000000000001")
LATE_ID = UUID("ffffffff-ffff-4fff-bfff-ffffffffffff")


def has_field(name: str) -> bool:
    """Whether IdentityMatchingRepos has *name* yet.

    At the base (9753b8a8) this never runs: the world modules fail on import, since they
    import the new fakes and ports (``tests/fakes/song_candidates.py``,
    ``tests/fakes/song_link_rewind.py``, ``PgSongCandidateRepository``), which import names that
    don't exist yet. It matters only once those modules import but IdentityMatchingRepos lacks
    the ``song_candidates`` field (the stub spike, or mid-build): the world then leaves the field
    out instead of failing with a TypeError, so a case fails on its own assertion
    (test_song_ports_wiring.py pins the field itself)."""
    return name in {f.name for f in dataclasses.fields(IdentityMatchingRepos)}


class CandidateWorld(ABC):
    """What the candidate tests build and read, on either backend."""

    def __init__(self) -> None:
        self.mb = FakeMbClient()
        self.playlist_id = uuid4()

    # --- building ---------------------------------------------------------------------------

    @abstractmethod
    def name(self, spelling: str, status: MatchStatus = MatchStatus.AUTO_MATCHED) -> UUID: ...

    @abstractmethod
    def song(self, name_id: UUID, title: str = TITLE, rejected: tuple[UUID, ...] = ()) -> UUID:
        """The name's line of *title*, played on the world's playlist, with *rejected* files
        on record."""

    @abstractmethod
    def artist(self, label: str, mbid: str | None) -> Artist: ...

    @abstractmethod
    def link(
        self,
        name_id: UUID,
        artist: Artist,
        *,
        origin: LogNameLinkOrigin = LogNameLinkOrigin.AUTOMATIC,
        state: LogNameLinkState = LogNameLinkState.ACTIVE,
        strength: int = 100,
        at: datetime = T0,
    ) -> None: ...

    @abstractmethod
    def merge(self, artist: Artist, into: Artist) -> None: ...

    @abstractmethod
    def credit(self, work: str, artist: Artist) -> None:
        """A performance of *work* credits *artist* (its id and MBID)."""

    @abstractmethod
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
        """A file of *title* under *artist_name*, tagged with *mbid* (and *album_mbid* as its
        album artist), of *work* or a work of its own, of *recording* (its recording MBID) if
        given, with id *file_id* if given (unique within a test), else a random one; present,
        or MISSING from disk with *missing* (the coordinator's N1, 2026-12-27)."""

    @abstractmethod
    def set_status(
        self, song_id: UUID, status: MatchStatus, tier: MatchTier, reason: ReasonCode
    ) -> None:
        """Leave the song decided as an earlier stage would have (its rejected files kept)."""

    @abstractmethod
    def rewind(self, name_id: UUID) -> None:
        """D13's rewind of the name's undecided songs, through the backend's rewind port."""

    # --- running and reading ----------------------------------------------------------------

    @abstractmethod
    def run(self) -> None:
        """The identity stage on the world's playlist."""

    @abstractmethod
    def outcome(self, song_id: UUID) -> Outcome: ...

    @abstractmethod
    def shown(self, song_id: UUID) -> UUID | None:
        """The file the song's match row names (its match, or the suggestion in review)."""

    @abstractmethod
    def tier(self, song_id: UUID) -> MatchTier | None: ...

    @abstractmethod
    def score(self, song_id: UUID) -> float | None:
        """The score the song's match row keeps (its ``confidence_score``); None: no row.

        contract.md:333-334 (a tie's score is the shared score) and :338 (rule 5 keeps the
        link-only file's score)."""


def new_work() -> str:
    return f"work-{uuid4().hex[:8]}"


class FakeCandidateWorld(CandidateWorld):
    """The world on the fakes. With ``wire_candidates=False`` the stage gets no candidate port:
    the rule composed from the other ports (the locked rigs' path). With ``reach`` the stage
    gets Step B's reach port (AUD-R031) over the files; with ``trial`` it runs in title-scoring
    trial mode (AUD-R100), as the identity task always does."""

    def __init__(
        self, *, wire_candidates: bool = True, reach: bool = False, trial: bool = False
    ) -> None:
        super().__init__()
        self.wire_candidates = wire_candidates
        self.trial = trial
        self.names = FakeBroadcastArtistRepository()
        self.catalog = FakeArtistRepository()
        self.files = FakeLibraryFileRepository()
        self.matches = FakeMatchRepository()
        self.merges = FakeArtistMergeRepository()
        self.credits = FakePerformanceCredits()
        self.links = FakeLogNameLinkRepository(artists=self.catalog, names=self.names)
        self.songs = FakeBroadcastTrackIdentityRepository(artists=self.names)
        self.candidates = FakeSongCandidateRepository(
            self.names, self.links, self.catalog, self.files, self.merges, self.credits
        )
        self.reach = FakeRecordingSearchReach(self.files) if reach else None

    def name(self, spelling: str, status: MatchStatus = MatchStatus.AUTO_MATCHED) -> UUID:
        artist = self.names.upsert(
            BroadcastArtist(
                id=uuid4(),
                original_name=spelling,
                normalized_name=normalize_artist(spelling),
                match_status=status,
            )
        )
        return artist.id

    def song(self, name_id: UUID, title: str = TITLE, rejected: tuple[UUID, ...] = ()) -> UUID:
        name = self.names.get_by_id(name_id)
        assert name is not None
        song = self.songs.upsert(
            BroadcastTrackIdentity(
                id=uuid4(),
                broadcast_artist_id=name_id,
                original_title=title,
                normalized_title=normalize_title(title),
                normalized_signature=compute_normalized_signature(name.normalized_name, title),
                rejected_file_ids=rejected,
            )
        )
        self.songs.register_playlist_identity(self.playlist_id, song.id)
        return song.id

    def artist(self, label: str, mbid: str | None) -> Artist:
        artist = self.catalog.upsert(
            Artist(id=f"artist-{label}", name=label, sort_name=label, mbid=mbid)
        )
        self.merges.artists[artist.id] = MergeArtist(id=artist.id, name=label, mbid=mbid)
        return artist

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
        self.links.upsert_link(
            LogNameLink(
                broadcast_artist_id=name_id,
                artist_id=artist.id,
                mbid=artist.mbid,
                state=state,
                origin=origin,
                strength=strength,
                evidence={"version": 0},
                created_at=at,
            )
        )

    def merge(self, artist: Artist, into: Artist) -> None:
        self.merges.add_merge(ArtistMerge(artist_id=artist.id, primary_id=into.id))

    def credit(self, work: str, artist: Artist) -> None:
        self.credits.credit(work, artist_id=artist.id, mbid=artist.mbid)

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
        file = LibraryFile(
            id=file_id or uuid4(),
            file_path=f"/music/{uuid4().hex}.flac",
            format="flac",
            enrichment_status=EnrichmentStatus.ENRICHED,
            file_status=FileStatus.MISSING if missing else FileStatus.PRESENT,
            work_id=work or new_work(),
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
        self.files.upsert(file)
        return file.id

    def set_status(
        self, song_id: UUID, status: MatchStatus, tier: MatchTier, reason: ReasonCode
    ) -> None:
        self.songs.update_match_status(song_id, status, tier, reason)

    def rewind(self, name_id: UUID) -> None:
        FakeSongLinkRewind(self.songs, self.names).rewind_on_link(name_id)

    def repos(self) -> IdentityMatchingRepos:
        """The stage's ports, as the identity task wires them (on the fakes)."""
        wired = self.wire_candidates and has_field("song_candidates")
        extra: dict[str, object] = {"song_candidates": self.candidates} if wired else {}
        return IdentityMatchingRepos(
            track_identity_repo=self.songs,
            broadcast_artist_repo=self.names,
            match_repo=self.matches,
            library_file_repo=self.files,
            catalog_repo=self.catalog,
            link_repo=self.links,
            recording_search_reach=self.reach,
            **extra,  # type: ignore[arg-type]
        )

    def run(self) -> None:
        match_identities_for_playlist(
            playlist_id=self.playlist_id,
            repos=self.repos(),
            mb_client=self.mb,
            trial_title_score=v11_title_score if self.trial else None,
        )

    def outcome(self, song_id: UUID) -> Outcome:
        song = self.songs.get_by_id(song_id)
        assert song is not None
        return song.match_status, song.reason_code

    def shown(self, song_id: UUID) -> UUID | None:
        match = self.matches.get_by_identity(song_id)
        return None if match is None else match.library_file_id

    def tier(self, song_id: UUID) -> MatchTier | None:
        song = self.songs.get_by_id(song_id)
        assert song is not None
        return song.match_tier

    def score(self, song_id: UUID) -> float | None:
        match = self.matches.get_by_identity(song_id)
        return None if match is None else match.confidence_score
