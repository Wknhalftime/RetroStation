"""A link reopens the name's songs: the artist stage's half of D13 (artist model phase 4.3 PR 2a,
SPEC D13, D15; AUD-R121).

While the harness gate holds, the stage calls ``song_rewind.rewind_on_link(name)`` for each name
whose written state is matched (auto_matched or manual_matched), after the name's guarded write
succeeds: section (j)'s wider trigger, accepted by the coordinator 2026-12-27. So a pending
name that already holds an active manual link, which the linker turns manual_matched with no
link written, rewinds too, as a name the linker links does. What the rewind
does to the songs is ``tests/song_link_rewind_cases.py``'s; here it runs on the fakes, so each
case shows both which names the stage rewound and what their songs became.

No rewind: a failing gate (the stage records decisions only), a suggestion, a wait, a name with
no candidate, a listed name, a name the curator decided while the linker read it (its guarded
write fails, AUD-R018), and a second run (the linker plans only pending names). A song Lance
rejected stays rejected (D15(a), Lance 2026-12-27: "Ask me first"); a song held for review
because its name was rejected is released (the coordinator's ruling on ask 5).

The stage reaches songs only through this port (``ArtistMatchingRepos.song_rewind``, None by
default: then nothing is rewound).
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID, uuid4

import pytest

from backend.domain.broadcast import BroadcastTrackIdentity
from backend.domain.enums import (
    LogNameLinkOrigin,
    LogNameLinkState,
    MatchStatus,
    MatchTier,
    ReasonCode,
)
from backend.domain.matching import LogNameLink
from backend.services.artist_matching_service import (
    ArtistMatchingRepos,
    match_artists_for_playlist,
)
from backend.services.linker_service import LinkerInputs
from backend.services.normalization import normalize_artist
from tests.fakes.broadcast_track_identities import FakeBroadcastTrackIdentityRepository
from tests.fakes.log_name_links import FakeLogNameLinkRepository
from tests.fakes.log_name_placeholders import FakeLogNamePlaceholderRepository
from tests.fakes.song_link_rewind import FakeSongLinkRewind
from tests.linker_rig import pin_link_gate
from tests.services.test_guarded_worker_writes import _ArtistsDecidedAfterRead
from tests.services.test_linker_writes_evidence import (
    MATCHED,
    PRINCE,
    SUGGESTED,
    T,
    _creedence,
    _World,
)

Line = tuple[MatchStatus, ReasonCode | None]

REOPENED: Line = (MatchStatus.PENDING, None)


class _Songs:
    """The names' songs, and the rewind port over them, as the stage gets it."""

    def __init__(self, world: _World) -> None:
        self.world = world
        self.store = FakeBroadcastTrackIdentityRepository(artists=world.names)
        self.rewind = FakeSongLinkRewind(self.store, world.names, world.placeholders)
        self.ids: dict[str, UUID] = {}

    def line(
        self, name_id: UUID, title: str, status: MatchStatus, reason: ReasonCode | None
    ) -> None:
        song = self.store.upsert(
            BroadcastTrackIdentity(
                id=uuid4(),
                broadcast_artist_id=name_id,
                original_title=title,
                normalized_title=title.lower(),
                normalized_signature=f"{name_id}|{title.lower()}",
                match_status=status,
                match_tier=None if status == MatchStatus.PENDING else MatchTier.LOCAL_FILE_FUZZY,
                reason_code=reason,
            )
        )
        self.store.register_playlist_identity(self.world.playlist_id, song.id)
        self.ids[title] = song.id

    def state(self, title: str) -> Line:
        song = self.store.get_by_id(self.ids[title])
        assert song is not None
        return song.match_status, song.reason_code

    def states(self) -> dict[str, Line]:
        return {title: self.state(title) for title in self.ids}


def _run(world: _World, songs: _Songs) -> None:
    """One artist stage with the songs' rewind port (the world's own run passes none)."""
    linker = LinkerInputs(
        evidence=world.evidence,
        cache=world.cache,
        decisions=world.decisions,
        aliases=world.aliases,
        thresholds=T,
        run_id=None,
    )
    match_artists_for_playlist(
        playlist_id=world.playlist_id,
        repos=ArtistMatchingRepos(
            broadcast_artist_repo=world.names,
            artist_repo=world.catalog,
            link_repo=world.links,
            placeholders=world.placeholders,
            linker=linker,
            song_rewind=songs.rewind,
        ),
    )


def _prince(world: _World) -> UUID:
    """PRINCE, whom the anchor links to Prince: a rare played title his file holds."""
    _, key = world.act("Prince", PRINCE)
    world.evidence.add_file("purple rain", key)
    return world.pending("PRINCE", "Purple Rain")


def _decided_lines(songs: _Songs, name_id: UUID, prefix: str = "") -> None:
    """A line of each kind an earlier run (or Lance) can leave a name with."""
    songs.line(name_id, f"{prefix}none", MatchStatus.AUTO_REJECTED, ReasonCode.NO_CANDIDATES)
    songs.line(name_id, f"{prefix}low", MatchStatus.NEEDS_REVIEW, ReasonCode.LOW_CONFIDENCE)
    songs.line(name_id, f"{prefix}held", MatchStatus.NEEDS_REVIEW, ReasonCode.NAME_REJECTED)
    songs.line(name_id, f"{prefix}by_hand", MatchStatus.MANUAL_REJECTED, ReasonCode.USER_UNMATCHED)
    songs.line(name_id, f"{prefix}on_air", MatchStatus.AUTO_MATCHED, None)
    songs.line(name_id, f"{prefix}waiting", MatchStatus.PENDING, None)


@pytest.fixture
def world() -> _World:
    return _World()


@pytest.fixture
def gate(tmp_path: Path) -> Path:
    return tmp_path / "link-harness"


def test_a_link_reopens_the_names_undecided_songs(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D13: the linker links PRINCE, and his songs song matching rejected, put in review or
    held are pending again; the one Lance rejected, the one on air and the pending one are as
    they were."""
    pin_link_gate(monkeypatch, gate, T)
    name_id = _prince(world)
    songs = _Songs(world)
    _decided_lines(songs, name_id)

    _run(world, songs)

    assert world.state(name_id) == MATCHED
    assert songs.rewind.rewound_names == [name_id]
    assert songs.states() == {
        "none": REOPENED,
        "low": REOPENED,
        "held": REOPENED,
        "by_hand": (MatchStatus.MANUAL_REJECTED, ReasonCode.USER_UNMATCHED),
        "on_air": (MatchStatus.AUTO_MATCHED, None),
        "waiting": REOPENED,
    }


def test_a_manual_link_the_name_already_holds_reopens_its_songs(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Section (j)'s wider trigger: PRINCE is pending but already holds an active manual link
    to Prince. The linker leaves the link as it is and writes no link (C18); the name's status
    comes from its links, manual_matched, and that written state reopens his held song and the
    one song matching rejected."""
    pin_link_gate(monkeypatch, gate, T)
    prince, key = world.act("Prince", PRINCE)
    world.evidence.add_file("purple rain", key)
    name_id = world.pending("PRINCE", "Purple Rain")
    world.evidence.link_manual(name_id)
    manual = world.links.upsert_link(
        LogNameLink(
            broadcast_artist_id=name_id,
            artist_id=prince.id,
            mbid=PRINCE,
            state=LogNameLinkState.ACTIVE,
            origin=LogNameLinkOrigin.MANUAL,
            strength=100,
            evidence={"version": 0, "tier": "manual", "score": 1.0},
        )
    )
    songs = _Songs(world)
    songs.line(name_id, "held", MatchStatus.NEEDS_REVIEW, ReasonCode.NAME_REJECTED)
    songs.line(name_id, "none", MatchStatus.AUTO_REJECTED, ReasonCode.NO_CANDIDATES)

    _run(world, songs)

    assert world.state(name_id) == (MatchStatus.MANUAL_MATCHED, None)
    assert world.links_of(name_id) == {prince.id: manual}
    assert songs.rewind.rewound_names == [name_id]
    assert songs.states() == {"held": REOPENED, "none": REOPENED}


def test_a_failing_gate_reopens_nothing(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D1: while the gate fails the linker writes nothing, so no name is matched and no song
    is reopened."""
    pin_link_gate(monkeypatch, gate, T, passed=False)
    name_id = _prince(world)
    songs = _Songs(world)
    _decided_lines(songs, name_id)
    before = songs.states()

    _run(world, songs)

    assert songs.rewind.rewound_names == []
    assert songs.states() == before


def test_a_suggestion_reopens_nothing(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """METALLICA, an exact name with no title, gets a suggestion and waits in review: no link
    is active, so its songs stay as they are."""
    pin_link_gate(monkeypatch, gate, T)
    world.act("Metallica", "0a000000-0000-4000-8000-0000000000d1")
    name_id = world.pending("METALLICA")
    songs = _Songs(world)
    _decided_lines(songs, name_id)
    before = songs.states()

    _run(world, songs)

    assert world.state(name_id) == SUGGESTED
    assert songs.rewind.rewound_names == []
    assert songs.states() == before


@pytest.mark.parametrize(
    ("spelling", "played"),
    [("BLUE OYSTER CULT", ("Burnin' for You",)), ("ZZZYX QWERTY", ()), ("SPOT BREAK", ("Jingle",))],
    ids=["waiting", "no-candidate", "listed"],
)
def test_a_name_left_unmatched_reopens_nothing(
    world: _World,
    gate: Path,
    monkeypatch: pytest.MonkeyPatch,
    spelling: str,
    played: tuple[str, ...],
) -> None:
    """A name that waits for its search, one with no candidate and one on the not-an-artist
    list end the stage unmatched (needs_review), so none of their songs is reopened."""
    pin_link_gate(monkeypatch, gate, T)
    world.placeholders = FakeLogNamePlaceholderRepository((normalize_artist("SPOT BREAK"),))
    name_id = world.pending(spelling, *played)
    songs = _Songs(world)
    _decided_lines(songs, name_id)
    before = songs.states()

    _run(world, songs)

    assert world.state(name_id)[0] == MatchStatus.NEEDS_REVIEW
    assert songs.rewind.rewound_names == []
    assert songs.states() == before


def test_a_name_decided_mid_run_is_not_reopened(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AUD-R018: the curator rejects CREEDENCE CLEARWATER just after the linker read it; its
    guarded write fails, so it gets no link and none of its songs is reopened. PRINCE beside it
    is linked and his songs are."""
    pin_link_gate(monkeypatch, gate, T)
    names = _ArtistsDecidedAfterRead()
    world.names = names
    world.links = FakeLogNameLinkRepository(artists=world.catalog, names=names)
    decided = _creedence(world)
    linked = _prince(world)
    names.decide_after_read[decided] = MatchStatus.MANUAL_REJECTED
    songs = _Songs(world)
    _decided_lines(songs, decided, prefix="ccr ")
    _decided_lines(songs, linked, prefix="prince ")

    _run(world, songs)

    assert world.state(decided) == (MatchStatus.MANUAL_REJECTED, None)
    assert songs.rewind.rewound_names == [linked]
    assert songs.state("ccr none") == (MatchStatus.AUTO_REJECTED, ReasonCode.NO_CANDIDATES)
    assert songs.state("prince none") == REOPENED


def test_a_second_run_reopens_nothing_again(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The linker plans only pending names: once PRINCE is linked, a later run doesn't plan
    him, so a song decided after the first rewind stays decided."""
    pin_link_gate(monkeypatch, gate, T)
    name_id = _prince(world)
    songs = _Songs(world)
    _run(world, songs)
    songs.line(name_id, "later", MatchStatus.NEEDS_REVIEW, ReasonCode.LOW_CONFIDENCE)

    _run(world, songs)

    assert songs.rewind.rewound_names == [name_id]
    assert songs.state("later") == (MatchStatus.NEEDS_REVIEW, ReasonCode.LOW_CONFIDENCE)
