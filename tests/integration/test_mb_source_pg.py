"""Acceptance test: the worker reads the Settings page's MusicBrainz source from the app DB
(AUD-R107, draft 6, "The source choice").

``read_musicbrainz_source(database_url, config)`` opens its own connection, reads the
``musicbrainz_source`` row and returns the effective source. A configured install with no row
uses the local copy, a row saying ``api`` uses the API, and an install without a mirror config
always uses the API. The worker's ``read_source`` calls it with the worker's settings; the wiring
tests check that in a child process, so this test never imports the worker module (importing it
registers its hooks on the shared ``huey``).
"""

from __future__ import annotations

import psycopg
import pytest

from backend.db.musicbrainz_source_reads import read_musicbrainz_source
from backend.domain.system import (
    MUSICBRAINZ_SOURCE_SETTING,
    MusicBrainzSource,
    StorageUnavailableError,
)
from backend.services.mb_mirror import MirrorConfig

pytestmark = pytest.mark.integration

CONFIG = MirrorConfig(
    host="127.0.0.1", port=5433, dbname="musicbrainz_db", user="musicbrainz", password="pw"
)


def _store(db_url: str, value: str) -> None:
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO user_settings (key, value) VALUES (%s, %s)"
            " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            (MUSICBRAINZ_SOURCE_SETTING, value),
        )


def test_a_configured_install_with_no_row_uses_the_local_copy(migrated_db: str) -> None:
    assert read_musicbrainz_source(migrated_db, CONFIG) is MusicBrainzSource.LOCAL_DB


def test_the_api_choice_on_the_page_reaches_the_worker(migrated_db: str) -> None:
    _store(migrated_db, "api")
    assert read_musicbrainz_source(migrated_db, CONFIG) is MusicBrainzSource.API


def test_a_change_on_the_page_is_read_on_the_next_call(migrated_db: str) -> None:
    _store(migrated_db, "api")
    assert read_musicbrainz_source(migrated_db, CONFIG) is MusicBrainzSource.API

    _store(migrated_db, "local_db")
    assert read_musicbrainz_source(migrated_db, CONFIG) is MusicBrainzSource.LOCAL_DB


def test_an_install_without_a_mirror_config_uses_the_api_whatever_the_row(
    migrated_db: str,
) -> None:
    _store(migrated_db, "local_db")
    assert read_musicbrainz_source(migrated_db, None) is MusicBrainzSource.API


def test_an_unreachable_app_db_is_a_storage_unavailable_error(migrated_db: str) -> None:
    """The worker turns this into "API for that task" with a WARNING (wiring tests)."""
    info = psycopg.conninfo.conninfo_to_dict(migrated_db)
    info["dbname"] = "retrostation_no_such_database"
    missing = psycopg.conninfo.make_conninfo(**{k: str(v) for k, v in info.items()})

    with pytest.raises(StorageUnavailableError):
        read_musicbrainz_source(missing, CONFIG)
