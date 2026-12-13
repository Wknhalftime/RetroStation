"""The worker's read of the Settings page's MusicBrainz source (AUD-R107).

The worker reads it on every wrap of a MusicBrainz client, through its own short connection to
the app database, so a change on the page applies from the next task with no restart.
"""

from __future__ import annotations

import psycopg

from backend.db.repositories.user_settings import PgUserSettingRepository
from backend.db.sync_conn import connect_sync
from backend.domain.system import (
    MUSICBRAINZ_SOURCE_SETTING,
    MusicBrainzSource,
    StorageUnavailableError,
    effective_musicbrainz_source,
)


def read_musicbrainz_source(database_url: str, mirror_config: object | None) -> MusicBrainzSource:
    """The source in effect: the API when *mirror_config* is None (no local copy set up),
    without a read; otherwise the stored choice, the local copy when none is stored.

    Raises:
        StorageUnavailableError: the app database could not be reached.
    """
    if mirror_config is None:
        return MusicBrainzSource.API
    try:
        with connect_sync(database_url, autocommit=True) as conn:
            stored = PgUserSettingRepository(conn).get(MUSICBRAINZ_SOURCE_SETTING)
    except psycopg.OperationalError as lost:
        raise StorageUnavailableError(
            f"{MUSICBRAINZ_SOURCE_SETTING} could not be read: the app database is not answering"
        ) from lost
    return effective_musicbrainz_source(None if stored is None else stored.value, configured=True)
