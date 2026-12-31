"""FakeSongCandidateRepository answers like the Pg adapter (artist model phase 4.3 PR 2a, SPEC
S1, E2; AUD-R121): the cases in ``tests/song_candidate_cases.py``, run here on the fakes and in
``tests/integration/test_song_candidates_pg.py`` on PostgreSQL.

Guard: every run here passes on the stub base, because the fake predates the Pg adapter
(``tests/fakes/song_candidates.py`` is the spike's); only the Pg runs fail there."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest

from backend.domain.broadcast import BroadcastArtist
from backend.domain.catalog import Artist, ArtistMerge, MergeArtist
from backend.domain.enums import (
    EnrichmentStatus,
    LogNameLinkOrigin,
    LogNameLinkState,
)
from backend.domain.library import AudioMetadata, LibraryFile
from backend.domain.matching import LogNameLink
from tests.fakes.artist_merges import FakeArtistMergeRepository
from tests.fakes.artists import FakeArtistRepository
from tests.fakes.broadcast_artists import FakeBroadcastArtistRepository
from tests.fakes.library_files import FakeLibraryFileRepository
from tests.fakes.log_name_links import FakeLogNameLinkRepository
from tests.fakes.song_candidates import FakePerformanceCredits, FakeSongCandidateRepository
from tests.song_candidate_cases import (
    ANOTHER_NAMES_LINK,
    CANDIDATE_CASES,
    NAME,
    OTHER_NAME,
    OTHER_NAME_EXPECTED,
    T0,
    CandidateCase,
    GroupSpec,
    LinkSpec,
)


@dataclass(frozen=True)
class _World:
    repository: FakeSongCandidateRepository
    name_id: UUID
    other_name_id: UUID | None
    labels: dict[UUID, str]


def _link(name_id: UUID, n: int, link: LinkSpec, case: CandidateCase) -> LogNameLink:
    return LogNameLink(
        broadcast_artist_id=name_id,
        artist_id=link.artist,
        mbid=case.artists[link.artist].mbid,
        state=LogNameLinkState(link.state),
        origin=LogNameLinkOrigin(link.origin),
        strength=link.strength_at(n),
        evidence={"version": 0},
        created_at=T0 if link.created_at is None else link.created_at,
    )


def _repository(case: CandidateCase) -> _World:
    """The fakes holding *case*: the read, the names' ids and each file's label by id. The
    second name (OTHER_NAME) is registered only when the case has ``other_links``."""
    names = FakeBroadcastArtistRepository()
    catalog = FakeArtistRepository()
    links = FakeLogNameLinkRepository(artists=catalog, names=names)
    files = FakeLibraryFileRepository()
    merges = FakeArtistMergeRepository()
    credits = FakePerformanceCredits()
    name = names.upsert(BroadcastArtist(id=uuid4(), original_name=NAME, normalized_name=NAME))
    other_name_id: UUID | None = None
    if case.other_links:
        other_name_id = names.upsert(
            BroadcastArtist(id=uuid4(), original_name=OTHER_NAME, normalized_name=OTHER_NAME)
        ).id
    for label, spec in case.artists.items():
        catalog.upsert(Artist(id=label, name=label, sort_name=label, mbid=spec.mbid))
        merges.artists[label] = MergeArtist(id=label, name=label, mbid=spec.mbid)
    for n, link in enumerate(case.links):
        links.upsert_link(_link(name.id, n, link, case))
    if other_name_id is not None:
        for n, link in enumerate(case.other_links):
            links.upsert_link(_link(other_name_id, n, link, case))
    for merge in case.merges:
        merges.add_merge(ArtistMerge(artist_id=merge.artist, primary_id=merge.primary))
    for credit in case.credits:
        mbid = credit.mbid
        if mbid is None and credit.artist is not None:
            mbid = case.artists[credit.artist].mbid
        credits.credit(credit.work, artist_id=credit.artist, mbid=mbid)
    labels: dict[UUID, str] = {}
    for label, spec in case.files.items():
        path = f"/music/{label}.flac"
        file = files.upsert(
            LibraryFile(
                id=uuid4(),
                file_path=path,
                format="flac",
                enrichment_status=EnrichmentStatus.ENRICHED,
                work_id=spec.work,
                audio=AudioMetadata(
                    artist_name=spec.artist_name,
                    normalized_artist_name=spec.artist_name,
                    artist_mbid=spec.artist_mbid,
                    album_artist_mbid=spec.album_artist_mbid,
                    track_title="lovesong",
                    normalized_title="lovesong",
                ),
            )
        )
        if spec.missing:
            files.mark_missing(path)
        labels[file.id] = label
    repository = FakeSongCandidateRepository(names, links, catalog, files, merges, credits)
    return _World(repository, name.id, other_name_id, labels)


@pytest.mark.parametrize("case", list(CANDIDATE_CASES.values()), ids=list(CANDIDATE_CASES))
def test_candidates_for(case: CandidateCase) -> None:
    world = _repository(case)

    found = world.repository.candidates_for(world.name_id)

    assert {world.labels[c.file.id]: c.link_groups for c in found} == case.expected
    assert len(found) == len({c.file.id for c in found})


@pytest.mark.parametrize("case", list(CANDIDATE_CASES.values()), ids=list(CANDIDATE_CASES))
def test_linked_groups(case: CandidateCase) -> None:
    world = _repository(case)

    groups = world.repository.linked_groups(world.name_id)

    # The fake's artist ids are the labels.
    assert [GroupSpec(g.artist_id, g.root_id, g.mbids) for g in groups] == list(case.groups)


def test_the_second_name_reads_its_own_link() -> None:
    """The other side of ANOTHER_NAMES_LINK: OTHER_NAME's read reaches its link's files, so
    their absence from NAME's read is the name filter's doing, not a missing seed."""
    world = _repository(CANDIDATE_CASES[ANOTHER_NAMES_LINK])
    assert world.other_name_id is not None

    found = world.repository.candidates_for(world.other_name_id)

    assert {world.labels[c.file.id]: c.link_groups for c in found} == OTHER_NAME_EXPECTED
    assert [g.artist_id for g in world.repository.linked_groups(world.other_name_id)] == ["smiths"]


@pytest.mark.parametrize("case", list(CANDIDATE_CASES.values()), ids=list(CANDIDATE_CASES))
def test_an_unknown_name_has_no_candidates(case: CandidateCase) -> None:
    """A name that is not on record reads nothing, whatever links and files exist."""
    world = _repository(case)

    assert world.repository.candidates_for(uuid4()) == []
    assert world.repository.linked_groups(uuid4()) == []
