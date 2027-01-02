"""In-memory :class:`ArtistDecisionRepository` (artist model phase 5 PR 4).

The names, duplicates and plays it answers are given up front; only ``set_kept`` changes them.
Its contract test, in ``tests/repositories``, runs the same cases on PostgreSQL.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from uuid import UUID

from backend.domain.artist_decisions import LinkerDuplicate, SharedArtistName
from backend.repositories.artist_decisions import ArtistDecisionRepository


class FakeArtistDecisionRepository(ArtistDecisionRepository):
    def __init__(
        self,
        names: Iterable[SharedArtistName] = (),
        duplicates: Iterable[LinkerDuplicate] = (),
        plays: Mapping[str, Mapping[UUID, int]] | None = None,
    ) -> None:
        self._names = {name.id: name for name in names}
        self._duplicates = tuple(duplicates)
        self._plays = dict(plays or {})

    def names(self) -> Sequence[SharedArtistName]:
        return list(self._names.values())

    def duplicates(self) -> Sequence[LinkerDuplicate]:
        return self._duplicates

    def plays_by_name(self, artist_ids: Collection[str]) -> Mapping[str, Mapping[UUID, int]]:
        return {a: self._plays[a] for a in artist_ids if a in self._plays}

    def set_kept(self, row_id: UUID, kept: bool) -> bool:
        if row_id not in self._names:
            return False
        self._names[row_id] = replace(self._names[row_id], kept=kept)
        return True
