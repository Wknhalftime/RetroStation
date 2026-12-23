"""The artist stage is the linker, always (artist model phase 4.3 PR 1, SPEC D1, D8, S8;
AUD-R111, AUD-R117, AUD-R120).

Phase 4.3 retires the old artist stage, its engines and the setting that chose the linker.
``match_artists_for_playlist(playlist_id, repos, progress)`` always runs the linker, and the
linker writes only while the harness gate holds: ``link_gate.harness_passed`` at the run's own
thresholds (``repos.linker.thresholds``), asked once at every run.

- The stage's shape: ``ArtistMatchingRepos`` holds the log names, the catalog, the linker's
  ports (required: there is no other stage to fall back to), the link store and the
  not-an-artist list, and nothing else: no mapping rules, no matches, no songs and no
  MusicBrainz client. ``LinkerInputs`` holds no settings.
- While the gate holds, the linker writes (what it writes is test_linker_writes_evidence.py's).
- While the gate fails, the linker decides every pending name it may read, records its
  decisions and writes nothing else: every name and every song stays pending, a listed name
  too, and progress still ticks once per name. A report made at other thresholds is no pass.
- The artist stage touches no song either way: DEFERRED_RETRY is no longer an artist reason
  (D8), and a name the linker leaves waiting or with no candidate starts no cascade.
- AUD-R018, re-seated from the retired stage's cases (test_guarded_worker_writes.py's G2 and
  test_rejected_links_stay_rejected.py's): a name the curator decides while the linker reads it
  keeps the decision, gets no link and makes no artist, while the name beside it is written as
  usual; a decision made meanwhile also wins over a rejected pair's hold-back.
- A rewound name whose suggestion the linker no longer finds stays LINK_SUGGESTED, its song
  pending (test_status_from_links.py's case, re-seated).
- An artist the linker makes from a MusicBrainz credit is in the catalog before its link is
  written: the link store refuses a link to an artist it doesn't hold.
"""

from __future__ import annotations

import dataclasses
import inspect
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest

from backend.domain.enums import (
    LinkKind,
    LogNameLinkOrigin,
    LogNameLinkState,
    MatchStatus,
    ReasonCode,
)
from backend.domain.linking import LinkingThresholds
from backend.domain.matching import LogNameLink
from backend.services import link_gate
from backend.services.artist_matching_service import (
    ArtistMatchingRepos,
    match_artists_for_playlist,
)
from backend.services.linker_service import LinkerInputs
from backend.services.normalization import normalize_artist
from tests.fakes.log_name_links import FakeLogNameLinkRepository
from tests.fakes.log_name_placeholders import FakeLogNamePlaceholderRepository
from tests.linker_rig import pin_link_gate
from tests.services.test_guarded_worker_writes import _ArtistsDecidedAfterRead
from tests.services.test_linker_writes_evidence import (
    CCR,
    MATCHED,
    PENDING_SONG,
    PRINCE,
    SUGGESTED,
    T,
    _creedence,
    _Ticks,
    _World,
)

PENDING = (MatchStatus.PENDING, None)


@pytest.fixture
def world() -> _World:
    return _World()


@pytest.fixture
def gate(tmp_path: Path) -> Path:
    """The folder the gate reads; each case writes its own report into it."""
    return tmp_path / "link-harness"


def _prince(world: _World) -> UUID:
    """PRINCE, which the anchor links to Prince: a rare played title his file holds."""
    _, key = world.act("Prince", PRINCE)
    world.evidence.add_file("purple rain", key)
    return world.pending("PRINCE", "Purple Rain")


def _racing(world: _World) -> _ArtistsDecidedAfterRead:
    """The world's log names, as a store the curator writes to just after the linker read the
    pending names (AUD-R018's race). Call before any name is made."""
    names = _ArtistsDecidedAfterRead()
    world.names = names
    world.links = FakeLogNameLinkRepository(artists=world.catalog, names=names)
    return names


# --- the stage's shape ----------------------------------------------------------------------------


def test_the_stage_takes_the_linker_and_nothing_else() -> None:
    """S8, AUD-R111, AUD-R117: the old stage's ports are gone, and the linker's are required."""
    fields = {f.name: f for f in dataclasses.fields(ArtistMatchingRepos)}

    assert set(fields) == {
        "broadcast_artist_repo",
        "artist_repo",
        "linker",
        "link_repo",
        "placeholders",
    }
    assert fields["linker"].default is dataclasses.MISSING
    assert fields["linker"].default_factory is dataclasses.MISSING
    assert {f.name for f in dataclasses.fields(LinkerInputs)} == {
        "evidence",
        "cache",
        "decisions",
        "aliases",
        "thresholds",
        "run_id",
    }
    assert list(inspect.signature(match_artists_for_playlist).parameters) == [
        "playlist_id",
        "repos",
        "progress",
    ]


# --- the gate -------------------------------------------------------------------------------------


@pytest.mark.parametrize("passed", [True, False], ids=["gate-holds", "gate-fails"])
def test_the_stage_asks_the_gate_once_a_run_at_its_own_thresholds(
    world: _World, monkeypatch: pytest.MonkeyPatch, passed: bool
) -> None:
    """D1: the stage asks ``link_gate.harness_passed`` with ``repos.linker.thresholds``, once
    at every run, and its answer alone decides whether the linker writes."""
    asked: list[LinkingThresholds] = []

    def harness_passed(thresholds: LinkingThresholds) -> bool:
        asked.append(thresholds)
        return passed

    monkeypatch.setattr(link_gate, "harness_passed", harness_passed)
    name_id = _prince(world)

    world.run()
    world.run()

    assert asked == [T, T]
    assert world.state(name_id) == (MATCHED if passed else PENDING)


def test_a_passing_gate_links_and_suggests(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D1: PRINCE's anchor links him; METALLICA, an exact name with no title, is one signal,
    so a suggestion. Each name's status comes from its links (C36)."""
    pin_link_gate(monkeypatch, gate, T)
    linked = _prince(world)
    metallica, _ = world.act("Metallica", "0a000000-0000-4000-8000-0000000000d1")
    suggested = world.pending("METALLICA")

    world.run()

    assert world.state(linked) == MATCHED
    assert set(world.states_of(linked).values()) == {LogNameLinkState.ACTIVE}
    assert world.state(suggested) == SUGGESTED
    assert world.states_of(suggested) == {metallica.id: LogNameLinkState.SUGGESTED}


def test_a_report_at_other_thresholds_is_no_pass(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D16: the newest report passed, but at other thresholds than the run's, so the linker
    only records its decisions."""
    pin_link_gate(monkeypatch, gate, replace(T, title_lead=T.title_lead + 1))
    name_id = _prince(world)

    world.run()

    assert world.state(name_id) == PENDING
    assert world.links_of(name_id) == {}
    assert world.decided(name_id) == {(LinkKind.LINK, f"mbid:{PRINCE}")}


def test_a_failing_gate_leaves_every_name_and_song_pending(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S8, D1: a name the linker would link, one waiting for its search, one with nothing at
    all and a listed one all stay pending with their songs; nothing is linked, made or named;
    the linker's decisions are recorded (a name with no candidate has none to record), the
    listed name is not read, and progress ticks once per name."""
    pin_link_gate(monkeypatch, gate, T, passed=False)
    world.placeholders = FakeLogNamePlaceholderRepository((normalize_artist("SPOT BREAK"),))
    linked = _creedence(world)
    waiting = world.pending("BLUE OYSTER CULT", "Burnin' for You")
    nothing = world.pending("ZZZYX QWERTY")
    listed = world.pending("SPOT BREAK", "Jingle")
    catalog_before = len(world.catalog.list_all())
    ticks = _Ticks()

    world.run(progress=ticks)

    for name_id in (linked, waiting, nothing, listed):
        assert world.state(name_id) == PENDING
        assert world.song_state(name_id) == PENDING_SONG
        assert world.links_of(name_id) == {}
    assert len(world.catalog.list_all()) == catalog_before
    assert world.aliases.rows == []
    assert world.decided(linked) == {(LinkKind.LINK, f"mbid:{CCR}")}
    assert world.decided(waiting) == {(LinkKind.WAIT, None)}
    assert world.decided(listed) == set()
    assert ticks.count == 4


@pytest.mark.parametrize("passed", [True, False], ids=["gate-holds", "gate-fails"])
def test_the_artist_stage_defers_no_name_and_no_song(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch, passed: bool
) -> None:
    """D8: DEFERRED_RETRY is no longer an artist reason. A name with nothing found waits for
    its search or has no candidate, and its song stays as it was."""
    pin_link_gate(monkeypatch, gate, T, passed=passed)
    names = [world.pending("BLUE OYSTER CULT", "Burnin' for You"), world.pending("ZZZYX QWERTY")]

    world.run()

    for name_id in names:
        assert world.state(name_id)[1] != ReasonCode.DEFERRED_RETRY
        assert world.song_state(name_id) == PENDING_SONG


# --- AUD-R018: the curator wins -------------------------------------------------------------------


def test_a_name_decided_mid_run_keeps_the_decision_and_gets_no_link_or_artist(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G2: the curator rejects CREEDENCE CLEARWATER just after the linker read it. Its guarded
    status write fails, so nothing that follows from its plan happens: no link, no artist made
    from the credit, no alias, and its song stays pending. PRINCE beside it is linked."""
    pin_link_gate(monkeypatch, gate, T)
    names = _racing(world)
    decided = _creedence(world)
    untouched = _prince(world)
    names.decide_after_read[decided] = MatchStatus.MANUAL_REJECTED

    world.run()

    assert world.state(decided) == (MatchStatus.MANUAL_REJECTED, None)
    assert world.links_of(decided) == {}
    assert world.catalog.get_by_mbid(CCR) is None
    assert world.aliases.rows == []
    assert world.song_state(decided) == PENDING_SONG
    assert world.state(untouched) == MATCHED


def test_a_decision_made_meanwhile_wins_over_a_rejected_pairs_hold_back(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hold-back's LINK_REJECTED write is guarded on the pending status the run read, like
    every write: the curator's decision made while the linker read the name stands, and the
    rejected pair stays as it was."""
    pin_link_gate(monkeypatch, gate, T)
    names = _racing(world)
    name_id = _prince(world)
    prince = world.catalog.get_by_mbid(PRINCE)
    assert prince is not None
    world.links.upsert_link(
        LogNameLink(
            broadcast_artist_id=name_id,
            artist_id=prince.id,
            mbid=PRINCE,
            state=LogNameLinkState.REJECTED,
            origin=LogNameLinkOrigin.MANUAL,
            strength=100,
            evidence={"version": 0},
        )
    )
    names.decide_after_read[name_id] = MatchStatus.MANUAL_REJECTED

    world.run()

    assert world.state(name_id) == (MatchStatus.MANUAL_REJECTED, None)
    assert world.states_of(name_id) == {prince.id: LogNameLinkState.REJECTED}
    assert world.song_state(name_id) == PENDING_SONG


# --- what the linker leaves -----------------------------------------------------------------------


def test_a_rewound_names_suggestion_stays_in_review(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The re-check rewound BLUE OYSTER CULT to pending with its suggestion, B.O.C. at 58,
    which the linker doesn't find (it waits for its search): the name is back in review on
    its suggestion, LINK_SUGGESTED, and its song stays pending."""
    pin_link_gate(monkeypatch, gate, T)
    gone, _ = world.act("B.O.C.")
    name_id = world.pending("BLUE OYSTER CULT", "Burnin' for You")
    world.links.upsert_link(
        LogNameLink(
            broadcast_artist_id=name_id,
            artist_id=gone.id,
            state=LogNameLinkState.SUGGESTED,
            origin=LogNameLinkOrigin.AUTOMATIC,
            strength=58,
            evidence={"version": 0},
        )
    )

    world.run()

    assert world.state(name_id) == SUGGESTED
    stored = world.names.get_by_id(name_id)
    assert stored is not None
    assert stored.reason_detail == "1 suggested artist, best 58%"
    assert world.states_of(name_id) == {gone.id: LogNameLinkState.SUGGESTED}
    assert world.song_state(name_id) == PENDING_SONG


def test_an_artist_is_made_before_its_link(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The catalog holds no artist of CCR's MBID; the linker makes it from the cached credit,
    then links it (the link store refuses a link to an artist it doesn't hold)."""
    pin_link_gate(monkeypatch, gate, T)
    name_id = _creedence(world)
    assert world.catalog.get_by_mbid(CCR) is None

    world.run()

    made = world.catalog.get_by_mbid(CCR)
    assert made is not None
    assert made.name == "Creedence Clearwater Revival"
    assert world.states_of(name_id) == {made.id: LogNameLinkState.ACTIVE}
    assert world.state(name_id) == MATCHED
