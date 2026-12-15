"""Acceptance tests: one MusicBrainz client, its endpoint injected (AUD-R108).

Lance, 2026-12-14: "Ok go ahead and set up a local db search option but allow the old APi code to
stay. If there is a pythonic way to do that please do it". Design:
docs/superpowers/specs/2026-12-14-mb-local-search-design.md (draft 1), "The pythonic shape".

``MusicBrainzApiClient`` takes a frozen ``MbEndpoint``. The default is musicbrainz.org, so every
existing caller builds today's client. A local endpoint changes only where requests go and the
rules of that place:

- the base URL;
- no turn on the machine-wide clock;
- no Retry-After hold, set or read: a local answer never holds the website's clock, and the
  website's hold never stops a local request;
- a 60 s timeout;
- an empty search answer kept 7 days.

The query, slimming, cache key, ``entity_type`` and payload are the same, so the same answer lands
as the same row, except its ``source``: the endpoint's name, "musicbrainz.org" or "local" (ask 7,
Lance: "Add a source column").
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from tenacity import wait_none

from backend.domain.system import MusicBrainzCache, MusicBrainzHoldError
from backend.services import mb_clock
from backend.services.mb_client import MusicBrainzApiClient
from backend.services.mb_endpoint import MUSICBRAINZ_ORG, MbEndpoint, local_endpoint
from backend.services.mb_retry_after import RetryAfterHeard
from tests.fakes.musicbrainz_cache import FakeMusicBrainzCacheRepository

LOCAL = "http://127.0.0.1:5000/ws/2"
ARTIST = "0383dadf-2a4e-4d10-a46a-e9e041da8eb3"
HIT = "b1a9c0e9-d987-4042-ae91-78d6a3267d69"
RUNNER_UP = "ebf79ba5-085e-48d2-9eb8-2d992fbf0f6d"
RELEASE = "1dc4c347-a1db-32aa-b14f-bc9cc507b843"
TTL_DAYS = 3650

type Handler = Callable[[httpx.Request], httpx.Response]


def _hit(mbid: str, score: int) -> dict[str, Any]:
    return {
        "id": mbid,
        "score": score,
        "title": "Bohemian Rhapsody",
        "length": 354000,
        "video": False,
        "artist-credit": [{"name": "Queen", "artist": {"id": ARTIST, "name": "Queen"}}],
        "releases": [{"id": RELEASE, "title": "A Night at the Opera"}],
    }


FOUND = {"count": 2, "offset": 0, "recordings": [_hit(HIT, 100), _hit(RUNNER_UP, 97)]}
EMPTY = {"count": 0, "offset": 0, "recordings": []}


class Server:
    """A MusicBrainz stand-in: answers every request with *answer*, keeping each request."""

    def __init__(self, answer: Handler | dict[str, Any] = FOUND) -> None:
        self.answer = answer
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if callable(self.answer):
            return self.answer(request)
        return httpx.Response(200, json=self.answer, request=request)


class Turns:
    """Stands in for ``mb_clock.wait_turn``: counts the turns taken."""

    def __init__(self) -> None:
        self.taken = 0

    def __call__(self, clock: object = None, cadence_s: object = None) -> None:
        self.taken += 1


class RecordingObserver:
    """A ``RetryAfterObserver`` keeping every value it is told of."""

    def __init__(self) -> None:
        self.values: list[RetryAfterHeard] = []

    def heard(self, heard: RetryAfterHeard) -> None:
        self.values.append(heard)


@pytest.fixture
def turns(monkeypatch: pytest.MonkeyPatch) -> Turns:
    """The machine-wide clock's turn, counted instead of taken."""
    spy = Turns()
    monkeypatch.setattr(mb_clock, "wait_turn", spy)
    return spy


@pytest.fixture
def clock_untouched(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """``mb_clock.hold`` and ``mb_clock.held`` record that they were called; they hold nothing."""
    calls: list[str] = []

    def hold(until: datetime, clock: object = None) -> None:
        calls.append("hold")

    def held(clock: object = None) -> None:
        calls.append("held")

    monkeypatch.setattr(mb_clock, "hold", hold)
    monkeypatch.setattr(mb_clock, "held", held)
    return calls


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    """A retried 5xx doesn't wait out tenacity's backoff here."""
    retry = MusicBrainzApiClient._fetch.retry  # type: ignore[attr-defined]
    monkeypatch.setattr(retry, "wait", wait_none())


def _local(
    server: Server, cache: FakeMusicBrainzCacheRepository | None = None, **kwargs: Any
) -> MusicBrainzApiClient:
    return MusicBrainzApiClient(
        cache if cache is not None else FakeMusicBrainzCacheRepository(),
        ttl_days=TTL_DAYS,
        transport=httpx.MockTransport(server),
        endpoint=local_endpoint(LOCAL),
        **kwargs,
    )


def _website(
    server: Server, cache: FakeMusicBrainzCacheRepository | None = None, **kwargs: Any
) -> MusicBrainzApiClient:
    return MusicBrainzApiClient(
        cache if cache is not None else FakeMusicBrainzCacheRepository(),
        ttl_days=TTL_DAYS,
        transport=httpx.MockTransport(server),
        **kwargs,
    )


def _name_title(client: MusicBrainzApiClient) -> object:
    return client.search_recordings_by_name_title(["queen"], "Bohemian Rhapsody")


def _c18(client: MusicBrainzApiClient) -> object:
    return client.search_recording(ARTIST, "Bohemian Rhapsody")


SEARCHES = [_name_title, _c18]
SEARCH_IDS = ["name_title", "c18"]


# --- The endpoint --------------------------------------------------------------------------------


def test_the_default_endpoint_is_musicbrainz_org() -> None:
    assert MUSICBRAINZ_ORG.base_url == "https://musicbrainz.org/ws/2"
    assert MUSICBRAINZ_ORG.timeout_s == 30.0
    assert MUSICBRAINZ_ORG.paced is True
    assert MUSICBRAINZ_ORG.empty_ttl_days is None
    assert MUSICBRAINZ_ORG.name == "musicbrainz.org"
    assert MusicBrainzApiClient(FakeMusicBrainzCacheRepository()).endpoint is MUSICBRAINZ_ORG


def test_a_local_endpoint_is_unpaced_waits_60_s_and_keeps_empties_7_days() -> None:
    endpoint = local_endpoint(LOCAL + "/")

    assert endpoint == MbEndpoint(
        base_url=LOCAL, timeout_s=60.0, paced=False, empty_ttl_days=7, name="local"
    )


@pytest.mark.parametrize(
    "url", ["http://localhost:5000/ws/2", "http://[::1]:5000/ws/2", "https://127.0.0.1/ws/2"]
)
def test_a_local_endpoint_on_this_machine_is_accepted(url: str) -> None:
    assert local_endpoint(url).paced is False


@pytest.mark.parametrize(
    "url",
    [
        "https://musicbrainz.org/ws/2",
        "http://192.168.1.20:5000/ws/2",
        "http://example.com:5000/ws/2",
        "ftp://127.0.0.1/ws/2",
    ],
)
def test_an_unpaced_endpoint_must_be_on_this_machine(url: str) -> None:
    """Unpaced requests may only go to a service on this PC: never to musicbrainz.org or any
    other server, whatever ``.env`` says."""
    with pytest.raises(ValueError, match="this machine"):
        local_endpoint(url)
    with pytest.raises(ValueError, match="this machine"):
        MbEndpoint(base_url=url, timeout_s=60.0, paced=False, empty_ttl_days=7, name="local")


def test_the_endpoint_is_frozen() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        MUSICBRAINZ_ORG.base_url = LOCAL  # type: ignore[misc]


# --- Where requests go, and the same query ------------------------------------------------------


@pytest.mark.parametrize("search", SEARCHES, ids=SEARCH_IDS)
def test_a_local_search_asks_the_same_query_at_the_local_base(
    search: Callable[[MusicBrainzApiClient], object], turns: Turns
) -> None:
    website, local = Server(), Server()

    search(_website(website))
    search(_local(local))

    [asked_website], [asked_local] = website.requests, local.requests
    assert str(asked_website.url).startswith("https://musicbrainz.org/ws/2/recording/")
    assert str(asked_local.url).startswith(f"{LOCAL}/recording/")
    assert asked_local.url.path == asked_website.url.path
    assert dict(asked_local.url.params) == dict(asked_website.url.params)


def test_a_website_client_still_takes_its_turn(turns: Turns) -> None:
    _name_title(_website(Server()))

    assert turns.taken == 1


# --- No turn, no hold ---------------------------------------------------------------------------


@pytest.mark.parametrize("search", SEARCHES, ids=SEARCH_IDS)
def test_a_local_request_takes_no_turn_on_the_machine_wide_clock(
    search: Callable[[MusicBrainzApiClient], object], turns: Turns
) -> None:
    search(_local(Server()))

    assert turns.taken == 0


def test_a_local_view_takes_no_turn_at_any_cadence(turns: Turns) -> None:
    view = _local(Server()).with_attempts(1, cadence_s=1.1)

    _name_title(view)

    assert turns.taken == 0


@pytest.mark.parametrize("status", [200, 503, 429])
def test_a_local_answers_retry_after_never_holds_the_clock(
    status: int, turns: Turns, clock_untouched: list[str]
) -> None:
    """A local answer never sets the website's hold, never reads it, and its observer is never
    told: ``_heed_retry_after`` touches the clock directly, so a no-op turn alone wouldn't do."""
    observer = RecordingObserver()

    def answer(request: httpx.Request) -> httpx.Response:
        body = FOUND if status == 200 else {"error": "busy"}
        return httpx.Response(status, json=body, headers={"Retry-After": "86400"}, request=request)

    client = _local(Server(answer), observer=observer).with_attempts(1)
    if status == 200:
        _name_title(client)
    else:
        with pytest.raises(httpx.HTTPStatusError):
            _name_title(client)

    assert clock_untouched == []
    assert observer.values == []


def test_a_website_answers_retry_after_still_holds_the_clock(
    turns: Turns, clock_untouched: list[str]
) -> None:
    """The control: the same answer from musicbrainz.org reaches the clock (AUD-R105)."""

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=FOUND, headers={"Retry-After": "5"}, request=request)

    _name_title(_website(Server(answer), observer=RecordingObserver()))

    assert clock_untouched == ["hold"]


def test_the_websites_hold_never_stops_a_local_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    until = datetime.now(UTC) + timedelta(hours=6)

    def held_turn(clock: object = None, cadence_s: object = None) -> None:
        raise MusicBrainzHoldError(until)

    monkeypatch.setattr(mb_clock, "wait_turn", held_turn)
    local = Server()

    result = _local(local).search_recordings_by_name_title(["queen"], "Bohemian Rhapsody")

    assert len(local.requests) == 1
    assert result["count"] == 2
    with pytest.raises(MusicBrainzHoldError):
        _name_title(_website(Server()))


# --- Timeout and counting -----------------------------------------------------------------------


def test_a_local_request_waits_up_to_60_s_and_a_website_one_30_s(turns: Turns) -> None:
    """The first search after a Solr restart can take 20 s or more, and tenacity doesn't retry
    a timeout."""
    website, local = Server(), Server()

    _name_title(_website(website))
    _name_title(_local(local))

    assert local.requests[0].extensions["timeout"]["read"] == 60.0
    assert website.requests[0].extensions["timeout"]["read"] == 30.0


def test_every_local_attempt_is_counted(turns: Turns) -> None:
    script = [503, 503, 200]

    def answer(request: httpx.Request) -> httpx.Response:
        status = script.pop(0)
        return httpx.Response(status, json=FOUND if status == 200 else {}, request=request)

    client = _local(Server(answer))

    _name_title(client)

    assert (client.requests_sent, client.live_fetches, client.cache_hits) == (3, 1, 0)


# --- The same rows ------------------------------------------------------------------------------


def _rows(cache: FakeMusicBrainzCacheRepository) -> list[Any]:
    return [cache.get(key) for key in sorted(cache._data)]  # noqa: SLF001


@pytest.mark.parametrize("search", SEARCHES, ids=SEARCH_IDS)
def test_the_same_answer_lands_as_the_same_row_from_either_endpoint(
    search: Callable[[MusicBrainzApiClient], object], turns: Turns
) -> None:
    website_cache, local_cache = FakeMusicBrainzCacheRepository(), FakeMusicBrainzCacheRepository()

    search(_website(Server(), website_cache))
    search(_local(Server(), local_cache))

    [website_row], [local_row] = _rows(website_cache), _rows(local_cache)
    for field in ("cache_key", "entity_type", "entity_mbid", "response_data"):
        assert getattr(local_row, field) == getattr(website_row, field), field
    assert local_row.expires_at - local_row.cached_at == timedelta(days=TTL_DAYS)
    assert (website_row.source, local_row.source) == ("musicbrainz.org", "local")


def test_a_cache_row_is_the_websites_unless_it_says_otherwise() -> None:
    """Ask 7, Lance: "Add a source column". A row names the endpoint that answered it; every
    row written before the column, and every writer that names none, is the website's."""
    now = datetime.now(UTC)

    row = MusicBrainzCache(
        id=uuid4(),
        cache_key="recording:x",
        entity_type="recording",
        entity_mbid="x",
        response_data={},
        cached_at=now,
        expires_at=now,
    )

    assert row.source == "musicbrainz.org" == MUSICBRAINZ_ORG.name
    assert dataclasses.replace(row, source="local").source == local_endpoint(LOCAL).name


@pytest.mark.parametrize("search", SEARCHES, ids=SEARCH_IDS)
def test_an_empty_local_answer_is_kept_7_days(
    search: Callable[[MusicBrainzApiClient], object], turns: Turns
) -> None:
    """The index can be 1-2 weeks behind the database, so an empty answer is asked again after
    one weekly refresh; a found one is kept as long as any other."""
    cache = FakeMusicBrainzCacheRepository()

    search(_local(Server(EMPTY), cache))

    [row] = _rows(cache)
    assert row.expires_at - row.cached_at == timedelta(days=7)


@pytest.mark.parametrize("search", SEARCHES, ids=SEARCH_IDS)
def test_an_empty_website_answer_keeps_the_clients_ttl(
    search: Callable[[MusicBrainzApiClient], object], turns: Turns
) -> None:
    cache = FakeMusicBrainzCacheRepository()

    search(_website(Server(EMPTY), cache))

    [row] = _rows(cache)
    assert row.expires_at - row.cached_at == timedelta(days=TTL_DAYS)


def test_a_cached_answer_is_read_back_without_a_request(turns: Turns) -> None:
    """The cache-aside read is the same for both endpoints: one key, one row."""
    cache = FakeMusicBrainzCacheRepository()
    _name_title(_website(Server(), cache))
    local = Server()

    client = _local(local, cache)
    _name_title(client)

    assert local.requests == []
    assert (client.cache_hits, client.live_fetches) == (1, 0)
