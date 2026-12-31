"""In-memory SongCandidateRepository (artist model phase 4.3 PR 2a, SPEC S1, E2; C16, C31, M33;
AUD-R121), over the fakes a test already builds: the log names, their links, the catalog, the
files, the merges and a small credit store (``FakePerformanceCredits``, here: the files fake
holds no performances).

It reads ``FakeLibraryFileRepository._data``: that fake has no public read of every file, and
the link part must see files under any artist name. It matches a file's album-artist MBID as
well as its artist MBID, as the Pg adapter does (the files fake's own ``get_by_artist_mbid``
reads only the artist MBID).
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from backend.domain.catalog import ArtistGroup
from backend.domain.enums import LogNameLinkOrigin, LogNameLinkState
from backend.domain.library import LibraryFile
from backend.domain.matching import LinkedGroup, LogNameLink, SongCandidate
from backend.repositories.artist_catalog import ArtistCatalogRepository
from backend.repositories.broadcast_artists import BroadcastArtistRepository
from backend.repositories.log_name_links import LogNameLinkRepository
from backend.repositories.song_candidates import SongCandidateRepository
from backend.services.matching_constants import SONG_NAME_LOOKUP_LIMIT
from tests.fakes.artist_merges import FakeArtistMergeRepository
from tests.fakes.library_files import FakeLibraryFileRepository


@dataclass(frozen=True)
class _Credit:
    work_id: str
    artist_id: str | None
    mbid: str | None


class FakePerformanceCredits:
    """The credits of each work's performances: what the link part's credit reach reads."""

    def __init__(self) -> None:
        self.rows: list[_Credit] = []

    def credit(
        self, work_id: str, *, artist_id: str | None = None, mbid: str | None = None
    ) -> None:
        if artist_id is None and mbid is None:
            raise ValueError("a credit names an artist id or an MBID")
        self.rows.append(_Credit(work_id=work_id, artist_id=artist_id, mbid=mbid))

    def credited(self, work_id: str, member_ids: frozenset[str], mbids: frozenset[str]) -> bool:
        return any(
            row.work_id == work_id
            and (
                row.artist_id in member_ids
                or (row.artist_id is None and row.mbid is not None and row.mbid in mbids)
            )
            for row in self.rows
        )


def _tier1_order(link: LogNameLink) -> tuple[bool, int, object]:
    """Tier 1's link order (SPEC 1a S7): manual first, then the strongest, then the oldest."""
    return (link.origin != LogNameLinkOrigin.MANUAL, -link.strength, link.created_at)


class FakeSongCandidateRepository(SongCandidateRepository):
    def __init__(
        self,
        names: BroadcastArtistRepository,
        links: LogNameLinkRepository,
        catalog: ArtistCatalogRepository,
        files: FakeLibraryFileRepository,
        merges: FakeArtistMergeRepository | None = None,
        credits: FakePerformanceCredits | None = None,
    ) -> None:
        self._names = names
        self._links = links
        self._catalog = catalog
        self._files = files
        self._merges = merges
        self._credits = credits or FakePerformanceCredits()
        self.reads: list[UUID] = []

    def candidates_for(self, broadcast_artist_id: UUID) -> list[SongCandidate]:
        self.reads.append(broadcast_artist_id)
        name = self._names.get_by_id(broadcast_artist_id)
        if name is None:
            return []
        same_name = self._files.get_by_normalized_artist_name(
            name.normalized_name, limit=SONG_NAME_LOOKUP_LIMIT
        )
        groups: dict[UUID, set[str]] = {f.id: set() for f in same_name}
        files: dict[UUID, LibraryFile] = {f.id: f for f in same_name}
        for link in self._links.list_by_name(broadcast_artist_id):
            if link.state != LogNameLinkState.ACTIVE:
                continue
            group = self._group(link.artist_id)
            for file in self._files._data.values():
                if self._reaches(group, file):
                    files.setdefault(file.id, file)
                    groups.setdefault(file.id, set()).add(group.primary_id)
        return [
            SongCandidate(file=files[file_id], link_groups=frozenset(groups[file_id]))
            for file_id in sorted(files, key=str)
        ]

    def linked_groups(self, broadcast_artist_id: UUID) -> list[LinkedGroup]:
        active = [
            link
            for link in self._links.list_by_name(broadcast_artist_id)
            if link.state == LogNameLinkState.ACTIVE
        ]
        return [self._linked_group(link) for link in sorted(active, key=_tier1_order)]

    def _linked_group(self, link: LogNameLink) -> LinkedGroup:
        group = self._group(link.artist_id)
        members = [group.primary_id] + sorted(group.member_ids - {group.primary_id})
        mbids: list[str] = []
        for member in members:
            mbid = self._mbid_of(member)
            if mbid and mbid.strip() and mbid not in mbids:
                mbids.append(mbid)
        return LinkedGroup(artist_id=link.artist_id, root_id=group.primary_id, mbids=tuple(mbids))

    def _mbid_of(self, artist_id: str) -> str | None:
        if self._merges is not None and artist_id in self._merges.artists:
            return self._merges.artists[artist_id].mbid
        artist = self._catalog.get_by_id(artist_id)
        return None if artist is None else artist.mbid

    def _group(self, artist_id: str) -> ArtistGroup:
        group = None if self._merges is None else self._merges.artist_group(artist_id)
        if group is not None:
            return group
        artist = self._catalog.get_by_id(artist_id)
        mbid = None if artist is None else artist.mbid
        return ArtistGroup(
            primary_id=artist_id,
            member_ids=frozenset({artist_id}),
            member_mbids=frozenset() if mbid is None else frozenset({mbid}),
        )

    def _reaches(self, group: ArtistGroup, file: LibraryFile) -> bool:
        tags = {file.audio.artist_mbid, file.audio.album_artist_mbid} - {None}
        if tags & group.member_mbids:
            return True
        return file.work_id is not None and self._credits.credited(
            file.work_id, group.member_ids, group.member_mbids
        )
