"""Acceptance test: the API process never switches the local MusicBrainz copy on (AUD-R107).

The API's one MusicBrainz route (``/mb-artists``) is a name search, which stays on the API (D2),
so the lifespan opens no ``mirror_enabled`` scope. With Lance's .env carrying MB_MIRROR_*, a
router test that runs the lifespan must still see the plain client, during and after.
"""

from __future__ import annotations

import pytest

from backend.config import get_settings
from backend.services.mb_mirror import MirrorConfig, PgMirrorReader
from backend.services.mb_mirror_first import mirror_first
from tests.fakes.mb_client import FakeMbClient
from tests.lifespan_client import lifespan_client

MIRROR_ENV = {
    "MB_MIRROR_HOST": "127.0.0.1",
    "MB_MIRROR_PORT": "5433",
    "MB_MIRROR_DB": "musicbrainz_db",
    "MB_MIRROR_USER": "musicbrainz",
    "MB_MIRROR_PASSWORD": "lifespan-test-pw",
}


def test_the_lifespan_never_switches_the_mirror_on(
    _migrated_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _no_connect(config: MirrorConfig) -> None:
        raise AssertionError("the API process opened the mirror")

    monkeypatch.setattr(PgMirrorReader, "open", staticmethod(_no_connect))
    monkeypatch.setenv("DATABASE_URL", _migrated_db_url)
    monkeypatch.setenv("RETROSTATION_SKIP_BOOT_MIGRATIONS", "1")
    for name, value in MIRROR_ENV.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    from backend.main import app

    api = FakeMbClient()
    try:
        with lifespan_client(app):
            assert mirror_first(api) is api
        assert mirror_first(api) is api
    finally:
        get_settings.cache_clear()
