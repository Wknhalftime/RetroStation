"""Acceptance test: a mirror without the expected schema raises MirrorSchemaError (AUD-R107).

After a MusicBrainz schema upgrade a renamed table or column raises psycopg's ProgrammingError.
The adapter maps it into the MusicBrainzMirrorError family, so MirrorFirstClient falls back to
the API instead of crashing a task. The test database has no ``musicbrainz`` schema at all,
which raises the same error class.
"""

from __future__ import annotations

import psycopg
import pytest

from backend.domain.system import MirrorSchemaError
from backend.services.mb_mirror import MirrorConfig, PgMirrorReader

pytestmark = pytest.mark.integration

A = "00000000-0000-4000-8000-00000000000a"


def _config_for(db_url: str) -> MirrorConfig:
    info = psycopg.conninfo.conninfo_to_dict(db_url)
    return MirrorConfig(
        host=str(info.get("host", "localhost")),
        port=int(info.get("port", 5432)),
        dbname=str(info["dbname"]),
        user=str(info["user"]),
        password=str(info.get("password", "")),
    )


@pytest.mark.parametrize(
    "read",
    [
        lambda r: r.artist(A),
        lambda r: r.recording(A),
        lambda r: r.release(A),
        lambda r: r.recordings_by_mbids([A]),
        lambda r: r.artists_by_mbids([A]),
        lambda r: r.aliases_by_mbids([A]),
        lambda r: r.replicated_at(),
    ],
    ids=["artist", "recording", "release", "recordings", "artists", "aliases", "replicated_at"],
)
def test_a_missing_schema_is_a_mirror_schema_error(_migrated_db_url: str, read: object) -> None:
    reader = PgMirrorReader.open(_config_for(_migrated_db_url))
    try:
        with pytest.raises(MirrorSchemaError):
            read(reader)  # type: ignore[operator]
    finally:
        reader.close()


def test_the_session_is_read_only(_migrated_db_url: str) -> None:
    """Belt and braces until the read-only login exists: no write can start."""
    reader = PgMirrorReader.open(_config_for(_migrated_db_url))
    try:
        assert reader.session_read_only() is True
    finally:
        reader.close()
