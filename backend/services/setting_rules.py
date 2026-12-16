"""Generic user-settings validation and write path (D27; PG2).

Every save of a user setting goes through :func:`save_setting`, whatever the caller: the
generic ``PUT /api/v1/settings/{key}`` route and every feature-specific setter (e.g.
``set_max_sessions``). A key with its own write path (``MANAGED``) is refused here; a key
with a validation rule is checked before it is stored; any other key is stored as given.
"""

from __future__ import annotations

from collections.abc import Callable

from backend.config import get_settings
from backend.domain.enums import LinkerMode
from backend.domain.linking import ARTIST_LINKER_SETTING
from backend.domain.system import (
    MUSICBRAINZ_SEARCH_SOURCE_SETTING,
    MUSICBRAINZ_SOURCE_SETTING,
    InvalidSettingError,
    ManagedSettingError,
    MusicBrainzSource,
    UserSetting,
)
from backend.repositories.user_settings import UserSettingRepository
from backend.services import link_gate
from backend.services.mb_mirror import missing_mirror_keys
from backend.services.streaming.errors import InvalidStreamSettingError
from backend.services.streaming.max_sessions import MAX_SESSIONS_KEY, parse_max_sessions

MANAGED = frozenset({"stream_sign_off"})
"""Keys written only by their own path; the generic save refuses them (PG2, D26). The sign-off
clip's own write path lands in PR G1's Task 3; this is its key, named directly rather than
imported, so the generic settings path has no dependency on the sign-off module."""

type _Validator = Callable[[str], None]
"""Raises a streaming-domain error (wrapped below) or ``InvalidSettingError`` on a bad value;
returns normally on a good one."""


def _check_max_sessions(value: str) -> None:
    parse_max_sessions(value)


def _check_artist_linker(value: str) -> None:
    """Phase 4.2 S5, E4, D16: ``dry_run`` always; ``linker`` only while the gate passes at the
    thresholds the app runs at; nothing else."""
    if value == LinkerMode.DRY_RUN.value:
        return
    if value != LinkerMode.LINKER.value:
        raise InvalidSettingError(
            f"{ARTIST_LINKER_SETTING} must be 'dry_run' or 'linker', got {value!r}"
        )
    # Imported here: the factory builds the thresholds, and it imports most of the services.
    from backend.services.repository_factory import build_thresholds

    if not link_gate.harness_passed(build_thresholds(get_settings()).linking):
        raise InvalidSettingError(
            f"{ARTIST_LINKER_SETTING} can be 'linker' only once the newest harness report"
            " passes, at today's thresholds, with no named case failing"
        )


def _check_musicbrainz_source(value: str) -> None:
    """AUD-R107: ``local_db`` or ``api``; ``local_db`` only on an install with a local copy. The
    refusal names the missing ``MB_MIRROR_*`` keys, never their values."""
    if value not in {source.value for source in MusicBrainzSource}:
        raise InvalidSettingError(
            f"{MUSICBRAINZ_SOURCE_SETTING} must be 'local_db' or 'api', got {value!r}"
        )
    if value != MusicBrainzSource.LOCAL_DB.value:
        return
    missing = missing_mirror_keys(get_settings())
    if missing:
        raise InvalidSettingError(
            f"{MUSICBRAINZ_SOURCE_SETTING} can be 'local_db' only where a local MusicBrainz"
            f" copy is set up: set {', '.join(missing)} in .env"
        )


def _check_musicbrainz_search_source(value: str) -> None:
    """AUD-R108: ``local_db`` or ``api``; ``local_db`` only where a local search service is set
    up. The refusal names ``MB_LOCAL_SEARCH_URL``, never its value."""
    if value not in {source.value for source in MusicBrainzSource}:
        raise InvalidSettingError(
            f"{MUSICBRAINZ_SEARCH_SOURCE_SETTING} must be 'local_db' or 'api', got {value!r}"
        )
    if value == MusicBrainzSource.LOCAL_DB.value and get_settings().mb_local_search_url is None:
        raise InvalidSettingError(
            f"{MUSICBRAINZ_SEARCH_SOURCE_SETTING} can be 'local_db' only where a local MusicBrainz"
            " search service is set up: set MB_LOCAL_SEARCH_URL in .env"
        )


_VALIDATORS: dict[str, _Validator] = {
    MAX_SESSIONS_KEY: _check_max_sessions,
    ARTIST_LINKER_SETTING: _check_artist_linker,
    MUSICBRAINZ_SOURCE_SETTING: _check_musicbrainz_source,
    MUSICBRAINZ_SEARCH_SOURCE_SETTING: _check_musicbrainz_search_source,
}


def save_setting(settings: UserSettingRepository, key: str, value: str) -> UserSetting:
    """Validate and persist one user setting (D27; PG2).

    Args:
        settings: The repository to read and write the setting on.
        key: The setting's key.
        value: The raw value to store.

    Returns:
        The persisted :class:`UserSetting`.

    Raises:
        ManagedSettingError: ``key`` is written only by its own path (PG2).
        InvalidSettingError: ``key`` has a rule and ``value`` fails it (D27), naming the key.
    """
    if key in MANAGED:
        raise ManagedSettingError(f"{key} is managed; it cannot be set directly")
    validate = _VALIDATORS.get(key)
    if validate is not None:
        try:
            validate(value)
        except InvalidStreamSettingError as bad_value:
            raise InvalidSettingError(str(bad_value)) from bad_value
    return settings.upsert(UserSetting(key=key, value=value))
