"""The artist stage is the linker, always (artist model phase 4.3 PR 1, SPEC D1, D8, S8;
AUD-R111, AUD-R117, AUD-R120).

Phase 4.3 retires the old artist stage, its engines and the setting that chose the linker.
``match_artists_for_playlist(playlist_id, repos, progress)`` always runs the linker, and the
linker writes only while the harness gate holds: ``link_gate.harness_passed`` at the run's own
thresholds (``repos.linker.thresholds``), asked once at every run.

- The stage's shape: ``ArtistMatchingRepos`` holds the log names, the catalog, the linker's
  ports (required: there is no other stage to fall back to), the link store, the
  not-an-artist list and, from phase 4.3 PR 2a (D13), the songs' link rewind
  (``song_rewind``, None by default), and nothing else: no mapping rules, no matches, no song
  store and no MusicBrainz client. ``LinkerInputs`` holds no settings.
- While the gate holds, the linker writes (what it writes is test_linker_writes_evidence.py's).
- While the gate fails, the linker decides every pending name it may read, records its
  decisions and writes nothing else: every name stays pending, a listed name too, and progress
  still ticks once per name. A report made at other thresholds is no pass.
- DEFERRED_RETRY is no longer an artist reason (D8): a name with nothing found waits for its
  search or has no candidate.
- The artist stage touches no song when the gate fails, and while it holds it touches songs
  only through ``song_rewind`` (D13: a link reopens the name's songs;
  test_link_reopens_songs.py's). The worlds here pass none. The lines themselves are read on
  PostgreSQL, through the
  real task, in test_linker_always_on_pg.py and test_deferred_retry_retired_pg.py.
- AUD-R018, re-seated from the retired stage's cases (test_guarded_worker_writes.py's G2 and
  test_rejected_links_stay_rejected.py's): a name the curator decides while the linker reads it
  keeps the decision, gets no link and makes no artist, while the name beside it is written as
  usual; a decision made meanwhile also wins over a rejected pair's hold-back.
- C7 then C19, what the linker holds back (re-seated from the retired stage's cases in
  test_interim_artist_rules.py, test_placeholder_links_refused.py and
  test_rejected_links_stay_rejected.py): only the refused target is held back. When it was the
  best target, the other suggestions are still written and the name waits with LINK_SUGGESTED;
  a rejected pair to another artist holds nothing back; the rejected pair stays as the curator
  left it. A name refused outright says why in its detail (the text Lance reads in review).
- A rewound name whose suggestion the linker no longer finds stays LINK_SUGGESTED
  (test_status_from_links.py's case, re-seated).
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

from backend.domain.catalog import Artist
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
from backend.services.matching_reasons import (
    format_link_rejected,
    format_listed_name,
    format_placeholder_refused,
)
from backend.services.normalization import normalize_artist
from tests.fakes.log_name_links import FakeLogNameLinkRepository
from tests.fakes.log_name_placeholders import FakeLogNamePlaceholderRepository
from tests.linker_rig import pin_link_gate
from tests.services.test_guarded_worker_writes import _ArtistsDecidedAfterRead
from tests.services.test_linker_writes_evidence import (
    CCR,
    MATCHED,
    PRINCE,
    SUGGESTED,
    T,
    _creedence,
    _Ticks,
    _World,
)

PENDING = (MatchStatus.PENDING, None)
WAITING = (MatchStatus.NEEDS_REVIEW, ReasonCode.WAITING_FOR_MUSICBRAINZ)
NOTHING = (MatchStatus.NEEDS_REVIEW, ReasonCode.NO_CANDIDATES)
REJECTED = (MatchStatus.NEEDS_REVIEW, ReasonCode.LINK_REJECTED)
VARIOUS_ARTISTS = "89ad4ac3-39f7-470e-963a-56509c546377"  # a special-purpose artist (C7)
OTHER_PRINCE = "0a000000-0000-4000-8000-0000000000b9"
OTHER_VARIOUS = "0a000000-0000-4000-8000-0000000000c9"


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
    """S8, AUD-R111, AUD-R117: the old stage's ports are gone, and the linker's are required.
    Phase 4.3 PR 2a (D13) adds the songs' link rewind, optional (None: nothing is rewound)."""
    fields = {f.name: f for f in dataclasses.fields(ArtistMatchingRepos)}

    assert set(fields) == {
        "broadcast_artist_repo",
        "artist_repo",
        "linker",
        "link_repo",
        "placeholders",
        "song_rewind",
    }
    assert fields["song_rewind"].default is None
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


def test_a_failing_gate_leaves_every_name_pending(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S8, D1: a name the linker would link, one waiting for its search, one with nothing at
    all and a listed one all stay pending; nothing is linked or made, and no alias is written
    though the linked name's credit has its aliases cached; the linker's decisions are recorded
    (a name with no candidate has none to record), the listed name is not read, and progress
    ticks once per name."""
    pin_link_gate(monkeypatch, gate, T, passed=False)
    world.placeholders = FakeLogNamePlaceholderRepository((normalize_artist("SPOT BREAK"),))
    linked = _creedence(world)
    world.aliases_cached(CCR, "CCR")
    waiting = world.pending("BLUE OYSTER CULT", "Burnin' for You")
    nothing = world.pending("ZZZYX QWERTY")
    listed = world.pending("SPOT BREAK", "Jingle")
    catalog_before = len(world.catalog.list_all())
    ticks = _Ticks()

    world.run(progress=ticks)

    for name_id in (linked, waiting, nothing, listed):
        assert world.state(name_id) == PENDING
        assert world.links_of(name_id) == {}
    assert len(world.catalog.list_all()) == catalog_before
    assert world.aliases.rows == []
    assert world.decided(linked) == {(LinkKind.LINK, f"mbid:{CCR}")}
    assert world.decided(waiting) == {(LinkKind.WAIT, None)}
    assert world.decided(listed) == set()
    assert ticks.count == 4


@pytest.mark.parametrize("passed", [True, False], ids=["gate-holds", "gate-fails"])
def test_the_artist_stage_defers_no_name(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch, passed: bool
) -> None:
    """D8: DEFERRED_RETRY is no longer an artist reason. While the gate holds, a name whose
    search isn't cached waits for it, and a name with no candidate at all says so; while it
    fails, both stay pending."""
    pin_link_gate(monkeypatch, gate, T, passed=passed)
    waiting = world.pending("BLUE OYSTER CULT", "Burnin' for You")
    nothing = world.pending("ZZZYX QWERTY")

    world.run()

    assert world.state(waiting) == (WAITING if passed else PENDING)
    assert world.state(nothing) == (NOTHING if passed else PENDING)


# --- AUD-R018: the curator wins -------------------------------------------------------------------


def test_a_name_decided_mid_run_keeps_the_decision_and_gets_no_link_or_artist(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G2: the curator rejects CREEDENCE CLEARWATER just after the linker read it. Its guarded
    status write fails, so nothing that follows from its plan happens: no link, no artist made
    from the credit, no alias though the credit's aliases are cached. PRINCE beside it is
    linked."""
    pin_link_gate(monkeypatch, gate, T)
    names = _racing(world)
    decided = _creedence(world)
    world.aliases_cached(CCR, "CCR")
    untouched = _prince(world)
    names.decide_after_read[decided] = MatchStatus.MANUAL_REJECTED

    world.run()

    assert world.state(decided) == (MatchStatus.MANUAL_REJECTED, None)
    assert world.links_of(decided) == {}
    assert world.catalog.get_by_mbid(CCR) is None
    assert world.aliases.rows == []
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


# --- C7, C19: what the linker holds back ----------------------------------------------------------


def _reject(world: _World, name_id: UUID, artist: Artist, strength: int) -> LogNameLink:
    """The curator's rejected pair of *name_id* and *artist*."""
    pair = LogNameLink(
        broadcast_artist_id=name_id,
        artist_id=artist.id,
        mbid=artist.mbid,
        state=LogNameLinkState.REJECTED,
        origin=LogNameLinkOrigin.MANUAL,
        strength=strength,
        evidence={"version": 0},
    )
    world.links.upsert_link(pair)
    return pair


def _kept(link: LogNameLink) -> tuple[LogNameLinkState, LogNameLinkOrigin, int]:
    return link.state, link.origin, link.strength


def _detail(world: _World, name_id: UUID) -> str | None:
    stored = world.names.get_by_id(name_id)
    assert stored is not None
    return stored.reason_detail


def test_a_rejected_best_target_leaves_the_other_suggestions(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C19 (test_interim_artist_rules.py's BLUE OYSTER CULT half, re-seated): the anchor links
    PRINCE to Prince, and the other Prince, an exact name with no title, is a suggestion. The
    curator rejected the pair to the first, so only it is held back: the other suggestion is
    still written, the name waits in review with LINK_SUGGESTED, and the rejected pair stays as
    the curator left it."""
    pin_link_gate(monkeypatch, gate, T)
    name_id = _prince(world)
    prince = world.catalog.get_by_mbid(PRINCE)
    assert prince is not None
    other, _ = world.act("Prince", OTHER_PRINCE)
    pair = _reject(world, name_id, prince, 100)

    world.run()

    links = world.links_of(name_id)
    assert world.state(name_id) == SUGGESTED
    assert _kept(links[prince.id]) == _kept(pair)
    assert links[other.id].state is LogNameLinkState.SUGGESTED
    assert links[other.id].origin is LogNameLinkOrigin.AUTOMATIC
    assert set(links) == {prince.id, other.id}
    # An exact name with no title is suggested at the presentation floor, 56 (SUGGESTION_SCORE).
    assert _detail(world, name_id) == "1 suggested artist, best 56%"


def test_a_placeholder_best_target_leaves_the_other_suggestions(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C7 (test_placeholder_links_refused.py's 'the others stay', re-seated): Various Artists
    holds the played title, so it is the best target, and another act of the name is a
    suggestion. No link of any state names the special-purpose artist; the other suggestion is
    still written, and the name waits with LINK_SUGGESTED."""
    pin_link_gate(monkeypatch, gate, T)
    various, key = world.act("Various Artists", VARIOUS_ARTISTS)
    world.evidence.add_file("greatest hits", key)
    other, _ = world.act("Various Artists", OTHER_VARIOUS)
    name_id = world.pending("VARIOUS ARTISTS", "Greatest Hits")

    world.run()

    assert world.state(name_id) == SUGGESTED
    assert world.states_of(name_id) == {other.id: LogNameLinkState.SUGGESTED}
    assert various.id not in world.links_of(name_id)


def test_a_rejected_pair_to_another_artist_holds_nothing_back(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AUD-R037, C19 (test_rejected_links_stay_rejected.py's test_another_artist_is_still_
    linked, re-seated): PRINCE holds a rejected pair to Megadeth, an artist of another name the
    linker doesn't find. Only a refused target is held back, so the link to Prince is written
    active and the name is matched; the rejected pair keeps its origin and strength."""
    pin_link_gate(monkeypatch, gate, T)
    name_id = _prince(world)
    prince = world.catalog.get_by_mbid(PRINCE)
    assert prince is not None
    megadeth, _ = world.act("Megadeth")
    pair = _reject(world, name_id, megadeth, 70)

    world.run()

    links = world.links_of(name_id)
    assert world.state(name_id) == MATCHED
    assert (links[prince.id].state, links[prince.id].origin) == (
        LogNameLinkState.ACTIVE,
        LogNameLinkOrigin.AUTOMATIC,
    )
    assert _kept(links[megadeth.id]) == _kept(pair)
    assert set(links) == {prince.id, megadeth.id}


def test_a_name_refused_outright_says_why(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C7, C19 (the retired stage's 'NO_CANDIDATES and a detail'): a name whose only target is
    a placeholder, a name whose only target is a rejected pair, and a listed name each wait in
    review with the detail that says why, the text the review queue shows."""
    pin_link_gate(monkeypatch, gate, T)
    _, key = world.act("Various Artists", VARIOUS_ARTISTS)
    world.evidence.add_file("greatest hits", key)
    placeholder = world.pending("VARIOUS ARTISTS", "Greatest Hits")
    rejected = _prince(world)
    prince = world.catalog.get_by_mbid(PRINCE)
    assert prince is not None
    _reject(world, rejected, prince, 100)
    world.placeholders = FakeLogNamePlaceholderRepository((normalize_artist("SPOT BREAK"),))
    listed = world.pending("SPOT BREAK", "Jingle")

    world.run()

    assert (world.state(placeholder), _detail(world, placeholder)) == (
        NOTHING,
        format_placeholder_refused("Various Artists"),
    )
    assert (world.state(rejected), _detail(world, rejected)) == (
        REJECTED,
        format_link_rejected("Prince"),
    )
    assert (world.state(listed), _detail(world, listed)) == (NOTHING, format_listed_name())


# --- what the linker leaves -----------------------------------------------------------------------


def test_a_rewound_names_suggestion_stays_in_review(
    world: _World, gate: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The re-check rewound BLUE OYSTER CULT to pending with its suggestion, B.O.C. at 58,
    which the linker doesn't find (it waits for its search): the name is back in review on
    its suggestion, LINK_SUGGESTED."""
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
