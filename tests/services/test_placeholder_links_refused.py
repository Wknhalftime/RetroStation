"""Placeholders are never linked (artist model phase 1c, SPEC S5, S6, E3; C7, AUD-R037).

S5: the link writer (``LogNameLinkService``) refuses every link to one of MusicBrainz's
special-purpose artists (``SPECIAL_PURPOSE_MBIDS``: Various Artists, [unknown] and the rest),
whether the target names the MBID or the catalog artist holding it. A refused automatic link
writes nothing, not even the stub an unknown MBID would get or the catalog upsert of a
MusicBrainz hit; the plan of a matcher answer (``plan_answer``) leaves a placeholder out, and a
link by hand is refused with ``PlaceholderArtistError`` (the Resolve route answers 422).
Migration 0045 deleted the links that existed
(``test_link_demotion_pg.py::test_placeholder_links_removed``).

E3's two halves, a placeholder artist proposed for a name and a name on the not-an-artist list
(``log_name_placeholders``, S6), were the old matcher's cases until phase 4.3 retired it (SPEC
S8). The linker holds both: test_linker_writes_evidence.py proves a placeholder artist is never
linked, a listed name is not read, and a name listed while it is decided gets the list's answer;
test_linker_always_on.py proves the others stay when a placeholder was the best target, and
that a refused or listed name ends NO_CANDIDATES with the detail that says why.
What stays here of E3 is the list itself: it holds exact cleaned names only ("38 Special" is a
real act).
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest

from backend.domain.broadcast import BroadcastArtist
from backend.domain.catalog import Artist
from backend.domain.enums import (
    CatalogSource,
    LogNameLinkState,
    MatchStatus,
    MatchTier,
    ReasonCode,
)
from backend.domain.log_name_status import NameState
from backend.domain.matching import PlaceholderArtistError
from backend.services.artist_linking_service import SPECIAL_PURPOSE_MBIDS
from backend.services.artist_matching_service import listed_names
from backend.services.log_name_link_service import LinkTarget, LogNameLinkService, MatcherAnswer
from backend.services.mb_types import MbArtistResult
from backend.services.normalization import normalize_artist
from tests.fakes.artists import FakeArtistRepository
from tests.fakes.broadcast_artists import FakeBroadcastArtistRepository
from tests.fakes.log_name_links import FakeLogNameLinkRepository
from tests.fakes.log_name_placeholders import FakeLogNamePlaceholderRepository

VARIOUS_ARTISTS = "89ad4ac3-39f7-470e-963a-56509c546377"
UNKNOWN = "125ec42a-7229-4250-afc5-e057484327fe"
REFUSED = (MatchStatus.NEEDS_REVIEW, ReasonCode.NO_CANDIDATES)


def _artist(name: str, mbid: str | None) -> Artist:
    return Artist(
        id=str(uuid4()),
        name=name,
        sort_name=name,
        normalized_name=normalize_artist(name),
        mbid=mbid,
        origin=CatalogSource.MUSICBRAINZ if mbid else CatalogSource.LOCAL,
        needs_enhancement=False,
    )


def _log_name(name: str) -> BroadcastArtist:
    return BroadcastArtist(id=uuid4(), original_name=name, normalized_name=normalize_artist(name))


# --- S5: the writer ------------------------------------------------------------------------------


@dataclass
class _Writer:
    names: FakeBroadcastArtistRepository
    catalog: FakeArtistRepository
    links: FakeLogNameLinkRepository
    service: LogNameLinkService

    def name(self, spelling: str = "VARIOUS ARTISTS") -> UUID:
        return self.names.upsert(_log_name(spelling)).id


def _writer() -> _Writer:
    names = FakeBroadcastArtistRepository()
    catalog = FakeArtistRepository()
    links = FakeLogNameLinkRepository(artists=catalog, names=names)
    return _Writer(names, catalog, links, LogNameLinkService(links, catalog, names))


@pytest.mark.parametrize("mbid", sorted(SPECIAL_PURPOSE_MBIDS))
def test_no_automatic_link_to_a_placeholder_mbid(mbid: str) -> None:
    """Every special-purpose MBID is refused, and no stub is made for it."""
    writer = _writer()
    name_id = writer.name()

    writer.service.link_automatically(name_id, mbid, MatchTier.NORMALIZATION, 100.0)

    assert writer.links.list_by_name(name_id) == []
    assert writer.catalog.get_by_mbid(mbid) is None


def test_no_automatic_link_to_the_catalog_artist_holding_one() -> None:
    writer = _writer()
    various = writer.catalog.upsert(_artist("Various Artists", VARIOUS_ARTISTS))
    name_id = writer.name()

    writer.service.link_automatically(name_id, various.id, MatchTier.NORMALIZATION, 100.0)
    writer.service.link_automatically(name_id, VARIOUS_ARTISTS, MatchTier.MUSICBRAINZ_API, 97.0)

    assert writer.links.list_by_name(name_id) == []


@pytest.mark.parametrize("by_id", [False, True], ids=["by MBID", "by artist id"])
def test_a_placeholder_is_never_linked_by_hand(by_id: bool) -> None:
    """The curator's link is refused before anything is written: the name keeps its status and
    gains no link."""
    writer = _writer()
    unknown = writer.catalog.upsert(_artist("[unknown]", UNKNOWN))
    name_id = writer.name("UNKNOWN")
    writer.names.update_match_status(name_id, MatchStatus.NEEDS_REVIEW, ReasonCode.LOW_CONFIDENCE)

    with pytest.raises(PlaceholderArtistError):
        writer.service.link_by_hand(name_id, unknown.id if by_id else UNKNOWN)

    stored = writer.names.get_by_id(name_id)
    assert stored is not None
    assert (stored.match_status, stored.reason_code) == (
        MatchStatus.NEEDS_REVIEW,
        ReasonCode.LOW_CONFIDENCE,
    )
    assert writer.links.list_by_name(name_id) == []


def test_a_placeholder_mbid_no_artist_holds_is_refused_by_hand_without_a_stub() -> None:
    writer = _writer()
    name_id = writer.name()

    with pytest.raises(PlaceholderArtistError):
        writer.service.link_by_hand(name_id, VARIOUS_ARTISTS)

    assert writer.catalog.get_by_mbid(VARIOUS_ARTISTS) is None
    assert writer.links.list_by_name(name_id) == []


def test_the_writer_plans_no_placeholder_suggestion() -> None:
    """A matcher answer's plan (``plan_answer``, then ``write_plan``) leaves out a placeholder
    suggestion, local or MusicBrainz, and writes the others; the placeholder's hit is not
    upserted."""
    writer = _writer()
    various = writer.catalog.upsert(_artist("Various Artists", VARIOUS_ARTISTS))
    band = writer.catalog.upsert(_artist("Various Artistry Band", str(uuid4())))
    name_id = writer.name("VARIOUS ARTISTRY")
    unknown_hit: MbArtistResult = {"id": UNKNOWN, "name": "[unknown]", "score": 85}
    answer = MatcherAnswer(
        NameState(MatchStatus.NEEDS_REVIEW, ReasonCode.LINK_SUGGESTED, "3 suggested artists"),
        suggestions=(
            LinkTarget(various.id, MatchTier.NORMALIZATION, 90.32),
            LinkTarget(UNKNOWN, MatchTier.MUSICBRAINZ_API, 85.0, unknown_hit),
            LinkTarget(band.id, MatchTier.NORMALIZATION, 86.49),
        ),
    )

    plan = writer.service.plan_answer(name_id, answer)
    assert writer.service.write_plan(name_id, plan)

    assert [target.target for target, _ in plan.writes] == [band.id]
    assert {link.artist_id: link.state for link in writer.links.list_by_name(name_id)} == {
        band.id: LogNameLinkState.SUGGESTED
    }
    assert writer.catalog.get_by_mbid(UNKNOWN) is None
    assert writer.catalog.musicbrainz_upserts == []


@pytest.mark.parametrize(
    "link",
    [
        LinkTarget(VARIOUS_ARTISTS, MatchTier.NORMALIZATION, 100.0),
        LinkTarget(
            UNKNOWN,
            MatchTier.MUSICBRAINZ_API,
            100.0,
            {"id": UNKNOWN, "name": "[unknown]", "score": 100},
        ),
    ],
    ids=["local", "MusicBrainz"],
)
def test_the_writer_plans_no_placeholder_link(link: LinkTarget) -> None:
    """An automatic link to a placeholder is not planned, and the status the plan writes is the
    run's refusal, never a match with no link (S3's rule would not give it)."""
    writer = _writer()
    name_id = writer.name()
    answer = MatcherAnswer(NameState(MatchStatus.AUTO_MATCHED), link=link)

    plan = writer.service.plan_answer(name_id, answer)
    assert writer.service.write_plan(name_id, plan)

    assert plan.writes == ()
    assert (plan.state.status, plan.state.reason_code) == REFUSED
    assert writer.links.list_by_name(name_id) == []
    assert writer.catalog.get_by_mbid(link.target) is None
    assert writer.catalog.musicbrainz_upserts == []


# --- E3: the list ------------------------------------------------------------------------------


def test_the_list_holds_exact_names_only() -> None:
    """With the five station names listed, 38 SPECIAL and SPOT BREAKS are not on the list; SPOT
    BREAK is."""
    placeholders = FakeLogNamePlaceholderRepository(
        ("spot break", "special programming", "syndicated program", "various", "various artists")
    )
    names = [_log_name(spelling) for spelling in ("38 SPECIAL", "SPOT BREAKS", "SPOT BREAK")]

    assert listed_names(names, placeholders) == {"spot break"}
