"""The MusicBrainz source chosen on the Settings page, and what the page shows (AUD-R107).

The choice is the user setting ``musicbrainz_source``: "Local MusicBrainz DB" (``local_db``) or
"MusicBrainz API" (``api``). The source in effect is the API on any install without a local
copy; otherwise the stored choice, and the local copy when nothing is stored (Lance asked for
it on his production). The API process reads only the copy's replication date, for the
settings page; it never looks anything up there.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

import structlog

from backend.domain.system import (
    MUSICBRAINZ_SOURCE_SETTING,
    MusicBrainzMirrorError,
    MusicBrainzSource,
    effective_musicbrainz_source,
)
from backend.repositories.user_settings import UserSettingRepository
from backend.services.mb_mirror import MirrorConfig, MirrorReaderPort

logger = structlog.get_logger()

type OpenMirror = Callable[[MirrorConfig], MirrorReaderPort]


class SourceState(StrEnum):
    """Whether the local copy answers, as the page shows it."""

    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    NOT_CONFIGURED = "not_configured"


@dataclass(frozen=True)
class SourceStatus:
    """The page's view: the source in effect, whether a copy is set up, whether it answers, and
    its data date."""

    source: MusicBrainzSource
    configured: bool
    state: SourceState
    replicated_at: datetime | None


def musicbrainz_source(
    settings_repo: UserSettingRepository, config: MirrorConfig | None
) -> MusicBrainzSource:
    """The source in effect for this install's stored choice."""
    stored = settings_repo.get(MUSICBRAINZ_SOURCE_SETTING)
    return effective_musicbrainz_source(
        None if stored is None else stored.value, configured=config is not None
    )


def source_status(
    settings_repo: UserSettingRepository, config: MirrorConfig | None, open_mirror: OpenMirror
) -> SourceStatus:
    """What the page shows. A copy that can't be reached or read is a state, not an error; the
    reader is always closed. With no config nothing is opened."""
    source = musicbrainz_source(settings_repo, config)
    if config is None:
        return SourceStatus(source, False, SourceState.NOT_CONFIGURED, None)
    unavailable = SourceStatus(source, True, SourceState.UNAVAILABLE, None)
    try:
        reader = open_mirror(config)
    except MusicBrainzMirrorError as refused:
        logger.info("mb_mirror_status_unavailable", kind=type(refused).__name__)
        return unavailable
    try:
        replicated = reader.replicated_at()
    except MusicBrainzMirrorError as broken:
        logger.info("mb_mirror_status_unavailable", kind=type(broken).__name__)
        return unavailable
    finally:
        reader.close()
    return SourceStatus(source, True, SourceState.AVAILABLE, replicated)
