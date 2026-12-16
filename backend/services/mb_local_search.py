"""The cache fill's name searches from the local MusicBrainz search service (AUD-R108).

Lance, 2026-12-14: "Ok go ahead and set up a local db search option but allow the old APi code to
stay". One client class, two endpoints: ``LocalSearchClient(website, local)`` holds two
``MusicBrainzApiClient`` objects that differ only in their ``MbEndpoint``, and routes by method:

- the fill's two name searches, ``search_recordings_by_name_title`` and ``search_recording``, go
  to the local service; every other method, the alias search and ``search_artist`` included, goes
  to musicbrainz.org;
- a local service that is down (refused, timed out, dropped) or answers 429 or 5xx raises
  ``LocalSearchUnavailableError``, logged as ``mb_local_search_unavailable``: the fill stops, and
  the website is never asked instead. A local 4xx stays an ``httpx.HTTPStatusError``, so the fill
  skips that key as it does the website's.

The choice: ``MB_LOCAL_SEARCH_URL`` (.env) says a service is set up (``local_search_endpoint``),
and the user setting ``musicbrainz_search_source`` chooses it (``search_source``); with no URL the
row is never read. ``NoCache`` is the cache that holds nothing, for the parity script, which must
ask every time and write nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import httpx
import structlog

from backend.config import Settings
from backend.domain.system import (
    MUSICBRAINZ_SEARCH_SOURCE_SETTING,
    LocalSearchUnavailableError,
    MusicBrainzCache,
    MusicBrainzSource,
    effective_search_source,
)
from backend.repositories.musicbrainz_cache import MusicBrainzCacheRepository
from backend.repositories.user_settings import UserSettingRepository
from backend.services.mb_client import MusicBrainzApiClient, Progress
from backend.services.mb_endpoint import MbEndpoint, local_endpoint
from backend.services.mb_types import (
    MbAlias,
    MbArtist,
    MbArtistResult,
    MbNameTitleResult,
    MbRecording,
    MbRelease,
)
from backend.services.recording_search import is_transient_mb_failure

logger = structlog.get_logger()


class LocalSearchClient:
    """A ``MusicBrainzClientProtocol`` that sends the cache fill's two name searches to *local*
    and everything else to *website*, failing closed when *local* is down.

    The counters are both sides' together: ``requests_sent`` is every HTTP attempt, so the fill's
    caps and per-call tallies read as today, and ``local_requests`` is the local share. Leaving
    the block closes both clients.
    """

    def __init__(self, website: MusicBrainzApiClient, local: MusicBrainzApiClient) -> None:
        self._website = website
        self._local = local

    def __enter__(self) -> LocalSearchClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        try:
            self._website.__exit__(*exc_info)
        finally:
            self._local.__exit__(*exc_info)

    def with_attempts(self, attempts: int, *, cadence_s: float | None = None) -> LocalSearchClient:
        """A router of views: the website's at *cadence_s* (the fill's pace), the local one with
        the same *attempts* and no turn at all."""
        return LocalSearchClient(
            self._website.with_attempts(attempts, cadence_s=cadence_s),
            self._local.with_attempts(attempts),
        )

    # --- counters --------------------------------------------------------------------------

    @property
    def live_fetches(self) -> int:
        return self._website.live_fetches + self._local.live_fetches

    @live_fetches.setter
    def live_fetches(self, value: int) -> None:
        """Set the total; the local share stays, the website's takes the rest."""
        self._website.live_fetches = value - self._local.live_fetches

    @property
    def cache_hits(self) -> int:
        return self._website.cache_hits + self._local.cache_hits

    @cache_hits.setter
    def cache_hits(self, value: int) -> None:
        """Set the total; the local share stays, the website's takes the rest."""
        self._website.cache_hits = value - self._local.cache_hits

    @property
    def requests_sent(self) -> int:
        """Every HTTP attempt, on both sides."""
        return self._website.requests_sent + self._local.requests_sent

    @property
    def local_requests(self) -> int:
        """The attempts that went to the local search service."""
        return self._local.requests_sent

    # --- the two searches that go local -----------------------------------------------------

    def search_recordings_by_name_title(
        self, name_words: Sequence[str], title: str
    ) -> MbNameTitleResult:
        return self._ask_local(
            "name_title", lambda: self._local.search_recordings_by_name_title(name_words, title)
        )

    def search_recording(self, artist_mbid: str, title: str, limit: int = 10) -> list[MbRecording]:
        return self._ask_local(
            "recording", lambda: self._local.search_recording(artist_mbid, title, limit)
        )

    def _ask_local[T](self, search: str, ask: Callable[[], T]) -> T:
        """*ask* of the local service; a service that is down is ``LocalSearchUnavailableError``.

        Raises:
            LocalSearchUnavailableError: refused, timed out, dropped, or a 429 or 5xx.
            httpx.HTTPError: any other failure, unchanged (a 400 is the query's fault).
        """
        try:
            return ask()
        except httpx.HTTPStatusError as refused:
            if not is_transient_mb_failure(refused):
                raise
            raise self._unavailable(search, f"HTTP {refused.response.status_code}") from refused
        except httpx.TransportError as down:
            if not is_transient_mb_failure(down):
                raise
            raise self._unavailable(search, type(down).__name__) from down

    def _unavailable(self, search: str, kind: str) -> LocalSearchUnavailableError:
        base_url = self._local.endpoint.base_url
        logger.error("mb_local_search_unavailable", url=base_url, search=search, kind=kind)
        return LocalSearchUnavailableError(f"local search at {base_url} failed ({search}): {kind}")

    # --- everything else stays on musicbrainz.org --------------------------------------------

    def search_artist(self, name: str) -> list[MbArtistResult]:
        return self._website.search_artist(name)

    def lookup_artist(self, mbid: str) -> MbArtist | None:
        return self._website.lookup_artist(mbid)

    def lookup_release(self, mbid: str) -> MbRelease | None:
        return self._website.lookup_release(mbid)

    def lookup_recording(self, mbid: str) -> MbRecording | None:
        return self._website.lookup_recording(mbid)

    def search_recordings_by_mbids(self, mbids: Sequence[str]) -> dict[str, MbRecording]:
        return self._website.search_recordings_by_mbids(mbids)

    def search_artists_by_mbids(
        self, mbids: Sequence[str], *, on_progress: Progress | None = None
    ) -> dict[str, MbArtist]:
        return self._website.search_artists_by_mbids(mbids, on_progress=on_progress)

    def lookup_recordings(
        self, mbids: Sequence[str], *, on_progress: Progress | None = None
    ) -> dict[str, MbRecording | None]:
        return self._website.lookup_recordings(mbids, on_progress=on_progress)

    def search_artist_aliases_by_mbids(self, mbids: Sequence[str]) -> dict[str, list[MbAlias]]:
        return self._website.search_artist_aliases_by_mbids(mbids)

    def lookup_release_for_links(self, mbid: str) -> MbRelease | None:
        return self._website.lookup_release_for_links(mbid)


class NoCache(MusicBrainzCacheRepository):
    """A cache that holds nothing: every read misses and every write is dropped, so a client on
    it asks every time and leaves no row (the parity script's path)."""

    def get(self, cache_key: str) -> MusicBrainzCache | None:
        return None

    def get_many(self, cache_keys: Sequence[str]) -> dict[str, MusicBrainzCache]:
        return {}

    def live_keys(self, cache_keys: Sequence[str]) -> set[str]:
        return set()

    def set(self, cache: MusicBrainzCache) -> None:
        return None

    def set_many(self, caches: Sequence[MusicBrainzCache]) -> None:
        return None

    def delete_expired(self) -> int:
        return 0


def local_search_endpoint(settings: Settings) -> MbEndpoint | None:
    """The local search service this machine has set up (``MB_LOCAL_SEARCH_URL``), or None."""
    url = settings.mb_local_search_url
    return None if url is None else local_endpoint(url)


def search_source(
    settings_repo: UserSettingRepository, endpoint: MbEndpoint | None
) -> MusicBrainzSource:
    """Where the fill's name searches go: the stored ``musicbrainz_search_source`` where a local
    service is set up, read only then; the API everywhere else, and when nothing is stored."""
    if endpoint is None:
        return MusicBrainzSource.API
    stored = settings_repo.get(MUSICBRAINZ_SEARCH_SOURCE_SETTING)
    return effective_search_source(None if stored is None else stored.value, configured=True)
