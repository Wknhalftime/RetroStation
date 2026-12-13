"""Acceptance tests: the MusicBrainz source chosen on the Settings page (AUD-R107).

Design: docs/superpowers/specs/2026-12-13-mb-mirror-first-lookup-design.md (draft 6, "The
source choice"). Lance, 2026-12-13 (session local_3d44b561): "call it local muscibrainz db, and
musicbrainz API on the Settings page ... But I would like to use our local db for this
production to speed things up".

- ``musicbrainz_source`` is the effective source: the API on any install without a mirror
  config, whatever the row says; the API when the row says ``api``; otherwise the local copy (so
  a configured install with no row uses it, as Lance asked for his production).
- Saving goes through ``save_setting`` (D27, PG2): a value other than ``local_db`` or ``api`` is
  refused, and so is ``local_db`` while the install has no mirror config.
- ``source_status`` is what the page shows: the effective source, whether a mirror is
  configured, and whether the copy answers, with its data date. A copy that can't be reached is a
  status, not an error. With no config nothing is opened. The reader is always closed.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

from backend.config import get_settings
from backend.domain.system import (
    MUSICBRAINZ_SOURCE_SETTING,
    InvalidSettingError,
    MirrorSchemaError,
    MirrorUnavailableError,
    MusicBrainzSource,
)
from backend.services.mb_mirror import MirrorConfig
from backend.services.mb_source import SourceState, SourceStatus, musicbrainz_source, source_status
from backend.services.setting_rules import save_setting
from tests.fakes.mb_mirror import FakeMirrorReader
from tests.fakes.user_settings import FakeUserSettingRepository

CONFIG = MirrorConfig(
    host="127.0.0.1", port=5433, dbname="musicbrainz_db", user="musicbrainz", password="pw"
)
REPLICATED = datetime(2026, 12, 13, 3, 0, tzinfo=UTC)
MIRROR_ENV = {
    "MB_MIRROR_HOST": "127.0.0.1",
    "MB_MIRROR_USER": "musicbrainz",
    "MB_MIRROR_PASSWORD": "pw",
}


def _row(value: str | None) -> FakeUserSettingRepository:
    return FakeUserSettingRepository({} if value is None else {MUSICBRAINZ_SOURCE_SETTING: value})


@pytest.fixture
def no_mirror_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every other install: empty values override whatever a .env holds."""
    for name in MIRROR_ENV:
        monkeypatch.setenv(name, "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def mirror_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name, value in MIRROR_ENV.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# --- The effective source --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("config", "row", "expected"),
    [
        (None, None, MusicBrainzSource.API),
        (None, "local_db", MusicBrainzSource.API),
        (None, "api", MusicBrainzSource.API),
        (CONFIG, "api", MusicBrainzSource.API),
        (CONFIG, "local_db", MusicBrainzSource.LOCAL_DB),
        (CONFIG, None, MusicBrainzSource.LOCAL_DB),
    ],
)
def test_the_effective_source(
    config: MirrorConfig | None, row: str | None, expected: MusicBrainzSource
) -> None:
    assert musicbrainz_source(_row(row), config) is expected


def test_the_values_are_the_ones_the_page_stores() -> None:
    assert MUSICBRAINZ_SOURCE_SETTING == "musicbrainz_source"
    assert {source.value for source in MusicBrainzSource} == {"local_db", "api"}


# --- Saving the choice -----------------------------------------------------------------------


@pytest.mark.usefixtures("mirror_env")
def test_an_unknown_value_is_refused_naming_the_key() -> None:
    settings = _row(None)
    with pytest.raises(InvalidSettingError, match=MUSICBRAINZ_SOURCE_SETTING):
        save_setting(settings, MUSICBRAINZ_SOURCE_SETTING, "both")
    assert settings.get(MUSICBRAINZ_SOURCE_SETTING) is None


@pytest.mark.usefixtures("no_mirror_env")
def test_the_local_copy_is_refused_where_none_is_set_up() -> None:
    settings = _row(None)
    with pytest.raises(InvalidSettingError, match="MB_MIRROR_"):
        save_setting(settings, MUSICBRAINZ_SOURCE_SETTING, "local_db")
    assert settings.get(MUSICBRAINZ_SOURCE_SETTING) is None


def test_the_refusal_names_the_missing_keys_and_none_of_the_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Host and user set, password missing: the message names MB_MIRROR_PASSWORD only."""
    monkeypatch.setenv("MB_MIRROR_HOST", "mirror-host.example")
    monkeypatch.setenv("MB_MIRROR_USER", "mirror-user")
    monkeypatch.setenv("MB_MIRROR_PASSWORD", "")
    get_settings.cache_clear()
    try:
        with pytest.raises(InvalidSettingError) as refused:
            save_setting(_row(None), MUSICBRAINZ_SOURCE_SETTING, "local_db")
    finally:
        get_settings.cache_clear()

    message = str(refused.value)
    assert "MB_MIRROR_PASSWORD" in message
    assert "MB_MIRROR_HOST" not in message
    assert "mirror-host.example" not in message
    assert "mirror-user" not in message


@pytest.mark.usefixtures("mirror_env")
def test_the_local_copy_is_saved_where_one_is_set_up() -> None:
    settings = _row("api")
    save_setting(settings, MUSICBRAINZ_SOURCE_SETTING, "local_db")
    stored = settings.get(MUSICBRAINZ_SOURCE_SETTING)
    assert stored is not None
    assert stored.value == "local_db"


@pytest.mark.usefixtures("no_mirror_env")
def test_the_api_can_always_be_chosen() -> None:
    settings = _row(None)
    save_setting(settings, MUSICBRAINZ_SOURCE_SETTING, "api")
    stored = settings.get(MUSICBRAINZ_SOURCE_SETTING)
    assert stored is not None
    assert stored.value == "api"


# --- What the page shows ---------------------------------------------------------------------


class _Opener:
    """Hands back one reader, or raises, and records each config it was asked for."""

    def __init__(
        self, reader: FakeMirrorReader | None = None, fail_with: Exception | None = None
    ) -> None:
        self.reader = reader
        self.fail_with = fail_with
        self.asked: list[MirrorConfig] = []

    def __call__(self, config: MirrorConfig) -> FakeMirrorReader:
        self.asked.append(config)
        if self.fail_with is not None:
            raise self.fail_with
        assert self.reader is not None
        return self.reader


def test_an_available_copy_shows_its_data_date_and_is_closed() -> None:
    reader = FakeMirrorReader(replicated_at=REPLICATED)
    opener = _Opener(reader)

    status = source_status(_row(None), CONFIG, opener)

    assert status == SourceStatus(
        source=MusicBrainzSource.LOCAL_DB,
        configured=True,
        state=SourceState.AVAILABLE,
        replicated_at=REPLICATED,
    )
    assert opener.asked == [CONFIG]
    assert reader.closed


def test_with_the_api_chosen_the_page_still_shows_whether_the_copy_answers() -> None:
    reader = FakeMirrorReader(replicated_at=REPLICATED)

    status = source_status(_row("api"), CONFIG, _Opener(reader))

    assert status.source is MusicBrainzSource.API
    assert status.state is SourceState.AVAILABLE
    assert status.replicated_at == REPLICATED
    assert reader.closed


def test_a_refused_connect_is_a_status_not_an_error() -> None:
    """Docker not up yet after a reboot: lookups use the API, and the page says so."""
    opener = _Opener(fail_with=MirrorUnavailableError("connection refused"))

    status = source_status(_row("local_db"), CONFIG, opener)

    assert status == SourceStatus(
        source=MusicBrainzSource.LOCAL_DB,
        configured=True,
        state=SourceState.UNAVAILABLE,
        replicated_at=None,
    )


def test_a_broken_copy_is_unavailable_and_still_closed() -> None:
    reader = FakeMirrorReader(fail_with=MirrorSchemaError("column does not exist"))

    status = source_status(_row(None), CONFIG, _Opener(reader))

    assert status.state is SourceState.UNAVAILABLE
    assert status.replicated_at is None
    assert reader.closed


def test_with_no_config_nothing_is_opened() -> None:
    opener = _Opener(FakeMirrorReader(replicated_at=REPLICATED))

    status = source_status(_row("local_db"), None, opener)

    assert status == SourceStatus(
        source=MusicBrainzSource.API,
        configured=False,
        state=SourceState.NOT_CONFIGURED,
        replicated_at=None,
    )
    assert opener.asked == []


def test_the_states_are_the_ones_the_page_reads() -> None:
    assert {state.value for state in SourceState} == {
        "available",
        "unavailable",
        "not_configured",
    }
