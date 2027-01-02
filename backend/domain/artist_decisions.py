"""Shared artist names, and what is decided about each (artist model phase 5 PR 4, SPEC S10 to
S12; AUD-R134, AUD-R135)."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from backend.domain.enums import SuggestionReason

DUPLICATE = "duplicate"  # the reason of a linker duplicate's row, which no suggestion holds


@dataclass(frozen=True)
class DecisionArtist:
    """An artist on a row. ``name`` is None while it has only its MBID for one. ``root_id`` is the
    main artist of its merge group, itself when it is in none. ``root_name`` is that artist's name
    when it is another one, by the same rule as ``name``; it may not be on the row."""

    id: str
    name: str | None
    disambiguation: str | None
    mbid: str | None
    files: int
    root_id: str
    root_name: str | None = None


@dataclass(frozen=True)
class SharedArtistName:
    """A library name two or more artists were found under, with the artists it has today."""

    id: UUID
    name: str
    reason: SuggestionReason
    kept: bool
    artists: tuple[DecisionArtist, ...]


@dataclass(frozen=True)
class LinkerDuplicate:
    """An artist the linker found to be another one's duplicate. It doesn't say whose, so the
    other artists of its name come with it."""

    artist: DecisionArtist
    same_name: tuple[DecisionArtist, ...]


@dataclass(frozen=True)
class DecisionRow:
    """``id`` is None for a linker duplicate, which can't be kept separate."""

    id: UUID | None
    name: str
    reason: str
    plays: int
    artists: tuple[DecisionArtist, ...]


@dataclass(frozen=True)
class DecisionList:
    open: tuple[DecisionRow, ...]
    kept: tuple[DecisionRow, ...]


@dataclass(frozen=True)
class DecisionCount:
    """How many rows each list of a :class:`DecisionList` has."""

    total: int  # to decide
    kept: int


class UnknownDecisionError(LookupError):
    """No shared name has this id."""
