"""FakeSongLinkRewind answers like the Pg adapter (artist model phase 4.3 PR 2a, SPEC D13, D15;
AUD-R121): the cases in ``tests/song_link_rewind_cases.py``, run here on the fakes and in
``tests/integration/test_song_link_rewind_pg.py`` on PostgreSQL. The fake holds no match rows,
so a case song's ``suggested`` changes nothing here."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID, uuid4

import pytest

from backend.domain.broadcast import BroadcastArtist, BroadcastTrackIdentity
from backend.domain.enums import MatchStatus, MatchTier, PlaceholderSource, ReasonCode
from backend.repositories.song_link_rewind import SongLinkRewindRepository
from tests.fakes.broadcast_artists import FakeBroadcastArtistRepository
from tests.fakes.broadcast_track_identities import FakeBroadcastTrackIdentityRepository
from tests.fakes.log_name_placeholders import FakeLogNamePlaceholderRepository
from tests.fakes.song_link_rewind import FakeSongLinkRewind
from tests.song_link_rewind_cases import (
    LINKED,
    PLAYLIST_CASES,
    REWIND_CASES,
    NameSpec,
    PlaylistsCase,
    RewindCase,
    SongSpec,
)


class _World:
    def __init__(self, names: dict[str, NameSpec]) -> None:
        self.names = FakeBroadcastArtistRepository()
        self.songs = FakeBroadcastTrackIdentityRepository(artists=self.names)
        self.placeholders = FakeLogNamePlaceholderRepository()
        self.name_ids: dict[str, UUID] = {}
        self.song_ids: dict[str, UUID] = {}
        self.playlist_ids: dict[str, UUID] = {}
        for label, spec in names.items():
            normalized = f"name {label}"
            name = self.names.upsert(
                BroadcastArtist(
                    id=uuid4(),
                    original_name=label.upper(),
                    normalized_name=normalized,
                    match_status=MatchStatus(spec.status),
                )
            )
            self.name_ids[label] = name.id
            if spec.listed:
                self.placeholders.add(normalized, PlaceholderSource.CURATOR)

    def playlist(self, label: str) -> UUID:
        return self.playlist_ids.setdefault(label, uuid4())

    def song(self, label: str, spec: SongSpec, rejected: tuple[UUID, ...] = ()) -> None:
        decided = spec.status != "pending"
        song = self.songs.upsert(
            BroadcastTrackIdentity(
                id=uuid4(),
                broadcast_artist_id=self.name_ids[spec.name],
                original_title=label,
                normalized_title=label,
                normalized_signature=f"{spec.name}|{label}",
                match_status=MatchStatus(spec.status),
                match_tier=MatchTier.LOCAL_FILE_FUZZY if decided else None,
                reason_code=None if spec.reason is None else ReasonCode(spec.reason),
                reason_detail=None if spec.reason is None else f"detail of {label}",
                rejected_file_ids=rejected,
            )
        )
        self.song_ids[label] = song.id
        for playlist in spec.playlists:
            self.songs.register_playlist_identity(self.playlist(playlist), song.id)

    def state(self, label: str) -> tuple[str, str | None]:
        song = self.songs.get_by_id(self.song_ids[label])
        assert song is not None
        return song.match_status.value, None if song.reason_code is None else song.reason_code

    def rewind(self) -> SongLinkRewindRepository:
        return FakeSongLinkRewind(self.songs, self.names, self.placeholders)


@pytest.mark.parametrize("case", list(REWIND_CASES.values()), ids=list(REWIND_CASES))
def test_rewind_on_link(case: RewindCase) -> None:
    world = _World(case.names)
    for label, spec in case.songs.items():
        world.song(label, spec)
    before = {label: world.state(label) for label in case.songs}
    # Typed as returning object so the check below may look at what a None command gives back.
    rewind_on_link: Callable[[UUID], object] = world.rewind().rewind_on_link

    # A write command returns nothing (the rulings' CQRS constraint).
    assert rewind_on_link(world.name_ids[LINKED]) is None

    assert {label: world.state(label) for label in case.songs} == {**before, **case.after}


def test_a_rewound_song_loses_its_tier_and_detail() -> None:
    world = _World({LINKED: NameSpec()})
    world.song("low", SongSpec(status="needs_review", reason="LOW_CONFIDENCE"))

    world.rewind().rewind_on_link(world.name_ids[LINKED])

    song = world.songs.get_by_id(world.song_ids["low"])
    assert song is not None
    assert (song.match_status, song.match_tier, song.reason_code, song.reason_detail) == (
        MatchStatus.PENDING,
        None,
        None,
        None,
    )


@pytest.mark.parametrize("case", list(PLAYLIST_CASES.values()), ids=list(PLAYLIST_CASES))
def test_playlists_with_pending_songs(case: PlaylistsCase) -> None:
    """contract.md:40-41, :57-59 (D13, AUD-R121): the query answers every playlist that plays a
    pending song of the names asked, and it is a read (the rulings' CQRS constraint): no song
    changes. Guard: the fake is test code, so every case holds on the stub base too."""
    world = _World(case.names)
    for label, spec in case.songs.items():
        world.song(label, spec)
    asked = [world.name_ids[label] for label in case.asked]
    before = {label: world.state(label) for label in case.songs}

    found = world.rewind().playlists_with_pending_songs(asked)

    assert found == {world.playlist_ids[label] for label in case.expected}
    assert {label: world.state(label) for label in case.songs} == before


def test_a_rejected_song_rewound_keeps_its_rejection_on_record() -> None:
    """The rulings note's edge: a song Lance once rejected that a re-check left auto_rejected
    still carries its rejected file; D13 may rewind it, and the file stays on record (D15(b))."""
    world = _World({LINKED: NameSpec()})
    rejected = uuid4()
    world.song(
        "once_rejected",
        SongSpec(status="auto_rejected", reason="NO_CANDIDATES"),
        rejected=(rejected,),
    )

    world.rewind().rewind_on_link(world.name_ids[LINKED])

    song = world.songs.get_by_id(world.song_ids["once_rejected"])
    assert song is not None
    assert (song.match_status, song.rejected_file_ids) == (MatchStatus.PENDING, (rejected,))
