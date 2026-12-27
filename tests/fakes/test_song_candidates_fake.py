"""FakeSongCandidateRepository answers like the Pg adapter (artist model phase 4.3 PR 2a, SPEC
S1, E2; AUD-R121): the cases in ``tests/song_candidate_cases.py``, run here on the fakes and in
``tests/integration/test_song_candidates_pg.py`` on PostgreSQL."""

from __future__ import annotations

from datetime import UTC, datetime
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
from tests.song_candidate_cases import CANDIDATE_CASES, NAME, CandidateCase, GroupSpec

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def _repository(case: CandidateCase) -> tuple[FakeSongCandidateRepository, UUID, dict[UUID, str]]:
    """The fakes holding *case*, the name's id and each file's label by id."""
    names = FakeBroadcastArtistRepository()
    catalog = FakeArtistRepository()
    links = FakeLogNameLinkRepository(artists=catalog, names=names)
    files = FakeLibraryFileRepository()
    merges = FakeArtistMergeRepository()
    credits = FakePerformanceCredits()
    name = names.upsert(BroadcastArtist(id=uuid4(), original_name=NAME, normalized_name=NAME))
    for label, spec in case.artists.items():
        catalog.upsert(Artist(id=label, name=label, sort_name=label, mbid=spec.mbid))
        merges.artists[label] = MergeArtist(id=label, name=label, mbid=spec.mbid)
    for n, link in enumerate(case.links):
        links.upsert_link(
            LogNameLink(
                broadcast_artist_id=name.id,
                artist_id=link.artist,
                mbid=case.artists[link.artist].mbid,
                state=LogNameLinkState(link.state),
                origin=LogNameLinkOrigin.AUTOMATIC,
                strength=100 - n,
                evidence={"version": 0},
                created_at=T0,
            )
        )
    for merge in case.merges:
        merges.add_merge(ArtistMerge(artist_id=merge.artist, primary_id=merge.primary))
    for credit in case.credits:
        mbid = credit.mbid
        if credit.artist is not None:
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
    return repository, name.id, labels


@pytest.mark.parametrize("case", list(CANDIDATE_CASES.values()), ids=list(CANDIDATE_CASES))
def test_candidates_for(case: CandidateCase) -> None:
    repository, name_id, labels = _repository(case)

    found = repository.candidates_for(name_id)

    assert {labels[c.file.id]: c.link_groups for c in found} == case.expected
    assert len(found) == len({c.file.id for c in found})


@pytest.mark.parametrize("case", list(CANDIDATE_CASES.values()), ids=list(CANDIDATE_CASES))
def test_linked_groups(case: CandidateCase) -> None:
    repository, name_id, _ = _repository(case)

    groups = repository.linked_groups(name_id)

    # The fake's artist ids are the labels.
    assert [GroupSpec(g.artist_id, g.root_id, g.mbids) for g in groups] == list(case.groups)


def test_an_unknown_name_has_no_candidates() -> None:
    repository, _, _ = _repository(CANDIDATE_CASES["no_link_same_name_files_only"])

    assert repository.candidates_for(uuid4()) == []
