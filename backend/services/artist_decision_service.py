"""The shared artist names still to decide, and those kept separate (artist model phase 5 PR 4,
SPEC S10 to S12, E8, E9; AUD-R134, AUD-R135).

Nothing writes a row on Merge: a name is to decide while its artists are in two or more merge
groups, so a merge or an unmerge made anywhere counts. A kept name stays kept whoever joins it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from uuid import UUID

from backend.domain.artist_decisions import (
    DUPLICATE,
    DecisionArtist,
    DecisionCount,
    DecisionList,
    DecisionRow,
    LinkerDuplicate,
    SharedArtistName,
    UnknownDecisionError,
)
from backend.repositories.artist_decisions import ArtistDecisionRepository

PlaysByName = Mapping[str, Mapping[UUID, int]]


def list_decisions(repo: ArtistDecisionRepository) -> DecisionList:
    """Both lists, each name with its plays, the most played first."""
    names, duplicates = _listed(repo)
    held = [name.artists for name in names] + [(d.artist, *d.same_name) for d in duplicates]
    plays = repo.plays_by_name({artist.id for artists in held for artist in artists})
    return DecisionList(
        open=_most_played_first(
            [_name_row(name, plays) for name in names if not name.kept]
            + [_duplicate_row(duplicate, plays) for duplicate in duplicates]
        ),
        kept=_most_played_first(_name_row(name, plays) for name in names if name.kept),
    )


def count_decisions(repo: ArtistDecisionRepository) -> DecisionCount:
    """How many rows each list of :func:`list_decisions` has."""
    names, duplicates = _listed(repo)
    kept = sum(name.kept for name in names)
    return DecisionCount(total=len(names) - kept + len(duplicates), kept=kept)


def set_kept(repo: ArtistDecisionRepository, row_id: UUID, kept: bool) -> None:
    """Keep a name separate, or put it back. Raises ``UnknownDecisionError``."""
    if not repo.set_kept(row_id, kept):
        raise UnknownDecisionError(f"No shared name {row_id}")


def _listed(
    repo: ArtistDecisionRepository,
) -> tuple[list[SharedArtistName], list[LinkerDuplicate]]:
    """The names to show, and the duplicates on none of them."""
    names = [name for name in repo.names() if name.kept or _in_two_groups(name)]
    on_a_row = {artist.id for name in names for artist in name.artists}
    return names, [d for d in repo.duplicates() if d.artist.id not in on_a_row]


def _in_two_groups(name: SharedArtistName) -> bool:
    return len({artist.root_id for artist in name.artists}) > 1


def _name_row(name: SharedArtistName, plays: PlaysByName) -> DecisionRow:
    return DecisionRow(
        name.id, name.name, name.reason.value, _plays(name.artists, plays), name.artists
    )


def _duplicate_row(duplicate: LinkerDuplicate, plays: PlaysByName) -> DecisionRow:
    artists = (duplicate.artist, *duplicate.same_name)
    return DecisionRow(
        None, duplicate.artist.name or "", DUPLICATE, _plays(artists, plays), artists
    )


def _plays(artists: Iterable[DecisionArtist], plays: PlaysByName) -> int:
    """The plays of every log name linked to one of *artists*, each name once."""
    by_name: dict[UUID, int] = {}
    for artist in artists:
        by_name.update(plays.get(artist.id, {}))
    return sum(by_name.values())


def _most_played_first(rows: Iterable[DecisionRow]) -> tuple[DecisionRow, ...]:
    return tuple(sorted(rows, key=lambda row: (-row.plays, row.name, str(row.id))))
