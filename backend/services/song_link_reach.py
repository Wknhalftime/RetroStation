"""What a matched log name's active links reach, for song matching's Tier 1 (artist model phase
4.3 PR 2a, SPEC S1, S7, E2; C16, C31, M33; AUD-R121).

``LinkReach`` is the one shape both ways of reading the rule give Tier 1:

- through the candidate port (``SongCandidateRepository``, which the identity task and both dry
  runs pass): its ``linked_groups`` and its ``candidates_for``, merges and credits included;
- composed from the other ports when there is no candidate port (the locked rigs' path): each
  active link is its own group (root = the link's artist, MBIDs = its current MBID), and the
  files tagged with that MBID as artist (``get_by_artist_mbid``) are the link part. No credit
  reach and no merges without the port.

A file is same-name when its normalized artist name is the log name's; otherwise it is
link-only. The same-name part is read by name only when Step C needs it (composed path), or
comes with the port's one read.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from uuid import UUID

from backend.domain.broadcast import BroadcastArtist
from backend.domain.enums import MatchTier
from backend.domain.library import LibraryFile
from backend.domain.matching import LinkedGroup, LogNameLink, SongCandidate
from backend.repositories.song_candidates import SongCandidateRepository

_NO_GROUPS: frozenset[str] = frozenset()


@dataclass(frozen=True)
class LinkReach:
    """A matched name's active links as groups (Tier 1's link order), and the files they reach.

    ``reached`` holds every link-reached file by id, with the root ids of the links that reach
    it. ``same_name`` is the port's same-name part; None: read it by name (composed path).
    """

    groups: tuple[LinkedGroup, ...]
    reached: Mapping[UUID, SongCandidate]
    same_name: tuple[LibraryFile, ...] | None = None

    def mbids(self) -> list[str]:
        """Every linked MBID, in link order and within a group root first, each once."""
        ordered: list[str] = []
        for group in self.groups:
            ordered.extend(mbid for mbid in group.mbids if mbid not in ordered)
        return ordered

    def groups_of(self, file_id: UUID) -> frozenset[str]:
        candidate = self.reached.get(file_id)
        return _NO_GROUPS if candidate is None else candidate.link_groups

    def via_an_mbid(self, file_id: UUID) -> bool:
        """Whether a link whose group has an MBID reaches the file (a Step A file)."""
        with_mbids = {group.root_id for group in self.groups if group.mbids}
        return not self.groups_of(file_id).isdisjoint(with_mbids)

    def link_tier(self, file_id: UUID) -> MatchTier:
        """The step that scores a link-only file: Step A through an MBID group, else Step C."""
        return (
            MatchTier.MUSICBRAINZ_ID_EXACT
            if self.via_an_mbid(file_id)
            else MatchTier.LOCAL_FILE_FUZZY
        )


def reach_from_port(port: SongCandidateRepository, artist: BroadcastArtist) -> LinkReach:
    """The name's groups and candidates, read once each through the candidate port."""
    groups = tuple(port.linked_groups(artist.id))
    candidates = port.candidates_for(artist.id)
    return LinkReach(
        groups=groups,
        reached={c.file.id: c for c in candidates if c.link_groups},
        same_name=tuple(
            c.file
            for c in candidates
            if c.file.audio.normalized_artist_name == artist.normalized_name
        ),
    )


def composed_reach(
    links: Iterable[LogNameLink],
    mbid_of: Callable[[str], str | None],
    files_by_mbid: Callable[[str], list[LibraryFile]],
) -> LinkReach:
    """The rule composed from the other ports: each active link its own group, its link part
    the files tagged with its artist's current MBID (``mbid_of``; None for a local-only one)."""
    groups: list[LinkedGroup] = []
    roots: dict[UUID, set[str]] = {}
    files: dict[UUID, LibraryFile] = {}
    for link in links:
        mbid = mbid_of(link.artist_id)
        groups.append(
            LinkedGroup(
                artist_id=link.artist_id,
                root_id=link.artist_id,
                mbids=() if mbid is None else (mbid,),
            )
        )
        for file in [] if mbid is None else files_by_mbid(mbid):
            files.setdefault(file.id, file)
            roots.setdefault(file.id, set()).add(link.artist_id)
    return LinkReach(
        groups=tuple(groups),
        reached={
            file_id: SongCandidate(file=files[file_id], link_groups=frozenset(root_ids))
            for file_id, root_ids in roots.items()
        },
    )
