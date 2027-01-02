"""In-memory ``LinkChangeRepository`` (artist model phase 5 PR 2, SPEC S5; AUD-R128).

A line's status, plays and same-name flag are the whole-name cascade fake's, so both read the
match ``play_file_resolution`` plays. The files fake holds no performances, so ``FakeFileCredits``
(here) says who each file's performance credits. ``lock_name`` and ``lock`` take no lock: a fake
has no other transaction. ``tests/repositories/test_link_changes_contract.py`` runs the same cases
on this fake and on PostgreSQL.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from backend.domain.link_change import LinkChangeLine
from backend.repositories.artist_catalog import ArtistCatalogRepository
from backend.repositories.link_changes import LinkChangeRepository
from tests.fakes.artist_cascade import FakeArtistCascadeRepository
from tests.fakes.artist_merges import FakeArtistMergeRepository
from tests.fakes.broadcast_artists import FakeBroadcastArtistRepository


class FakeFileCredits:
    """The credits of each file's own performance: an artist id, or an MBID with no artist id."""

    def __init__(self) -> None:
        self.rows: dict[UUID, list[tuple[str | None, str | None]]] = {}

    def credit(
        self, file_id: UUID, *, artist_id: str | None = None, mbid: str | None = None
    ) -> None:
        if artist_id is None and mbid is None:
            raise ValueError("a credit names an artist id or an MBID")
        self.rows.setdefault(file_id, []).append((artist_id, mbid))


class FakeLinkChangeRepository(LinkChangeRepository):
    def __init__(
        self,
        *,
        names: FakeBroadcastArtistRepository,
        cascade: FakeArtistCascadeRepository,
        catalog: ArtistCatalogRepository,
        credits: FakeFileCredits | None = None,
        merges: FakeArtistMergeRepository | None = None,
    ) -> None:
        self._names = names
        self._cascade = cascade
        self._catalog = catalog
        self._credits = credits or FakeFileCredits()
        self._merges = merges or FakeArtistMergeRepository()

    def lock_name(self, broadcast_artist_id: UUID) -> bool:
        return self._names.get_by_id(broadcast_artist_id) is not None

    def lines_of(self, broadcast_artist_id: UUID, *, lock: bool = False) -> list[LinkChangeLine]:
        return [
            LinkChangeLine(
                identity_id=line.identity_id,
                status=line.status,
                same_name=line.same_name,
                plays=line.plays,
                credited=self._credited(line.identity_id),
            )
            for line in self._cascade.lines_of(broadcast_artist_id, lock=lock)
        ]

    def primaries(self, artists: Iterable[str]) -> dict[str, str]:
        roots = {artist: self._merges._root(artist) for artist in artists}
        return {artist: root for artist, root in roots.items() if root not in (None, artist)}

    def _credited(self, identity_id: UUID) -> frozenset[str]:
        match = self._cascade._playing_match(identity_id)
        if match is None or match.library_file_id is None:
            return frozenset()
        return frozenset(
            artist_id or self._held_by(mbid)
            for artist_id, mbid in self._credits.rows.get(match.library_file_id, [])
        )

    def _held_by(self, mbid: str | None) -> str:
        """The catalog artist holding the MBID, else the MBID itself."""
        artist = None if mbid is None else self._catalog.get_by_mbid(mbid)
        return f"mbid:{mbid}" if artist is None else artist.id
