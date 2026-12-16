"""Acceptance tests: the cache fill's name searches from the local search service (AUD-R108).

Lance, 2026-12-14: "Ok go ahead and set up a local db search option but allow the old APi code to
stay. If there is a pythonic way to do that please do it". Design:
docs/superpowers/specs/2026-12-14-mb-local-search-design.md (draft 1).

``LocalSearchClient(website, local)`` holds two ``MusicBrainzApiClient`` objects of one class,
which differ only in their endpoint:

- the fill's two name searches go to the local one; everything else goes to musicbrainz.org;
- a local service that is down, or answers 429 or 5xx, is ``LocalSearchUnavailableError``. The
  fill stops on it, and the website is never asked instead;
- a local 4xx stays an ``httpx.HTTPStatusError``, so the fill skips that key, as it does for the
  website's;
- ``with_attempts`` makes a router of views. ``requests_sent`` counts both sides, and
  ``local_requests`` the local side alone.

Also here:
- ``NoCache``, the cache that holds nothing, for parity;
- ``MB_LOCAL_SEARCH_URL``;
- the choice ``musicbrainz_search_source``, which defaults to the API;
- its save rule.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from structlog.testing import capture_logs
from tenacity import wait_none

from backend.config import Settings, get_settings
from backend.domain.system import (
    MUSICBRAINZ_SEARCH_SOURCE_SETTING,
    MUSICBRAINZ_SOURCE_SETTING,
    InvalidSettingError,
    LocalSearchUnavailableError,
    MusicBrainzCache,
    MusicBrainzMirrorError,
    MusicBrainzSource,
    SystemDomainError,
    effective_search_source,
)
from backend.services import mb_clock
from backend.services.mb_client import MusicBrainzApiClient
from backend.services.mb_endpoint import local_endpoint
from backend.services.mb_local_search import (
    LocalSearchClient,
    NoCache,
    local_search_endpoint,
    search_source,
)
from backend.services.setting_rules import save_setting
from tests.fakes.musicbrainz_cache import FakeMusicBrainzCacheRepository
from tests.fakes.user_settings import FakeUserSettingRepository

LOCAL = "http://127.0.0.1:5000/ws/2"
ARTIST = "0383dadf-2a4e-4d10-a46a-e9e041da8eb3"
OTHER = "83d91898-7763-47d7-b03b-b92132375c47"
HIT = "b1a9c0e9-d987-4042-ae91-78d6a3267d69"

FOUND = {
    "count": 1,
    "recordings": [
        {
            "id": HIT,
            "score": 100,
            "title": "Bohemian Rhapsody",
            "artist-credit": [{"name": "Queen", "artist": {"id": ARTIST, "name": "Queen"}}],
        }
    ],
}


class Service:
    """One side's stand-in: answers by path, or by *answer* when given; keeps each request."""

    def __init__(self, answer: Callable[[httpx.Request], httpx.Response] | None = None) -> None:
        self.answer = answer
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.answer is not None:
            return self.answer(request)
        path = request.url.path.rstrip("/")
        if path.endswith("/recording"):
            return httpx.Response(200, json=FOUND, request=request)
        if path.endswith("/artist"):
            return httpx.Response(200, json={"count": 0, "artists": []}, request=request)
        return httpx.Response(404, json={"error": "Not Found"}, request=request)

    @property
    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]


class Closing(MusicBrainzApiClient):
    """A client that notes that it was closed."""

    closed = False

    def __exit__(self, *exc_info: object) -> None:
        self.closed = True
        super().__exit__(*exc_info)


@pytest.fixture(autouse=True)
def no_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The machine-wide clock's turn, noted (at its pace) instead of taken, and no backoff."""
    paces: list[float] = []

    def turn(clock: object = None, cadence_s: object = None) -> None:
        paces.append(mb_clock.pace())

    monkeypatch.setattr(mb_clock, "wait_turn", turn)
    retry = MusicBrainzApiClient._fetch.retry  # type: ignore[attr-defined]
    monkeypatch.setattr(retry, "wait", wait_none())
    return paces


def _pair(
    website: Service | None = None,
    local: Service | None = None,
    cache: FakeMusicBrainzCacheRepository | None = None,
) -> tuple[LocalSearchClient, Service, Service]:
    website = website if website is not None else Service()
    local = local if local is not None else Service()
    cache = cache if cache is not None else FakeMusicBrainzCacheRepository()
    client = LocalSearchClient(
        MusicBrainzApiClient(cache, transport=httpx.MockTransport(website)),
        MusicBrainzApiClient(
            cache, transport=httpx.MockTransport(local), endpoint=local_endpoint(LOCAL)
        ),
    )
    return client, website, local


# --- Routing ------------------------------------------------------------------------------------


def test_the_fills_two_name_searches_go_to_the_local_service() -> None:
    client, website, local = _pair()

    client.search_recordings_by_name_title(["queen"], "Bohemian Rhapsody")
    client.search_recording(ARTIST, "Bohemian Rhapsody")

    assert len(local.requests) == 2
    assert all(str(r.url).startswith(LOCAL) for r in local.requests)
    assert website.requests == []


@pytest.mark.parametrize(
    "call",
    [
        lambda c: c.search_artist("Queen"),
        lambda c: c.search_artist_aliases_by_mbids([ARTIST]),
        lambda c: c.search_artists_by_mbids([ARTIST]),
        lambda c: c.search_recordings_by_mbids([HIT]),
        lambda c: c.lookup_artist(ARTIST),
        lambda c: c.lookup_recording(HIT),
        lambda c: c.lookup_recordings([HIT]),
        lambda c: c.lookup_release(OTHER),
        lambda c: c.lookup_release_for_links(OTHER),
    ],
    ids=[
        "search_artist",
        "aliases",
        "artists_by_mbids",
        "recordings_by_mbids",
        "lookup_artist",
        "lookup_recording",
        "lookup_recordings",
        "lookup_release",
        "lookup_release_for_links",
    ],
)
def test_everything_else_goes_to_musicbrainz_org(call: Callable[[Any], object]) -> None:
    """Aliases and work links stay on the website in v1 (ask 8), and so does every other
    search and lookup (ask 3)."""
    client, website, local = _pair()

    call(client)

    assert local.requests == []
    assert website.requests
    assert all(str(r.url).startswith("https://musicbrainz.org/ws/2/") for r in website.requests)


def test_a_local_answer_lands_in_the_cache_the_fill_reads() -> None:
    cache = FakeMusicBrainzCacheRepository()
    client, _, _ = _pair(cache=cache)

    client.search_recordings_by_name_title(["queen"], "Bohemian Rhapsody")

    entry = cache.get("recording-name-title:queen:bohemian rhapsody")
    assert entry is not None
    assert entry.response_data["count"] == 1
    assert [hit["id"] for hit in entry.response_data["recordings"]] == [HIT]


# --- A local service that is down: fail closed ---------------------------------------------------


def _raise(error: type[httpx.TransportError]) -> Callable[[httpx.Request], httpx.Response]:
    def answer(request: httpx.Request) -> httpx.Response:
        raise error("local search", request=request)

    return answer


def _status(code: int) -> Callable[[httpx.Request], httpx.Response]:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(code, json={"error": "busy"}, request=request)

    return answer


DOWN = [
    _raise(httpx.ConnectError),
    _raise(httpx.ReadTimeout),
    _raise(httpx.RemoteProtocolError),
    _status(503),
    _status(500),
    _status(429),
]
DOWN_IDS = ["refused", "timeout", "dropped", "503", "500", "429"]
SEARCHES = [
    lambda c: c.search_recordings_by_name_title(["queen"], "Bohemian Rhapsody"),
    lambda c: c.search_recording(ARTIST, "Bohemian Rhapsody"),
]


@pytest.mark.parametrize("answer", DOWN, ids=DOWN_IDS)
@pytest.mark.parametrize("search", SEARCHES, ids=["name_title", "c18"])
def test_a_local_service_that_is_down_stops_with_a_clear_error_and_no_website_call(
    answer: Callable[[httpx.Request], httpx.Response], search: Callable[[Any], object]
) -> None:
    client, website, _ = _pair(local=Service(answer))
    view = client.with_attempts(1)

    with capture_logs() as logs, pytest.raises(LocalSearchUnavailableError) as stopped:
        search(view)

    assert "127.0.0.1:5000" in str(stopped.value)
    assert website.requests == []
    [logged] = [e for e in logs if e["event"] == "mb_local_search_unavailable"]
    assert logged["log_level"] == "error"
    assert logged["kind"]


def test_local_search_unavailable_is_no_mirror_error() -> None:
    """``MirrorFirstClient`` and ``mb_source`` catch ``MusicBrainzMirrorError`` and ask the
    website instead (AUD-R107). A local search failure must never be caught that way: the fill
    has no silent fallback."""
    assert issubclass(LocalSearchUnavailableError, SystemDomainError)
    assert not issubclass(LocalSearchUnavailableError, MusicBrainzMirrorError)


def test_a_local_bad_query_is_skipped_like_the_websites() -> None:
    """A 400 is the query's fault, not the service's: the fill skips that key (``_ask``)."""
    client, website, _ = _pair(local=Service(_status(400)))

    with pytest.raises(httpx.HTTPStatusError) as refused:
        client.with_attempts(1).search_recordings_by_name_title(["queen"], "Bohemian Rhapsody")

    assert not isinstance(refused.value, LocalSearchUnavailableError)
    assert refused.value.response.status_code == 400
    assert website.requests == []


def test_a_website_refusal_is_unchanged() -> None:
    """A 503 from musicbrainz.org stays the fill's failed call (pause, cut-off), as today."""
    client, _, local = _pair(website=Service(_status(503)))

    with pytest.raises(httpx.HTTPStatusError):
        client.with_attempts(1).search_artist_aliases_by_mbids([ARTIST])

    assert local.requests == []


# --- Views and counters -------------------------------------------------------------------------


def test_a_view_paces_the_website_side_only(no_clock: list[float]) -> None:
    client, _, _ = _pair()
    view = client.with_attempts(1, cadence_s=1.5)

    view.search_recordings_by_name_title(["queen"], "Bohemian Rhapsody")
    view.search_artist_aliases_by_mbids([ARTIST])

    assert no_clock == [1.5]  # one turn, the website's, at the view's cadence


def test_a_view_makes_its_tries_on_both_sides() -> None:
    local = Service(_status(503))
    website = Service(_status(503))
    client, _, _ = _pair(website=website, local=local)
    view = client.with_attempts(1)

    with pytest.raises(LocalSearchUnavailableError):
        view.search_recordings_by_name_title(["queen"], "Bohemian Rhapsody")
    with pytest.raises(httpx.HTTPStatusError):
        view.search_artist_aliases_by_mbids([ARTIST])

    assert (len(local.requests), len(website.requests)) == (1, 1)


def test_requests_sent_counts_both_sides_and_local_requests_the_local_side() -> None:
    client, _, _ = _pair()
    view = client.with_attempts(1)
    assert (view.requests_sent, view.local_requests) == (0, 0)

    view.search_recordings_by_name_title(["queen"], "Bohemian Rhapsody")
    view.search_recording(ARTIST, "Bohemian Rhapsody")
    view.search_artist_aliases_by_mbids([ARTIST])

    assert (view.requests_sent, view.local_requests) == (3, 2)
    assert view.live_fetches == 3


def test_cache_hits_count_both_sides() -> None:
    cache = FakeMusicBrainzCacheRepository()
    client, _, local = _pair(cache=cache)
    client.search_recordings_by_name_title(["queen"], "Bohemian Rhapsody")

    client.search_recordings_by_name_title(["queen"], "Bohemian Rhapsody")

    assert len(local.requests) == 1
    assert client.cache_hits == 1


def test_leaving_closes_both_clients() -> None:
    cache = FakeMusicBrainzCacheRepository()
    website = Closing(cache, transport=httpx.MockTransport(Service()))
    local = Closing(cache, transport=httpx.MockTransport(Service()), endpoint=local_endpoint(LOCAL))

    with LocalSearchClient(website, local) as client:
        client.search_recordings_by_name_title(["queen"], "Bohemian Rhapsody")

    assert (website.closed, local.closed) == (True, True)


# --- NoCache: the parity path -------------------------------------------------------------------


def test_no_cache_holds_nothing() -> None:
    cache = NoCache()
    now = datetime.now(UTC)
    entry = MusicBrainzCache(
        id=uuid4(),
        cache_key="recording-name-title:queen:bohemian rhapsody",
        entity_type="recording-name-title",
        entity_mbid="",
        response_data={"count": 0, "recordings": []},
        cached_at=now,
        expires_at=now + timedelta(days=1),
    )

    cache.set(entry)
    cache.set_many([entry])

    assert cache.get(entry.cache_key) is None
    assert cache.get_many([entry.cache_key]) == {}
    assert cache.live_keys([entry.cache_key]) == set()
    assert cache.delete_expired() == 0


def test_a_client_on_no_cache_asks_every_time_and_writes_nothing() -> None:
    local = Service()
    client = MusicBrainzApiClient(
        NoCache(), transport=httpx.MockTransport(local), endpoint=local_endpoint(LOCAL)
    )

    first = client.search_recordings_by_name_title(["queen"], "Bohemian Rhapsody")
    second = client.search_recordings_by_name_title(["queen"], "Bohemian Rhapsody")

    assert first == second
    assert len(local.requests) == 2
    assert (client.live_fetches, client.cache_hits) == (2, 0)


# --- MB_LOCAL_SEARCH_URL ------------------------------------------------------------------------


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    """No search URL from the environment or a .env: an empty value overrides it."""
    monkeypatch.setenv("MB_LOCAL_SEARCH_URL", "")
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()


def _settings(url: str | None) -> Settings:
    return Settings(_env_file=None, mb_local_search_url=url)  # type: ignore[call-arg]


@pytest.mark.usefixtures("clean_env")
@pytest.mark.parametrize("url", [None, ""])
def test_no_search_url_means_no_local_search(url: str | None) -> None:
    assert local_search_endpoint(_settings(url)) is None


@pytest.mark.usefixtures("clean_env")
def test_the_search_url_makes_a_local_endpoint() -> None:
    assert local_search_endpoint(_settings(LOCAL + "/")) == local_endpoint(LOCAL)


@pytest.mark.usefixtures("clean_env")
@pytest.mark.parametrize(
    "url", ["https://musicbrainz.org/ws/2", "http://192.168.1.20:5000/ws/2", "not a url"]
)
def test_a_search_url_off_this_machine_stops_startup(url: str) -> None:
    with pytest.raises(ValidationError, match="MB_LOCAL_SEARCH_URL"):
        _settings(url)


# --- The choice: musicbrainz_search_source, the API by default ----------------------------------


@pytest.mark.parametrize(
    ("configured", "stored", "expected"),
    [
        (False, None, MusicBrainzSource.API),
        (False, "local_db", MusicBrainzSource.API),
        (True, None, MusicBrainzSource.API),  # no row: the API (R107's default is the other way)
        (True, "api", MusicBrainzSource.API),
        (True, "local_db", MusicBrainzSource.LOCAL_DB),
        (True, "both", MusicBrainzSource.API),
    ],
)
def test_the_effective_search_source(
    configured: bool, stored: str | None, expected: MusicBrainzSource
) -> None:
    assert effective_search_source(stored, configured=configured) is expected


class CountingSettings(FakeUserSettingRepository):
    """Counts reads, so a test can show a row was never asked for."""

    reads = 0

    def get(self, key: str) -> Any:
        self.reads += 1
        return super().get(key)


def test_without_a_search_url_the_choice_is_never_read() -> None:
    """Every other install never queries ``user_settings`` for it."""
    repo = CountingSettings({MUSICBRAINZ_SEARCH_SOURCE_SETTING: "local_db"})

    assert search_source(repo, None) is MusicBrainzSource.API
    assert repo.reads == 0


def test_with_a_search_url_the_stored_choice_decides() -> None:
    endpoint = local_endpoint(LOCAL)

    assert search_source(CountingSettings({}), endpoint) is MusicBrainzSource.API
    chosen = CountingSettings({MUSICBRAINZ_SEARCH_SOURCE_SETTING: "local_db"})
    assert search_source(chosen, endpoint) is MusicBrainzSource.LOCAL_DB
    assert chosen.reads == 1


def test_the_lookup_choice_does_not_switch_searches() -> None:
    """R107's ``musicbrainz_source`` is about lookups by MBID; it moves no search."""
    repo = CountingSettings({MUSICBRAINZ_SOURCE_SETTING: "local_db"})

    assert search_source(repo, local_endpoint(LOCAL)) is MusicBrainzSource.API


# --- Saving the choice --------------------------------------------------------------------------


def test_the_api_can_always_be_saved(clean_env: pytest.MonkeyPatch) -> None:
    repo = FakeUserSettingRepository({})

    save_setting(repo, MUSICBRAINZ_SEARCH_SOURCE_SETTING, "api")

    saved = repo.get(MUSICBRAINZ_SEARCH_SOURCE_SETTING)
    assert saved is not None and saved.value == "api"


def test_an_unknown_value_is_refused_naming_the_key(clean_env: pytest.MonkeyPatch) -> None:
    repo = FakeUserSettingRepository({})

    with pytest.raises(InvalidSettingError, match=MUSICBRAINZ_SEARCH_SOURCE_SETTING):
        save_setting(repo, MUSICBRAINZ_SEARCH_SOURCE_SETTING, "both")
    assert repo.get(MUSICBRAINZ_SEARCH_SOURCE_SETTING) is None


def test_local_is_refused_where_no_search_service_is_set_up(
    clean_env: pytest.MonkeyPatch,
) -> None:
    repo = FakeUserSettingRepository({})

    with pytest.raises(InvalidSettingError, match="MB_LOCAL_SEARCH_URL"):
        save_setting(repo, MUSICBRAINZ_SEARCH_SOURCE_SETTING, "local_db")
    assert repo.get(MUSICBRAINZ_SEARCH_SOURCE_SETTING) is None


def test_local_can_be_saved_where_the_search_service_is_set_up(
    clean_env: pytest.MonkeyPatch,
) -> None:
    clean_env.setenv("MB_LOCAL_SEARCH_URL", LOCAL)
    get_settings.cache_clear()
    repo = FakeUserSettingRepository({})

    save_setting(repo, MUSICBRAINZ_SEARCH_SOURCE_SETTING, "local_db")

    saved = repo.get(MUSICBRAINZ_SEARCH_SOURCE_SETTING)
    assert saved is not None and saved.value == "local_db"


def test_the_setting_key_is_its_own() -> None:
    assert MUSICBRAINZ_SEARCH_SOURCE_SETTING == "musicbrainz_search_source"
    assert MUSICBRAINZ_SEARCH_SOURCE_SETTING != MUSICBRAINZ_SOURCE_SETTING
