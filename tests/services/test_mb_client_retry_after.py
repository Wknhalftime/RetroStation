"""The MusicBrainz client obeys Retry-After, whatever it says (AUD-R105; AUD-R102, AUD-R104).

Lance, 2026-12-07: "So please do whatever is recommended by the API, and if it says wait a day
or 30 seconds or whatever, I want to obey that. So make sure that's in our client."

- **Every answer is read.** When an answer carries Retry-After, whatever its status, the client
  records a hold on the machine-wide clock (``mb_clock.hold``) until the time it asks for, from
  the time the answer came back. No request by any caller on the machine, this client or a new
  one, goes out before that time.
- **The longer wait wins, never the shorter.** Our own minimums stand: the clock's 1.1 s
  cadence, the fill's pace, and tenacity's 2 s between tries. Retry-After 1 changes none of
  them.
- **Up to the limit a call waits; past it, it stops.** A hold with no more than
  ``mb_clock.HOLD_LIMIT_S`` (110 s) left is waited out and the call goes on, its retries
  included. A 429 or 5xx whose hold has more left raises ``MusicBrainzHoldError`` with the time
  at once: no second try, no backoff. A call met by such a hold makes no request at all. A 200
  that asks for a long hold is answered; the hold stops the next call.
- **A delay past the calendar's end** (all digits, just huge) is obeyed, not dropped: the hold
  is the calendar's last second, 9999-12-31 23:59:59 UTC, and the call stops naming it.
- **An unreadable value holds nothing** and is reported as unreadable.
- **The observer:** every Retry-After heard is reported once to the client's observer
  (``RetryAfterHeard``: status, value, the time asked for, the hold now in force), the default
  being ``LOGGED_RETRY_AFTER``; a ``with_attempts`` view reports to its client's observer.
- ``lookup_recordings`` swallows httpx's errors per MBID, never a hold.

The client uses the machine-wide clock's own code with a clock file of the test's own
(``tests/conftest.py``). The clock module's ``time`` is a fake that moves on as it sleeps;
tenacity's sleep moves the same time, recorded apart. The server notes when each request came.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from structlog.testing import capture_logs

from backend.domain.system import MusicBrainzHoldError
from backend.services import mb_clock
from backend.services.mb_client import MusicBrainzApiClient
from backend.services.mb_retry_after import RetryAfterHeard
from tests.fakes.musicbrainz_cache import FakeMusicBrainzCacheRepository

EPOCH = datetime(2026, 12, 8, 14, 0, tzinfo=UTC)
T0 = EPOCH.timestamp()
LAST_SECOND = datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)
EMPTY = {"count": 0, "recordings": []}
MBID = "5b11f4ce-a62d-471e-81fc-a69a8278c7da"


@dataclass
class FakeTime:
    """The clock module's ``time``, and tenacity's sleep: each sleep moves now on."""

    now: float = T0
    slept: list[float] = field(default_factory=list)  # the clock's
    backoffs: list[float] = field(default_factory=list)  # tenacity's

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 6))
        self.now += seconds

    def backoff(self, seconds: float) -> None:
        self.backoffs.append(round(seconds, 6))
        self.now += seconds


@dataclass
class Server:
    """MusicBrainz: each request takes the next answer (status, Retry-After or None), then 200."""

    time: FakeTime
    answers: list[tuple[int, str | None]] = field(default_factory=list)
    at: list[float] = field(default_factory=list)  # each request's time, from T0
    latency: float = 0.0  # seconds from a request to its answer

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.at.append(round(self.time.now - T0, 6))
        self.time.now += self.latency
        status, retry_after = self.answers.pop(0) if self.answers else (200, None)
        headers = {} if retry_after is None else {"Retry-After": retry_after}
        if status == 200:
            return httpx.Response(200, json=EMPTY, headers=headers, request=request)
        return httpx.Response(status, headers=headers, request=request)


@dataclass
class Heard:
    events: list[RetryAfterHeard] = field(default_factory=list)

    def heard(self, event: RetryAfterHeard) -> None:
        self.events.append(event)


@pytest.fixture
def fake_time(monkeypatch: pytest.MonkeyPatch) -> FakeTime:
    fake = FakeTime()
    monkeypatch.setattr(mb_clock, "time", fake)
    retry = MusicBrainzApiClient._fetch.retry  # type: ignore[attr-defined]
    monkeypatch.setattr(retry, "sleep", fake.backoff)
    return fake


@pytest.fixture
def server(fake_time: FakeTime) -> Server:
    return Server(fake_time)


@pytest.fixture
def heard() -> Heard:
    return Heard()


type Handler = Callable[[httpx.Request], httpx.Response]


def new_client(server: Handler, heard: Heard | None = None) -> MusicBrainzApiClient:
    """A client as production builds one (the machine-wide clock), on the test's transport."""
    if heard is None:
        return MusicBrainzApiClient(
            FakeMusicBrainzCacheRepository(), transport=httpx.MockTransport(server)
        )
    return MusicBrainzApiClient(
        FakeMusicBrainzCacheRepository(), transport=httpx.MockTransport(server), observer=heard
    )


@pytest.fixture
def client(server: Server, heard: Heard) -> Iterator[MusicBrainzApiClient]:
    with new_client(server, heard) as mb:
        yield mb


def search(client: MusicBrainzApiClient, title: str = "Song") -> None:
    client.search_recordings_by_name_title(["ALPHA"], title)


def at(seconds: float) -> datetime:
    return EPOCH + timedelta(seconds=seconds)


# --- the hold, on every caller ------------------------------------------------------------------


def test_a_503_asking_30_s_holds_the_retry_until_then(
    client: MusicBrainzApiClient, server: Server, fake_time: FakeTime
) -> None:
    server.answers = [(503, "30")]

    search(client)

    assert server.at == [0.0, 30.0]
    assert fake_time.backoffs == [2.0]  # tenacity's own wait, then the hold's remaining 28 s
    assert client.requests_sent == 2


def test_the_hold_is_recorded_on_the_machine_wide_clock(
    client: MusicBrainzApiClient, server: Server
) -> None:
    server.answers = [(503, "30")]

    with pytest.raises(httpx.HTTPStatusError):
        search(client.with_attempts(1))

    assert mb_clock.held() == mb_clock.Hold(until=at(30), left_s=30.0)


def test_the_hold_holds_a_new_client_too(
    client: MusicBrainzApiClient, server: Server, heard: Heard
) -> None:
    server.answers = [(503, "30")]
    with pytest.raises(httpx.HTTPStatusError):
        search(client.with_attempts(1))

    with new_client(server, heard) as other:
        search(other, "Another")

    assert server.at == [0.0, 30.0]


def test_the_hold_is_counted_from_when_the_answer_came_back(
    client: MusicBrainzApiClient, server: Server
) -> None:
    """A slow answer: sent at 0, back at 0.5 s; Retry-After 30 is until 30.5 s, so 31 s."""
    server.latency = 0.5
    server.answers = [(503, "30")]

    with pytest.raises(httpx.HTTPStatusError):
        search(client.with_attempts(1))

    assert mb_clock.held() == mb_clock.Hold(until=at(31), left_s=pytest.approx(30.5))


def test_an_http_date_is_obeyed(client: MusicBrainzApiClient, server: Server) -> None:
    server.answers = [(503, "Tue, 08 Dec 2026 14:01:00 GMT")]

    search(client)

    assert server.at == [0.0, 60.0]


def test_a_200s_retry_after_is_obeyed_too(client: MusicBrainzApiClient, server: Server) -> None:
    server.answers = [(200, "30")]

    search(client, "One")
    search(client, "Two")

    assert server.at == [0.0, 30.0]


@pytest.mark.parametrize("status", [429, 503, 500])
def test_under_the_limit_the_call_waits_and_goes_on(
    client: MusicBrainzApiClient, server: Server, status: int
) -> None:
    server.answers = [(status, "110")]

    search(client)

    assert server.at == [0.0, 110.0]


@pytest.mark.parametrize("status", [429, 503, 500])
def test_over_the_limit_the_call_stops_at_once_naming_the_time(
    client: MusicBrainzApiClient, server: Server, fake_time: FakeTime, status: int
) -> None:
    server.answers = [(status, "111")]

    with pytest.raises(MusicBrainzHoldError) as raised:
        search(client)

    assert raised.value.until == at(111)
    assert str(raised.value) == "MusicBrainz asked us to wait until 2026-12-08 14:01:51 UTC"
    assert server.at == [0.0]  # no second try
    assert fake_time.backoffs == []  # and no backoff
    assert client.requests_sent == 1


def test_a_day_is_obeyed(client: MusicBrainzApiClient, server: Server) -> None:
    server.answers = [(503, "86400")]

    with pytest.raises(MusicBrainzHoldError) as raised:
        search(client)

    assert raised.value.until == at(86_400)
    held = mb_clock.held()
    assert held is not None and held.until == at(86_400)


def test_a_delay_past_the_calendars_end_stops_us_calling(
    client: MusicBrainzApiClient, server: Server, fake_time: FakeTime, heard: Heard
) -> None:
    """A valid delay (RFC 9110), just huge: we can't wait past the calendar, so we wait to its
    last second, rather than read it as unreadable and call on."""
    value = "99999999999999999999"
    server.answers = [(503, value)]

    with pytest.raises(MusicBrainzHoldError) as raised:
        search(client)

    assert str(raised.value) == "MusicBrainz asked us to wait until 9999-12-31 23:59:59 UTC"
    assert server.at == [0.0]
    assert fake_time.backoffs == []
    held = mb_clock.held()
    assert held is not None and held.until == LAST_SECOND
    assert heard.events == [
        RetryAfterHeard(status=503, value=value, asked=LAST_SECOND, held_until=LAST_SECOND)
    ]


def test_a_hold_in_force_stops_a_call_before_any_request(
    client: MusicBrainzApiClient, server: Server, fake_time: FakeTime
) -> None:
    mb_clock.hold(at(3_600))

    with pytest.raises(MusicBrainzHoldError) as raised:
        search(client)

    assert raised.value.until == at(3_600)
    assert server.at == []
    assert client.requests_sent == 0
    assert fake_time.slept == []


def test_a_200_asking_a_long_hold_is_answered_and_stops_the_next_call(
    client: MusicBrainzApiClient, server: Server
) -> None:
    server.answers = [(200, "86400")]

    search(client, "One")
    with pytest.raises(MusicBrainzHoldError):
        search(client, "Two")

    assert server.at == [0.0]


def test_a_hold_in_force_stops_the_fills_view_too(
    client: MusicBrainzApiClient, server: Server
) -> None:
    mb_clock.hold(at(3_600))

    with pytest.raises(MusicBrainzHoldError):
        search(client.with_attempts(1, cadence_s=1.1))

    assert server.at == []


def test_once_the_time_has_passed_calls_go_on(
    client: MusicBrainzApiClient, server: Server, fake_time: FakeTime
) -> None:
    mb_clock.hold(at(3_600))
    fake_time.now = T0 + 3_600

    search(client)

    assert server.at == [3_600.0]


def test_an_unreadable_value_holds_nothing(
    client: MusicBrainzApiClient, server: Server, heard: Heard
) -> None:
    server.answers = [(503, "soon")]

    search(client)

    assert server.at == [0.0, 2.0]  # tenacity's 2 s, no more
    assert mb_clock.held() is None
    assert heard.events == [RetryAfterHeard(status=503, value="soon", asked=None, held_until=None)]


# --- our minimums stand -------------------------------------------------------------------------


def test_retry_after_1_leaves_tenacitys_2_s_then_2_s_standing(
    client: MusicBrainzApiClient, server: Server, fake_time: FakeTime
) -> None:
    """Retry-After 1, the only value 4.2's runs 3-5 saw: the three tries still go 2 s apart."""
    server.answers = [(503, "1"), (503, "1")]

    search(client)

    assert fake_time.backoffs == [2.0, 2.0]
    assert server.at == [0.0, 2.0, 4.0]


def test_retry_after_1_leaves_the_11_s_cadence_standing(
    client: MusicBrainzApiClient, server: Server
) -> None:
    server.answers = [(200, "1")]

    search(client, "One")
    search(client, "Two")

    assert server.at == [0.0, pytest.approx(1.1)]


def test_retry_after_0_changes_nothing(client: MusicBrainzApiClient, server: Server) -> None:
    """As MusicBrainz's own 503s have been seen to say (the recorded cassette)."""
    server.answers = [(503, "0")]

    search(client)

    assert server.at == [0.0, 2.0]
    assert mb_clock.held() is None


def test_a_fill_pace_longer_than_the_hold_stands(
    client: MusicBrainzApiClient, server: Server
) -> None:
    server.answers = [(200, "1")]
    view = client.with_attempts(1, cadence_s=2.5)

    search(view, "One")
    search(view, "Two")

    assert server.at == [0.0, pytest.approx(2.5)]


# --- what is heard ------------------------------------------------------------------------------


def test_each_retry_after_heard_is_reported_once(
    client: MusicBrainzApiClient, server: Server, heard: Heard
) -> None:
    server.answers = [(503, "30"), (200, None)]

    search(client)

    assert heard.events == [
        RetryAfterHeard(status=503, value="30", asked=at(30), held_until=at(30))
    ]


def test_a_shorter_ask_reports_the_longer_hold_in_force(server: Server, heard: Heard) -> None:
    """Another process records a hold to 300 s while this request is out; this answer asks
    for 5 s. The hold stays at 300 s, and the report says both."""

    def another_process_holds_longer(request: httpx.Request) -> httpx.Response:
        mb_clock.hold(at(300))
        return server(request)

    server.answers = [(200, "5")]
    with new_client(another_process_holds_longer, heard) as mb:
        search(mb)

    assert heard.events == [RetryAfterHeard(status=200, value="5", asked=at(5), held_until=at(300))]
    held = mb_clock.held()
    assert held is not None and held.until == at(300)


def test_no_header_reports_nothing(
    client: MusicBrainzApiClient, server: Server, heard: Heard
) -> None:
    server.answers = [(503, None)]

    search(client)

    assert heard.events == []


def test_a_view_reports_to_its_clients_observer(
    client: MusicBrainzApiClient, server: Server, heard: Heard
) -> None:
    server.answers = [(503, "30")]

    with pytest.raises(httpx.HTTPStatusError):
        search(client.with_attempts(1, cadence_s=1.1))

    assert [e.value for e in heard.events] == ["30"]


def test_the_default_observer_logs_what_was_heard(server: Server) -> None:
    server.answers = [(503, "30")]

    with capture_logs() as logs, new_client(server) as production:
        search(production)

    heard = [e for e in logs if e["event"] == "mb_retry_after"]
    assert [(e["status"], e["value"], e["held_until"]) for e in heard] == [
        (503, "30", "2026-12-08T14:00:30+00:00")
    ]


# --- the batch lookups don't swallow a hold -----------------------------------------------------


def test_lookup_recordings_lets_a_hold_through(
    client: MusicBrainzApiClient, server: Server
) -> None:
    mb_clock.hold(at(3_600))

    with pytest.raises(MusicBrainzHoldError):
        client.lookup_recordings([MBID])

    assert server.at == []
