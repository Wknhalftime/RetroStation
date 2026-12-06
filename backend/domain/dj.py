"""DJ personalities (EXPERIMENTAL, branch ``experiment/dj``): who is on the air, and what to show.

A personality is a file pair in ``experiments/dj/personas``: ``<slug>.json`` (how he sounds and
what he holds to) and an optional ``<slug>_life.md`` (his life by date). The fields are the ones
``personas/README.md`` documents; a test keeps the two together.
"""

from __future__ import annotations

from dataclasses import dataclass

TEXT_FIELDS = ("name", "worldview", "cannot_stand", "own_life")
LIST_FIELDS = (
    "values",
    "being_himself",
    "reading",
    "communicating",
    "words",
    "never_says",
    "loves",
    "never",
    "details",
    "tics",
)
PERSONALITY_FIELDS = (*TEXT_FIELDS, *LIST_FIELDS)

MAX_NAME = 60
MAX_TEXT = 2000
MAX_ITEM = 300
MAX_ITEMS = 60
MAX_LIFE = 200_000


class DjError(Exception):
    """Base of what the DJ desk can refuse."""


class PersonalityNotFoundError(DjError):
    """No such personality (or no DJ set up for the station)."""


class PersonalityExistsError(DjError):
    """A personality with that name is already there."""


class PersonalityOnAirError(DjError):
    """The personality is on the air at a station, so it cannot go."""


class InvalidPersonalityError(DjError):
    """A value the desk will not store; ``field`` names it when one field is at fault."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


class DjStorageError(DjError):
    """The files could not be read or written."""


@dataclass(frozen=True)
class Personality:
    """How a DJ sounds and what he holds to; every field is optional but the name."""

    slug: str
    name: str
    worldview: str = ""
    values: tuple[str, ...] = ()
    being_himself: tuple[str, ...] = ()
    reading: tuple[str, ...] = ()
    communicating: tuple[str, ...] = ()
    words: tuple[str, ...] = ()
    never_says: tuple[str, ...] = ()
    loves: tuple[str, ...] = ()
    cannot_stand: str = ""
    own_life: str = ""
    never: tuple[str, ...] = ()
    details: tuple[str, ...] = ()
    tics: tuple[str, ...] = ()


@dataclass(frozen=True)
class PersonalitySummary:
    """One line of the list on a station's DJ tab."""

    slug: str
    name: str
    worldview: str
    loves: tuple[str, ...]
    cannot_stand: str
    has_life: bool
    life_entries: int
    on_air: bool


@dataclass(frozen=True)
class PersonalityDetail:
    """A personality and its life file's text (empty when it has none)."""

    personality: Personality
    life: str
    on_air: bool


@dataclass(frozen=True)
class StationDj:
    """The DJ as a station's tab shows it."""

    enabled: bool
    """Whether this server prepares and plays breaks (``DJ_VOICE_TRACKS`` and ``DJ_PREP``)."""
    has_profile: bool
    on: bool
    on_air: str | None
    personalities: tuple[PersonalitySummary, ...]
