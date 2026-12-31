"""Merge and Unmerge on the artist page (phase 2a S11, E4, E5; M33; AUD-R041).

Only the curator merges: a route calls these, in its request's transaction (C75), and nothing
else does (``tests/test_artist_merge_writers.py``). Each takes the merge lock first, so two
merges never pass their checks at once: two crossing merges can't make a cycle, and a second
merge of one artist sees the first's edge. A merge stores one direct edge, as made, and the
group's primary is the root its chain of edges ends at. Song matching reads a name's files
through these groups (AUD-R121), so each returns the artists whose groups it changed, and the
route queues the re-check of the songs they reach once it has committed (AUD-R123).
"""

from __future__ import annotations

from backend.domain.catalog import (
    SPECIAL_PURPOSE_MBIDS,
    ArtistMerge,
    MergeArtist,
    MergeArtistNotFoundError,
    MergeRefusedError,
)
from backend.repositories.artist_merges import ArtistMergeRepository


def _artist(artist_id: str, merges: ArtistMergeRepository) -> MergeArtist:
    found = merges.artist(artist_id)
    if found is None:
        raise MergeArtistNotFoundError(f"Artist {artist_id} not found")
    return found


def _refusal(
    artist: MergeArtist,
    primary: MergeArtist,
    current: str | None,
    merges: ArtistMergeRepository,
) -> str | None:
    """Why merging *artist* (merged into *current* now) into *primary* is refused (E5)."""
    if artist.id == primary.id:
        return "An artist can't be merged into itself"
    if {artist.mbid, primary.mbid} & SPECIAL_PURPOSE_MBIDS:
        return "A special-purpose artist, such as Various Artists, can't be merged"
    if current is not None:
        holder = merges.artist(current)
        into = holder.name if holder is not None else current
        return f"{artist.name} is already merged into {into}; unmerge it first"
    group = merges.artist_group(primary.id)
    if group is not None and group.primary_id == artist.id:
        return f"Merging these would make a cycle: {primary.name} is merged into {artist.name}"
    return None


def merge_artist(merge: ArtistMerge, merges: ArtistMergeRepository) -> frozenset[str]:
    """Merge ``merge.artist_id`` into ``merge.primary_id``. A repeat changes nothing, its first
    reason kept; a merge into an artist that is itself merged is kept as made.

    Returns the two artists whose groups it joined, by id; none for a repeat."""
    merges.lock_merges()
    artist = _artist(merge.artist_id, merges)
    primary = _artist(merge.primary_id, merges)
    current = merges.primary_of(artist.id)
    if current == primary.id:
        return frozenset()
    refusal = _refusal(artist, primary, current, merges)
    if refusal is not None:
        raise MergeRefusedError(refusal)
    merges.add_merge(merge)
    return frozenset({artist.id, primary.id})


def unmerge_artist(artist_id: str, merges: ArtistMergeRepository) -> frozenset[str]:
    """Delete the artist's own edge; an artist with none is left as it is (a repeat).

    Returns the artist and the primary it leaves, by id; none for a repeat. The primary is read
    under the merge lock, so it is the one of the edge deleted here."""
    merges.lock_merges()
    _artist(artist_id, merges)
    primary_id = merges.primary_of(artist_id)
    if primary_id is None:
        return frozenset()
    merges.remove_merge(artist_id)
    return frozenset({artist_id, primary_id})
