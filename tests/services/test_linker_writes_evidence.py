"""The linker in the artist stage (artist model phase 4.2 PR 2, SPEC S4, S5, E1; D2, D5, D12,
D14, D15, D16; design C1, C7, C16, C18, C19, C24, C30, C36, M6, M9, M14; 4.1's R10; readings
R-a, R-b, R-d, R-g, R-i).

``match_artists_for_playlist`` keeps its shape. Its ``ArtistMatchingRepos`` gains one optional
field, ``linker`` (``LinkerInputs``: the evidence port, the MusicBrainz cache, the decisions
store, the settings, the artist names, the thresholds and the run). None is today's stage alone;
the task always passes it. ``linker_mode`` then picks, from the ``artist_linker`` setting and
the gate checked at every run (D16: the newest harness report passes at these thresholds, with
no named case failing):

- **dry_run** (the default, D5, and a stored ``linker`` while the gate fails): the linker
  decides every pending name first, reading only, and records its decisions in
  ``linker_decisions`` (S5, R-b); then today's stage runs exactly as before and does all the
  writing (C16). The linker links nothing. An error in it fails the stage (D15), before today's
  stage has written anything.
- **linker**: the linker runs instead of today's stage. For each pending name, except a listed
  one (C7), it gathers the evidence (PR 1's ``gather_evidence``, from the cache only: no
  MusicBrainz call), decides (``decide``), records the decisions, and writes them through
  ``LogNameLinkService`` with evidence v1 (C30, R-d): a link is an active link, a suggestion or
  a review a suggested one (M14, D12: the conflict is in the evidence), each
  ``MatchTier.EVIDENCE``, and the name's status comes from its links (C36). Every pending name
  is considered, cut off or not (M6). A name whose needed search isn't cached gets
  ``WAITING_FOR_MUSICBRAINZ``, with no detail (D14's words show), and nothing else: no link, no
  suggestion, no cascade (E1). A name with no candidate at all gets ``NO_CANDIDATES``, with no
  cascade either: ``DEFERRED_RETRY`` is the old stage's. Today's hold-backs hold: a rejected
  pair (C19), a placeholder (C7), a name listed mid-run, 2a's D7 and a manual link (C18) are
  never overwritten.

Evidence v1 holds the inputs ``decide()`` used (C30): the thresholds, the target, the name's
coverage and leftovers, each title with where it was found, its count of acts and whether it
counted (and, for a cached search, the target's covering hits, the runner-up credit and the
lead), the credit, and the name's other decisions. ``tier`` and ``score`` stay at its top
level, where the queue reads them (R-d). An artist the linker makes from a MusicBrainz credit
takes the credit's name and its cached ``artist-aliases:`` names (R-i), in linker mode only.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Iterator
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from backend.domain.broadcast import BroadcastArtist, BroadcastTrackIdentity
from backend.domain.cache_fill import NamePair
from backend.domain.catalog import Artist
from backend.domain.enums import (
    ArtistNameSource,
    CatalogSource,
    FillTier,
    LinkerMode,
    LinkKind,
    LogNameLinkOrigin,
    LogNameLinkState,
    MatchStatus,
    MatchTier,
    PlaceholderSource,
    ReasonCode,
)
from backend.domain.linking import ARTIST_LINKER_SETTING, LinkingThresholds, Performer
from backend.domain.matching import LogNameLink
from backend.domain.system import MusicBrainzCache, StorageUnavailableError, UserSetting
from backend.services import link_gate
from backend.services.artist_matching_service import (
    ArtistMatchingRepos,
    match_artists_for_playlist,
)
from backend.services.cache_fill_service import _pair_calls
from backend.services.linker_service import LinkerInputs
from backend.services.matching_constants import MIN_PRESENTATION_SCORE
from backend.services.mb_client import aliases_key
from backend.services.normalization import compute_normalized_signature, normalize_artist
from tests.fakes.artist_names import FakeArtistNameRepository
from tests.fakes.artists import FakeArtistRepository
from tests.fakes.broadcast_artists import FakeBroadcastArtistRepository
from tests.fakes.broadcast_track_identities import FakeBroadcastTrackIdentityRepository
from tests.fakes.link_evidence import FakeLinkEvidenceRepository
from tests.fakes.linker_decisions import FakeLinkerDecisionRepository
from tests.fakes.log_name_links import FakeLogNameLinkRepository
from tests.fakes.log_name_placeholders import FakeLogNamePlaceholderRepository
from tests.fakes.mapping_rules import FakeMappingRuleRepository
from tests.fakes.matches import FakeMatchRepository
from tests.fakes.mb_client import FakeMbClient
from tests.fakes.musicbrainz_cache import FakeMusicBrainzCacheRepository
from tests.fakes.user_settings import FakeUserSettingRepository

ROOT = Path(__file__).resolve().parents[2]
T = LinkingThresholds(title_lead=1, common_acts=3, shortlist=10, near_miss=0.85, name_max_len=30)

JT, ONJ = "0a000000-0000-4000-8000-0000000000a1", "0a000000-0000-4000-8000-0000000000a2"
CCR, REVIVED = "0a000000-0000-4000-8000-0000000000c1", "0a000000-0000-4000-8000-0000000000c2"
PRINCE = "0a000000-0000-4000-8000-0000000000b1"
VARIOUS_ARTISTS = "89ad4ac3-39f7-470e-963a-56509c546377"

MATCHED = (MatchStatus.AUTO_MATCHED, None)
SUGGESTED = (MatchStatus.NEEDS_REVIEW, ReasonCode.LINK_SUGGESTED)
WAITING = (MatchStatus.NEEDS_REVIEW, ReasonCode.WAITING_FOR_MUSICBRAINZ)
NOTHING = (MatchStatus.NEEDS_REVIEW, ReasonCode.NO_CANDIDATES)
PENDING_SONG = (MatchStatus.PENDING, None)


class _Ticks:
    def __init__(self) -> None:
        self.count = 0

    def tick(self) -> None:
        self.count += 1


class _World:
    """One playlist: pending log names, each with one pending song, and the linker's ports."""

    def __init__(self) -> None:
        self.names = FakeBroadcastArtistRepository()
        self.songs = FakeBroadcastTrackIdentityRepository()
        self.catalog = FakeArtistRepository()
        self.links = FakeLogNameLinkRepository(artists=self.catalog, names=self.names)
        self.placeholders = FakeLogNamePlaceholderRepository(())
        self.evidence = FakeLinkEvidenceRepository()
        self.cache = FakeMusicBrainzCacheRepository()
        self.decisions = FakeLinkerDecisionRepository()
        self.settings = FakeUserSettingRepository()
        self.aliases = FakeArtistNameRepository()
        self.playlist_id = uuid4()
        self.song_of: dict[UUID, UUID] = {}

    # --- building ---------------------------------------------------------------------------------

    def act(self, name: str, mbid: str | None = None) -> tuple[Artist, Performer]:
        """An artist in the catalog, and the same act as the evidence port knows it: ``mbid:``
        when it holds an MBID, else ``artist:`` and its id (C8's keys)."""
        artist = self.catalog.upsert(
            Artist(
                id=str(uuid4()),
                name=name,
                sort_name=name,
                normalized_name=normalize_artist(name),
                mbid=mbid,
                origin=CatalogSource.MUSICBRAINZ if mbid else CatalogSource.LOCAL,
                needs_enhancement=False,
            )
        )
        key = f"mbid:{mbid}" if mbid else f"artist:{artist.id}"
        return artist, self.evidence.add_artist(key, name)

    def pending(self, spelling: str, *played: str) -> UUID:
        """A pending log name with one pending song, which played *played* (most first)."""
        name = self.names.upsert(
            BroadcastArtist(
                id=uuid4(), original_name=spelling, normalized_name=normalize_artist(spelling)
            )
        )
        self.names.register_playlist_artist(self.playlist_id, name.id)
        song = self.songs.upsert(
            BroadcastTrackIdentity(
                id=uuid4(),
                broadcast_artist_id=name.id,
                original_title="Song",
                normalized_title="song",
                normalized_signature=compute_normalized_signature(name.normalized_name, "song"),
            )
        )
        self.songs.register_playlist_identity(self.playlist_id, song.id)
        self.song_of[name.id] = song.id
        for n, title in enumerate(played):
            self.evidence.play(name.id, title.lower(), 100 - n, original=title)
        return name.id

    def searched(self, spelling: str, title: str, *hits: tuple[str, str]) -> None:
        """A cached name + title search under the key the 4.1 fill writes, one covering hit
        per (mbid, credited name) given."""
        pair = NamePair(
            normalized_name=spelling.lower(),
            original_name=spelling,
            normalized_title=title.lower(),
            title=title,
            plays=1,
            in_library=False,
            common=False,
        )
        [call] = _pair_calls(FillTier.PAYOFF, [pair], T.name_max_len)
        recordings = [
            {
                "id": str(uuid4()),
                "score": 100,
                "title": title,
                "artist-credit": [
                    {"name": credited, "joinphrase": "", "artist": {"id": mbid, "name": credited}}
                ],
            }
            for mbid, credited in hits
        ]
        self._cache(
            call.key, "recording-name-title", {"count": len(hits), "recordings": recordings}
        )

    def aliases_cached(self, mbid: str, *names: str) -> None:
        aliases = [{"name": n, "sort-name": n, "type": None, "locale": None} for n in names]
        self._cache(aliases_key(mbid), "artist-aliases", {"id": mbid, "aliases": aliases})

    def _cache(self, key: str, entity: str, data: dict[str, Any]) -> None:
        now = datetime.now(tz=UTC)
        self.cache.set(
            MusicBrainzCache(
                id=uuid4(),
                cache_key=key,
                entity_type=entity,
                entity_mbid="",
                response_data=data,
                cached_at=now,
                expires_at=now + timedelta(days=30),
            )
        )

    # --- running ----------------------------------------------------------------------------------

    def run(
        self,
        mode: str | None,
        mb_client: FakeMbClient | None = None,
        progress: _Ticks | None = None,
        run_id: str | None = None,
        with_linker: bool = True,
    ) -> None:
        """One artist stage; ``with_linker=False`` is today's stage alone (no ``linker``)."""
        if mode is not None:
            self.settings.upsert(UserSetting(key=ARTIST_LINKER_SETTING, value=mode))
        kwargs: dict[str, Any] = {} if progress is None else {"progress": progress}
        linker = LinkerInputs(
            evidence=self.evidence,
            cache=self.cache,
            decisions=self.decisions,
            settings=self.settings,
            aliases=self.aliases,
            thresholds=T,
            run_id=run_id,
        )
        match_artists_for_playlist(
            playlist_id=self.playlist_id,
            repos=ArtistMatchingRepos(
                broadcast_artist_repo=self.names,
                track_identity_repo=self.songs,
                artist_repo=self.catalog,
                match_repo=FakeMatchRepository(),
                rules_repo=FakeMappingRuleRepository(),
                link_repo=self.links,
                placeholders=self.placeholders,
                linker=linker if with_linker else None,
            ),
            mb_client=mb_client or FakeMbClient(),
            **kwargs,
        )

    # --- reading ----------------------------------------------------------------------------------

    def state(self, name_id: UUID) -> tuple[MatchStatus, ReasonCode | None]:
        name = self.names.get_by_id(name_id)
        assert name is not None
        return name.match_status, name.reason_code

    def song_state(self, name_id: UUID) -> tuple[MatchStatus, ReasonCode | None]:
        song = self.songs.get_by_id(self.song_of[name_id])
        assert song is not None
        return song.match_status, song.reason_code

    def links_of(self, name_id: UUID) -> dict[str, LogNameLink]:
        return {link.artist_id: link for link in self.links.list_by_name(name_id)}

    def states_of(self, name_id: UUID) -> dict[str, LogNameLinkState]:
        return {artist_id: link.state for artist_id, link in self.links_of(name_id).items()}

    def decided(self, name_id: UUID) -> set[tuple[LinkKind, str | None]]:
        return {(row.kind, row.target_key) for row in self.decisions.for_name(name_id)}


def _harness_report(folder: Path, *, passed: bool) -> None:
    """The newest harness report, made at T with no named case failing (D16)."""
    doc = {
        "date": "2026-12-01",
        "thresholds": asdict(T),
        "named": {"passed": 11, "failed": []},
        "gate": {"passed": passed},
    }
    (folder / "2026-12-01.json").write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture(autouse=True)
def passing_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """D16: a stored ``linker`` runs the linker only while the newest report passes at the
    run's thresholds; here it does, unless a case writes a failing one."""
    folder = tmp_path / "link-harness"
    folder.mkdir()
    _harness_report(folder, passed=True)
    monkeypatch.setattr(link_gate, "REPORTS", folder)
    return folder


@pytest.fixture
def world() -> Iterator[_World]:
    yield _World()


def _duet(world: _World) -> tuple[UUID, Artist, Artist]:
    """O. NEWTON-JOHN/J. TRAVOLTA, which the owned-song anchor links to both (C67)."""
    jt, jt_key = world.act("John Travolta", JT)
    onj, onj_key = world.act("Olivia Newton-John", ONJ)
    world.evidence.add_file("you're the one that i want", jt_key, onj_key)
    name_id = world.pending("O. NEWTON-JOHN/J. TRAVOLTA", "You're the One That I Want")
    return name_id, jt, onj


def _creedence(world: _World) -> UUID:
    """CREEDENCE CLEARWATER, not cut off, with nothing local: two cached titles each give
    Creedence Clearwater Revival two covering hits and the tribute act one (D1)."""
    name_id = world.pending("CREEDENCE CLEARWATER", "Proud Mary", "Fortunate Son")
    for title in ("Proud Mary", "Fortunate Son"):
        world.searched(
            "CREEDENCE CLEARWATER",
            title,
            (CCR, "Creedence Clearwater Revival"),
            (CCR, "Creedence Clearwater Revival"),
            (REVIVED, "Creedence Clearwater Revived"),
        )
    return name_id


# --- S4: what a link writes -----------------------------------------------------------------------


def test_a_link_writes_active_links_with_evidence_v1(world: _World) -> None:
    """S4, C30, M9, R-d: both performers link, each an automatic active link of tier evidence
    with the inputs decide() used; the name is auto_matched by its links (C36)."""
    name_id, jt, onj = _duet(world)

    world.run("linker")

    links = world.links_of(name_id)
    assert set(links) == {jt.id, onj.id}
    link = links[jt.id]
    assert (link.state, link.origin, link.strength) == (
        LogNameLinkState.ACTIVE,
        LogNameLinkOrigin.AUTOMATIC,
        100,
    )
    evidence = dict(link.evidence)
    assert (evidence["version"], evidence["tier"], evidence["score"]) == (1, "evidence", 100)
    assert MatchTier.EVIDENCE.value == "evidence"
    assert evidence["decision"] == "link"
    assert evidence["signals"] == ["anchor"]
    assert evidence["thresholds"] == asdict(T)
    assert evidence["target"] == {
        "key": f"mbid:{JT}",
        "artist_id": jt.id,
        "mbid": JT,
        "name": "John Travolta",
        "disambiguation": None,
    }
    assert evidence["coverage"] == {
        "words": ["o", "newton-john", "j", "travolta"],
        "explained": [0, 1, 2, 3],
        "leftovers": [],
        "exact": False,
        "fuzzy": False,
    }
    assert evidence["titles"] == [
        {
            "title": "you're the one that i want",
            "found": "library",
            "acts": 2,
            "counted": True,
            "rare": False,
        }
    ]
    assert evidence["credit"] == [
        {"key": f"mbid:{JT}", "name": "John Travolta"},
        {"key": f"mbid:{ONJ}", "name": "Olivia Newton-John"},
    ]
    assert evidence["others"] == [{"key": f"mbid:{ONJ}", "decision": "link"}]
    assert world.state(name_id) == MATCHED


def test_a_musicbrainz_link_records_its_votes(world: _World) -> None:
    """D1, C30: each cached title is in the evidence with the target's covering hits, the
    runner-up credit (its key and name, or null when no other credit covers) and the lead over
    it, so Link check can show a tribute act that came second; no score is read."""
    name_id = _creedence(world)

    world.run("linker")

    [link] = world.links_of(name_id).values()
    evidence = dict(link.evidence)
    assert (link.state, evidence["decision"]) == (LogNameLinkState.ACTIVE, "link")
    assert set(evidence["signals"]) == {"name", "musicbrainz_title"}
    assert evidence["titles"] == [
        {
            "title": title,
            "found": "musicbrainz",
            "acts": 0,
            "counted": True,
            "rare": False,
            "hits": 2,
            "runner_up": {"key": f"mbid:{REVIVED}", "name": "Creedence Clearwater Revived"},
            "lead": 1,
        }
        for title in ("proud mary", "fortunate son")
    ]
    assert evidence["coverage"]["leftovers"] == ["revival"]
    assert world.state(name_id) == MATCHED


def test_an_artist_made_from_a_credit_gets_its_name_and_cached_aliases(world: _World) -> None:
    """R-i: the credit carries an id and a name; the artist is made with that name (no stub
    named by its MBID), and the cached ``artist-aliases:`` names become its aliases (C43)."""
    name_id = _creedence(world)
    world.aliases_cached(CCR, "CCR", "Creedence")

    world.run("linker")

    made = world.catalog.get_by_mbid(CCR)
    assert made is not None and made.name == "Creedence Clearwater Revival"
    assert set(world.links_of(name_id)) == {made.id}
    assert {(a.name, a.source) for a in world.aliases.list_for_artist(made.id)} >= {
        ("CCR", ArtistNameSource.MUSICBRAINZ_ALIAS),
        ("Creedence", ArtistNameSource.MUSICBRAINZ_ALIAS),
    }


def test_the_dry_run_makes_no_artist_and_no_alias(world: _World) -> None:
    """R-i, S5: in dry-run mode the same name links nothing, so nothing is made."""
    name_id = _creedence(world)
    world.aliases_cached(CCR, "CCR")

    world.run(None)

    assert world.catalog.get_by_mbid(CCR) is None
    assert world.aliases.rows == []
    assert (LinkKind.LINK, f"mbid:{CCR}") in world.decided(name_id)


def test_a_suggestion_writes_a_suggested_link(world: _World) -> None:
    """C1: an exact name with no title is one signal, so a suggestion: a suggested link of tier
    evidence, at the queue's floor or over, and the name in review with LINK_SUGGESTED (C36)."""
    prince, _ = world.act("Prince", PRINCE)
    name_id = world.pending("PRINCE")

    world.run("linker")

    [link] = world.links_of(name_id).values()
    assert (link.artist_id, link.state) == (prince.id, LogNameLinkState.SUGGESTED)
    assert (link.evidence["tier"], link.evidence["decision"]) == ("evidence", "suggest")
    assert link.strength >= MIN_PRESENTATION_SCORE
    assert world.state(name_id) == SUGGESTED


def test_conflicting_candidates_go_to_review_as_suggestions(world: _World) -> None:
    """M14, D1: two Alice Coopers each holding a counting title are both suggested, each
    naming the other; the conflict is in the evidence, and C36 gives LINK_SUGGESTED. The cached
    searches of both titles hold no covering hit, so MusicBrainz decides nothing and nothing
    waits."""
    band, band_key = world.act("Alice Cooper", "0a000000-0000-4000-8000-0000000000d1")
    solo, solo_key = world.act("Alice Cooper", "0a000000-0000-4000-8000-0000000000d2")
    world.evidence.add_file("school's out", band_key)
    world.evidence.add_file("poison", solo_key)
    name_id = world.pending("ALICE COOPER", "School's Out", "Poison")
    for title in ("School's Out", "Poison"):
        world.searched("ALICE COOPER", title)

    world.run("linker")

    links = world.links_of(name_id)
    assert {a: link.state for a, link in links.items()} == {
        band.id: LogNameLinkState.SUGGESTED,
        solo.id: LogNameLinkState.SUGGESTED,
    }
    assert links[band.id].evidence["decision"] == "review"
    assert links[band.id].evidence["others"] == [{"key": solo_key.key, "decision": "review"}]
    assert world.state(name_id) == SUGGESTED


# --- E1: waiting for the cache --------------------------------------------------------------------


def test_waits_for_cache(world: _World) -> None:
    """E1: nothing local links, and the title the decision needs isn't cached: the name waits
    with WAITING_FOR_MUSICBRAINZ, and no cascade touches its song. 4.1's next tier fills the
    search, and its names re-check runs the name again (the next case). It's written with no
    detail, so the Resolution Center says D14's words ("Waiting for MusicBrainz")."""
    name_id = world.pending("BLUE OYSTER CULT", "Burnin' for You")

    world.run("linker")

    assert world.state(name_id) == WAITING
    name = world.names.get_by_id(name_id)
    assert name is not None and name.reason_detail is None
    assert world.links_of(name_id) == {}
    assert world.song_state(name_id) == PENDING_SONG
    assert world.decided(name_id) == {(LinkKind.WAIT, None)}


def test_a_waiting_name_is_decided_once_its_search_is_filled_and_it_is_rewound(
    world: _World,
) -> None:
    """E1's re-check. The task's start-of-run reset revives only DEFERRED_RETRY names, so
    nothing brings a waiting name back by itself. A re-check's rewind does: 4.1's names re-check
    (``rematch_names_task``) after the fill tier that cached its searches, or Re-run Matching.
    Each rewinds every undecided name in scope to pending, and the next run decides it."""
    boc = "0a000000-0000-4000-8000-0000000000f1"
    name_id = world.pending("BLUE OYSTER CULT", "Burnin' for You", "Godzilla")
    world.run("linker")
    assert world.state(name_id) == WAITING

    for title in ("Burnin' for You", "Godzilla"):
        world.searched("BLUE OYSTER CULT", title, (boc, "Blue Öyster Cult"))
    world.names.rewind_undecided([normalize_artist("BLUE OYSTER CULT")])
    world.run("linker")

    made = world.catalog.get_by_mbid(boc)
    assert made is not None
    assert world.states_of(name_id) == {made.id: LogNameLinkState.ACTIVE}
    assert world.state(name_id) == MATCHED
    titles: Any = world.links_of(name_id)[made.id].evidence["titles"]  # no other credit covers
    assert [(t["runner_up"], t["lead"]) for t in titles] == [(None, 1), (None, 1)]


def test_a_waiting_name_writes_none_of_its_suggestions(world: _World) -> None:
    """E1: an exact name is a suggestion, but its title's search isn't cached: the name waits
    and its suggestion waits with it, so the search can still decide it."""
    world.act("Kai", "0a000000-0000-4000-8000-0000000000e1")
    name_id = world.pending("KAI", "Hello")

    world.run("linker")

    assert world.state(name_id) == WAITING
    assert world.links_of(name_id) == {}


def test_a_name_with_no_candidate_starts_no_cascade(world: _World) -> None:
    """Nothing to decide: NO_CANDIDATES, and its songs stay as they were (DEFERRED_RETRY and
    its cascade are the old stage's)."""
    name_id = world.pending("ZQXV")

    world.run("linker")

    assert world.state(name_id) == NOTHING
    assert world.song_state(name_id) == PENDING_SONG
    assert world.decided(name_id) == set()


# --- M6, C24: every name, from the cache only ----------------------------------------------------


def test_every_pending_name_reads_the_cache_not_only_cut_off_ones(world: _World) -> None:
    """M6: a name that isn't cut off is decided from its cached searches; today's stage would
    ask MusicBrainz only for a cut-off name and defer this one."""
    name_id = _creedence(world)

    world.run("linker")

    assert world.state(name_id) == MATCHED


def test_the_linker_never_calls_musicbrainz(world: _World) -> None:
    """C24, S4: the linker reads the cache only and writes none of it; the MusicBrainz client
    the stage holds is never asked, not even for a name that fills the log's 30-character field,
    the one kind today's stage searches live."""
    _creedence(world)
    name_id = world.pending("BLUE OYSTER CULT", "Burnin' for You")
    cut_off = world.pending("WANDERING PRAIRIE SKYLINE WAND", "Prairie Song")
    client = FakeMbClient()
    held = dict(world.cache._data)

    world.run("linker", mb_client=client)

    assert len("WANDERING PRAIRIE SKYLINE WAND") == T.name_max_len
    assert client.calls == []
    assert (world.cache.writes, world.cache._data) == (0, held)
    assert world.state(name_id) == WAITING
    assert world.state(cut_off) == WAITING


# --- today's hold-backs ---------------------------------------------------------------------------


def _prince_anchored(world: _World) -> tuple[UUID, Artist]:
    """PRINCE, which the anchor links to Prince: a rare played title his file holds."""
    prince, key = world.act("Prince", PRINCE)
    world.evidence.add_file("purple rain", key)
    return world.pending("PRINCE", "Purple Rain"), prince


def test_a_rejected_pair_is_held_back(world: _World) -> None:
    """C19, 1b S4: the curator rejected the pair, so the link isn't written: the name waits in
    review with LINK_REJECTED and the pair stays rejected."""
    name_id, prince = _prince_anchored(world)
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

    world.run("linker")

    assert world.decided(name_id) == {(LinkKind.LINK, f"mbid:{PRINCE}")}
    assert world.states_of(name_id) == {prince.id: LogNameLinkState.REJECTED}
    assert world.state(name_id) == (MatchStatus.NEEDS_REVIEW, ReasonCode.LINK_REJECTED)


def test_a_placeholder_artist_is_never_linked(world: _World) -> None:
    """C7, 1c S5: Various Artists holds the played title, but no link of any state names a
    special-purpose artist; with nothing left the name waits with NO_CANDIDATES."""
    _, various = world.act("Various Artists", VARIOUS_ARTISTS)
    world.evidence.add_file("greatest hits", various)
    name_id = world.pending("VARIOUS ARTISTS", "Greatest Hits")

    world.run("linker")

    assert (LinkKind.LINK, f"mbid:{VARIOUS_ARTISTS}") in world.decided(name_id)
    assert world.links_of(name_id) == {}
    assert world.state(name_id) == NOTHING


class _ListedWhileRead(FakeLinkEvidenceRepository):
    """The curator lists a name while the linker reads its evidence."""

    def __init__(self, placeholders: FakeLogNamePlaceholderRepository, normalized: str) -> None:
        super().__init__()
        self._placeholders = placeholders
        self._normalized = normalized

    def played_titles(self, broadcast_artist_id: UUID) -> Any:
        self._placeholders.add(self._normalized, PlaceholderSource.CURATOR)
        return super().played_titles(broadcast_artist_id)


def test_a_name_listed_while_it_is_decided_gets_the_lists_answer(world: _World) -> None:
    """1c S6: the list is read again before anything is written, so the name gets the list's
    answer (NO_CANDIDATES) and no link."""
    world.evidence = _ListedWhileRead(world.placeholders, normalize_artist("PRINCE"))
    name_id, _ = _prince_anchored(world)

    world.run("linker")

    assert world.links_of(name_id) == {}
    assert world.state(name_id) == NOTHING


def test_an_automatic_link_on_a_rejected_name_is_a_suggestion(world: _World) -> None:
    """2a D7: the log name rejected a name-only Prince, so a link to another artist named
    Prince is planned as a suggestion, and the name stays in review."""
    name_id, prince = _prince_anchored(world)
    local = world.catalog.upsert(
        Artist(id=str(uuid4()), name="Prince", sort_name="Prince", normalized_name="prince")
    )
    world.links.upsert_link(
        LogNameLink(
            broadcast_artist_id=name_id,
            artist_id=local.id,
            state=LogNameLinkState.REJECTED,
            origin=LogNameLinkOrigin.MANUAL,
            strength=100,
            evidence={"version": 0},
        )
    )

    world.run("linker")

    assert world.states_of(name_id) == {
        local.id: LogNameLinkState.REJECTED,
        prince.id: LogNameLinkState.SUGGESTED,
    }
    assert world.links_of(name_id)[prince.id].evidence["tier"] == "evidence"
    assert world.state(name_id) == SUGGESTED


def test_a_manual_name_is_left_alone(world: _World) -> None:
    """C18, E3: a name holding a manual link gets no decision; its link stays, and its status
    is the links' (manual_matched). Today's stage would suggest the second Prince (C35)."""
    name_id, prince = _prince_anchored(world)
    world.act("Prince", "0a000000-0000-4000-8000-0000000000b9")
    world.evidence.link_manual(name_id)
    manual = LogNameLink(
        broadcast_artist_id=name_id,
        artist_id=prince.id,
        mbid=PRINCE,
        state=LogNameLinkState.ACTIVE,
        origin=LogNameLinkOrigin.MANUAL,
        strength=100,
        evidence={"version": 0, "tier": "manual", "score": 1.0},
    )
    world.links.upsert_link(manual)

    world.run("linker")

    [held] = world.links_of(name_id).values()
    assert (held.origin, held.state, held.evidence) == (
        LogNameLinkOrigin.MANUAL,
        LogNameLinkState.ACTIVE,
        manual.evidence,
    )
    assert world.state(name_id) == (MatchStatus.MANUAL_MATCHED, None)
    assert world.decided(name_id) == set()


def test_a_listed_name_is_not_read(world: _World) -> None:
    """C7, 1c S6: a name on the not-an-artist list gets today's answer (NO_CANDIDATES), and
    the linker records no decision for it; it decides the run's other name as ever."""
    name_id, _ = _prince_anchored(world)
    other = world.pending("BLUE OYSTER CULT", "Burnin' for You")
    world.placeholders.add("prince", PlaceholderSource.CURATOR)

    world.run("linker")

    assert world.links_of(name_id) == {}
    assert world.state(name_id) == NOTHING
    assert world.decided(name_id) == set()
    assert world.decided(other) == {(LinkKind.WAIT, None)}


# --- S5: the dry run ------------------------------------------------------------------------------


def test_dry_run_links_nothing_and_records_its_decisions(world: _World) -> None:
    """S5, C16, R-b: with no setting row, today's stage writes as before (PRINCE linked by its
    exact name, CREEDENCE CLEARWATER deferred), and the linker only records: a suggestion for
    PRINCE and a link for CREEDENCE CLEARWATER, each with its evidence v1."""
    prince, _ = world.act("Prince", PRINCE)
    prince_id = world.pending("PRINCE")
    creedence_id = _creedence(world)

    world.run(None)

    [link] = world.links_of(prince_id).values()
    assert (link.artist_id, link.state, link.evidence["tier"]) == (
        prince.id,
        LogNameLinkState.ACTIVE,
        MatchTier.NORMALIZATION.value,
    )
    assert world.state(prince_id) == MATCHED
    assert world.links_of(creedence_id) == {}
    assert world.state(creedence_id) == (MatchStatus.NEEDS_REVIEW, ReasonCode.DEFERRED_RETRY)
    assert world.decided(prince_id) == {(LinkKind.SUGGEST, f"mbid:{PRINCE}")}
    assert world.decided(creedence_id) == {(LinkKind.LINK, f"mbid:{CCR}")}
    for row in world.decisions.rows:
        assert row.evidence["version"] == 1


@pytest.mark.parametrize(
    ("mode", "expected", "tier"),
    [
        pytest.param(None, MATCHED, MatchTier.NORMALIZATION, id="no-row-is-dry-run"),
        pytest.param("dry_run", MATCHED, MatchTier.NORMALIZATION, id="dry-run"),
        pytest.param("linker", SUGGESTED, MatchTier.EVIDENCE, id="linker"),
    ],
)
def test_the_old_stage_writes_only_in_dry_run(
    world: _World,
    mode: str | None,
    expected: tuple[MatchStatus, ReasonCode | None],
    tier: MatchTier,
) -> None:
    """S4, D5: an exact name of one artist; today's stage links it, the linker suggests it.
    The linker decides it in every mode."""
    world.act("Prince", PRINCE)
    name_id = world.pending("PRINCE")

    world.run(mode)

    [link] = world.links_of(name_id).values()
    assert link.evidence["tier"] == tier.value
    assert world.state(name_id) == expected
    assert world.decided(name_id) == {(LinkKind.SUGGEST, f"mbid:{PRINCE}")}


def test_a_stored_linker_dry_runs_while_the_gate_fails(world: _World, passing_gate: Path) -> None:
    """D16: the gate is checked at every run. With the newest report failing, a stored
    ``linker`` reads dry_run: today's stage links PRINCE by its exact name, and the linker only
    records its suggestion."""
    _harness_report(passing_gate, passed=False)
    prince, _ = world.act("Prince", PRINCE)
    name_id = world.pending("PRINCE")

    world.run("linker")

    [link] = world.links_of(name_id).values()
    assert (link.artist_id, link.evidence["tier"]) == (prince.id, MatchTier.NORMALIZATION.value)
    assert world.state(name_id) == MATCHED
    assert world.decided(name_id) == {(LinkKind.SUGGEST, f"mbid:{PRINCE}")}


class _Broken(FakeLinkEvidenceRepository):
    """An evidence port that loses its connection on its first read."""

    def holds_manual_link(self, broadcast_artist_id: UUID) -> bool:
        raise StorageUnavailableError("the connection went away")


def test_a_failure_in_the_dry_run_fails_the_stage(world: _World) -> None:
    """D15 (Lance, 2026-12-01: "As recommended"): the dry run's error fails the stage, as any
    stage error does, with no catch-all. It comes first (R-b), so today's stage has written
    nothing: the name stays pending with no link and no decision, for the next run."""
    world.evidence = _Broken()
    world.act("Prince", PRINCE)
    name_id = world.pending("PRINCE")

    with pytest.raises(StorageUnavailableError):
        world.run(None)

    assert world.state(name_id) == (MatchStatus.PENDING, None)
    assert world.links_of(name_id) == {}
    assert world.decisions.rows == []


_SPELLINGS = ("PRINCE", "ZQXV", "BLUE OYSTER CULT")


def _three_names(world: _World) -> list[UUID]:
    """PRINCE (an exact name of one artist), ZQXV and BLUE OYSTER CULT (nothing to go on)."""
    world.act("Prince", PRINCE)
    return [world.pending(spelling) for spelling in _SPELLINGS]


def _artist_name(world: _World, artist_id: str) -> str:
    artist = world.catalog.get_by_id(artist_id)
    assert artist is not None
    return artist.name


def _outcome(world: _World, names: list[UUID]) -> list[Any]:
    """Each name's status, links (artist name, state, tier) and song status."""
    found = []
    for name_id in names:
        links = sorted(
            (_artist_name(world, a), link.state, link.evidence.get("tier"))
            for a, link in world.links_of(name_id).items()
        )
        found.append((world.state(name_id), links, world.song_state(name_id)))
    return found


@pytest.mark.parametrize("mode", [None, "linker"])
def test_progress_ticks_once_per_pending_name(world: _World, mode: str | None) -> None:
    """The matching run's progress (spec 2026-10-17): one tick per pending name, in either
    mode; the dry run adds none of its own. In dry-run mode every name ends exactly as today's
    stage alone leaves it (S5, C16): PRINCE linked by its exact name, ZQXV and BLUE OYSTER
    CULT deferred with their songs; in linker mode those two get NO_CANDIDATES and keep their
    songs as they were."""
    names = _three_names(world)
    ticks = _Ticks()

    world.run(mode, progress=ticks)

    assert ticks.count == 3
    assert world.decided(names[0]) == {(LinkKind.SUGGEST, f"mbid:{PRINCE}")}
    if mode is None:
        today = _World()
        today_names = _three_names(today)
        today.run(None, with_linker=False)
        assert _outcome(world, names) == _outcome(today, today_names)
        assert world.state(names[1]) == (MatchStatus.NEEDS_REVIEW, ReasonCode.DEFERRED_RETRY)
    else:
        assert [world.state(n) for n in names[1:]] == [NOTHING, NOTHING]
        assert [world.song_state(n) for n in names[1:]] == [PENDING_SONG, PENDING_SONG]


def test_the_decisions_carry_the_run(world: _World) -> None:
    """S5: each decision names the matching run it was made in (an upload's has none)."""
    name_id = _creedence(world)

    world.run("linker", run_id="run-7")

    assert {row.run_id for row in world.decisions.for_name(name_id)} == {"run-7"}


def test_waiting_for_musicbrainz_is_a_reason_code() -> None:
    """R-g: its value is its name, as every reason's is (test_matching_reasons.py)."""
    assert ReasonCode.WAITING_FOR_MUSICBRAINZ.value == "WAITING_FOR_MUSICBRAINZ"
    assert LinkerMode.DRY_RUN.value == "dry_run"


# --- the task's wiring ----------------------------------------------------------------------------


def _repos_builds(path: Path) -> list[ast.Call]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (getattr(node.func, "id", None) or getattr(node.func, "attr", None))
        == "ArtistMatchingRepos"
    ]


def test_the_task_always_passes_the_linker() -> None:
    """R-a: ``linker`` is an optional field defaulting to None (today's stage alone), so
    locked tests that build the repos without it keep working; the task passes it, never None,
    and reads nothing new on its own connection (the field's ports read inside the stage)."""
    [build] = _repos_builds(ROOT / "backend" / "tasks" / "artist_matching_tasks.py")
    linker = next((k.value for k in build.keywords if k.arg == "linker"), None)

    assert linker is not None
    assert not (isinstance(linker, ast.Constant) and linker.value is None)
