# LogLevel and LogCategory enums (in enums.py) belong to this subdomain.
# They are application-logging concerns, not broadcast-log models.
# The Log* prefix here refers to observability — not playlist ingestion.
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from backend.domain.enums import LogCategory, LogLevel, TaskStatus, TaskType


class SystemDomainError(Exception):
    """Base class for system-subdomain failures (settings, caches, logs, task progress).

    Not ``SystemError``: that name is a Python builtin.
    """


class StorageUnavailableError(SystemDomainError):
    """The database connection was lost mid-operation; a later attempt may succeed."""


class MusicBrainzHoldError(SystemDomainError):
    """MusicBrainz asked us (Retry-After) to wait longer than a call may: no request goes out
    before ``until`` (AUD-R105). The message names the time, in UTC.

    ``until`` is the exception's one argument, so the error pickles as it was raised.
    """

    def __init__(self, until: datetime) -> None:
        super().__init__(until)
        self.until = until

    def __str__(self) -> str:
        return (
            f"MusicBrainz asked us to wait until {self.until.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC"
        )


class MusicBrainzMirrorError(SystemDomainError):
    """The local MusicBrainz copy could not answer (AUD-R107): lookups use the API instead."""


class MirrorUnavailableError(MusicBrainzMirrorError):
    """The local copy could not be reached: refused, timed out, or the connection was lost.
    Normal for a few minutes after a reboot, while its database starts."""


class MirrorSchemaError(MusicBrainzMirrorError):
    """The local copy answered with an error other than a lost connection: most likely a table
    or column renamed by a MusicBrainz schema upgrade."""


MUSICBRAINZ_SOURCE_SETTING = "musicbrainz_source"
"""The user setting the Settings page's "MusicBrainz source" choice is stored under (AUD-R107)."""


class MusicBrainzSource(StrEnum):
    """Where lookups by MBID go first: Lance's "Local MusicBrainz DB" or "MusicBrainz API"."""

    LOCAL_DB = "local_db"
    API = "api"


def effective_musicbrainz_source(stored: str | None, *, configured: bool) -> MusicBrainzSource:
    """The source in use (AUD-R107): the API on an install with no local copy, whatever is
    stored; the API where the page says so; otherwise the local copy, so an install that has
    one and no stored choice uses it."""
    if not configured or stored == MusicBrainzSource.API.value:
        return MusicBrainzSource.API
    return MusicBrainzSource.LOCAL_DB


MUSICBRAINZ_SEARCH_SOURCE_SETTING = "musicbrainz_search_source"
"""The user setting that sends the cache fill's two name searches to the local MusicBrainz search
service (AUD-R108): ``local_db`` or ``api``. Separate from ``musicbrainz_source`` (lookups by
MBID), and the API when no row is stored."""


class LocalSearchUnavailableError(SystemDomainError):
    """The local MusicBrainz search service did not answer a search: refused, timed out, dropped,
    or a 429 or 5xx (AUD-R108). The cache fill stops on it and never asks the website instead.

    Not a ``MusicBrainzMirrorError``: the mirror's callers catch that one and fall back to the
    API, which the fill must never do. One message string, naming the service's base URL."""


def effective_search_source(stored: str | None, *, configured: bool) -> MusicBrainzSource:
    """Where the cache fill's name searches go (AUD-R108): the local search service only where one
    is configured and ``local_db`` is stored; otherwise, no row included, the API."""
    if configured and stored == MusicBrainzSource.LOCAL_DB.value:
        return MusicBrainzSource.LOCAL_DB
    return MusicBrainzSource.API


MUSICBRAINZ_ORG_SOURCE = "musicbrainz.org"
"""A cache row's ``source`` when musicbrainz.org answered it (AUD-R108): every row written before
the column, and every writer that names none."""


@dataclass(frozen=True)
class MusicBrainzCache:
    id: UUID
    cache_key: str
    entity_type: str
    entity_mbid: str
    response_data: dict[str, Any]
    cached_at: datetime
    expires_at: datetime
    # The service that answered (AUD-R108): its endpoint's name, "musicbrainz.org" or "local".
    source: str = MUSICBRAINZ_ORG_SOURCE


@dataclass
class TaskProgress:
    task_id: str
    task_type: TaskType
    status: TaskStatus
    progress_data: dict[str, Any]
    started_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None


@dataclass
class UserSetting:
    key: str
    value: str
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class SettingsError(SystemDomainError):
    """Base class for user-settings refusals (D27; PR G1). Not a ``StorageUnavailableError``:
    a refused value answers 422, a lost connection 503."""


class InvalidSettingError(SettingsError):
    """A setting's value fails the rule for its key (D27): refused, naming the key."""


class ManagedSettingError(SettingsError):
    """A setting is written only by its own path; the generic save refuses it (PG2)."""


@dataclass
class SystemLog:
    category: LogCategory
    level: LogLevel
    message: str
    id: UUID = field(default_factory=uuid4)
    trace_id: str | None = None
    details: dict[str, Any] | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
