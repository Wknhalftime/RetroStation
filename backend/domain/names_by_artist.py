"""The station's log names under the artists they are linked to (artist model phase 5 PR 1,
SPEC S1 to S4; AUD-R127). An artist's ``name`` is None while it has none of its own: a stub's own
name is its MBID, which is never shown as a name."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class NamedArtist:
    """A library artist as a log name's rows refer to it."""

    artist_id: str
    name: str | None
    mbid: str | None


@dataclass(frozen=True)
class GroupedName:
    """A log name under one of its artists, with the other artists it is linked to."""

    id: UUID
    original_name: str
    match_status: str
    plays: int
    other_artists: list[NamedArtist]


@dataclass(frozen=True)
class ArtistGroup:
    """An artist, after merges, and the log names linked to it. ``plays`` counts those names'."""

    artist_id: str
    name: str | None
    mbid: str | None
    disambiguation: str | None
    plays: int
    names: list[GroupedName]


@dataclass(frozen=True)
class ArtistGroupPage:
    """A page of groups. ``total`` counts each log name once, however many groups it is in."""

    groups: list[ArtistGroup]
    group_total: int
    total: int


@dataclass(frozen=True)
class UnlinkedName:
    """A log name with no active link."""

    id: UUID
    original_name: str
    match_status: str
    plays: int


@dataclass(frozen=True)
class UnlinkedNamePage:
    names: list[UnlinkedName]
    total: int


@dataclass(frozen=True)
class Performer:
    """An active link of a log name: the library artist it names, and the main artist that one is
    merged into, if any."""

    artist_id: str
    name: str | None
    disambiguation: str | None
    mbid: str | None
    origin: str
    merged_into: NamedArtist | None
