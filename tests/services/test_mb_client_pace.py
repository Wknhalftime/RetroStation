"""The fill's view of the MusicBrainz client takes its turns at the fill's pace (phase 4.1, D21;
AUD-R093, AUD-R102, AUD-R104).

D21, "Try 1.5 s": the fill asks at most once every 1.5 s on the machine-wide clock, and every
other caller stays at 1.1 s. The fill asks through one view of the client (D10's
``with_attempts``), so the pace rides on that view:

- ``client.with_attempts(1, cadence_s=1.5)`` is one view: its calls stop after one attempt, each
  request waits its turn 1.5 s from the clock's last stamp, and its own ``requests_sent`` counts
  them.
- The client itself, a view taken without a cadence (AUD-R093's, as it was) and any other client
  wait 1.1 s, before the view's turns, after them, and after one that was refused.
- The seam is unchanged: ``WaitTurn`` is a callable of no arguments. A test's no-argument stub,
  given to the client or put in ``mb_clock.wait_turn`` itself (as the scripts' ``no_rate_limit``
  and ``test_gate_fill_pg.py`` do), still works for the view, and reads the view's pace from
  ``mb_clock.pace()``.

The clock is a file of the test's own; the clock module's ``time`` is a fake whose ``time()`` is
the clock file's last stamp, so each turn asks to sleep exactly its cadence, and nothing sleeps.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from tenacity import wait_none

from backend.services import mb_client, mb_clock
from backend.services.mb_client import MusicBrainzApiClient
from tests.fakes.musicbrainz_cache import FakeMusicBrainzCacheRepository

EMPTY = {"count": 0, "recordings": []}


class _Server:
    """MusicBrainz's recording search: each request takes the next status, then answers 200."""

    def __init__(self) -> None:
        self.statuses: list[int] = []
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status = self.statuses.pop(0) if self.statuses else 200
        if status == 200:
            return httpx.Response(200, json=EMPTY, request=request)
        return httpx.Response(status, request=request)


class _AtTheStamp:
    """The clock module's ``time``: now is always the clock file's last stamp, so a turn asks
    to sleep its whole cadence; the sleeps are recorded, not slept."""

    def __init__(self, clock: Path) -> None:
        self.clock = clock
        self.slept: list[float] = []

    def time(self) -> float:
        return self.clock.stat().st_mtime

    def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 6))


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    # The client's own retries (3 tries) don't wait out their 2–30 s backoff here.
    retry = MusicBrainzApiClient._fetch.retry  # type: ignore[attr-defined]
    monkeypatch.setattr(retry, "wait", wait_none())


@pytest.fixture
def server() -> _Server:
    return _Server()


@pytest.fixture
def clock(tmp_path: Path) -> Path:
    path = tmp_path / "retrostation-musicbrainz.clock"
    path.touch()
    return path


@pytest.fixture
def turns(clock: Path, monkeypatch: pytest.MonkeyPatch) -> _AtTheStamp:
    fake = _AtTheStamp(clock)
    monkeypatch.setattr(mb_clock, "time", fake)
    return fake


def _client(server: _Server, wait_turn: Callable[[], None] | None) -> MusicBrainzApiClient:
    return MusicBrainzApiClient(
        FakeMusicBrainzCacheRepository(),
        transport=httpx.MockTransport(server),
        wait_turn=wait_turn,
    )


@pytest.fixture
def client(server: _Server, clock: Path) -> Iterator[MusicBrainzApiClient]:
    """A client on the machine-wide clock's own code, with the test's clock file."""
    with _client(server, functools.partial(mb_clock.wait_turn, clock)) as mb:
        yield mb


def _search(client: MusicBrainzApiClient, title: str) -> None:
    client.search_recordings_by_name_title(["ALPHA"], title)


def test_the_fills_view_waits_its_pace_on_the_machine_wide_clock(
    client: MusicBrainzApiClient, server: _Server, turns: _AtTheStamp
) -> None:
    view = client.with_attempts(1, cadence_s=1.5)

    _search(view, "Song 1")
    _search(view, "Song 2")

    assert turns.slept == [1.5, 1.5]
    assert len(server.requests) == 2
    assert view.requests_sent == 2  # one view: its own counter moves
    assert client.requests_sent == 0


def test_the_fills_view_asks_a_refused_call_once(
    client: MusicBrainzApiClient, server: _Server, turns: _AtTheStamp
) -> None:
    """D10 holds on the paced view: a refused call is one request, at the fill's pace."""
    server.statuses = [503, 503, 503]
    view = client.with_attempts(1, cadence_s=1.5)

    with pytest.raises(httpx.HTTPStatusError):
        _search(view, "Song 1")

    assert len(server.requests) == 1
    assert view.requests_sent == 1
    assert turns.slept == [1.5]


def test_the_client_and_every_other_caller_stay_at_11_s(
    client: MusicBrainzApiClient, server: _Server, turns: _AtTheStamp, clock: Path
) -> None:
    view = client.with_attempts(1, cadence_s=1.5)
    unpaced = client.with_attempts(1)  # AUD-R093's view, as it was

    _search(client, "Song 1")
    _search(view, "Song 2")
    _search(client, "Song 3")
    _search(unpaced, "Song 4")
    with _client(server, functools.partial(mb_clock.wait_turn, clock)) as other:
        _search(other, "Song 5")

    assert turns.slept == [1.1, 1.5, 1.1, 1.1, 1.1]


def test_a_refused_turn_of_the_view_leaves_the_client_at_11_s(
    client: MusicBrainzApiClient, server: _Server, turns: _AtTheStamp
) -> None:
    server.statuses = [503]
    view = client.with_attempts(1, cadence_s=1.5)

    with pytest.raises(httpx.HTTPStatusError):
        _search(view, "Song 1")
    _search(client, "Song 2")

    assert turns.slept == [1.5, 1.1]
    assert mb_clock.pace() == 1.1


def test_a_no_argument_stub_given_to_the_client_still_works(server: _Server) -> None:
    """The seam: a test's ``wait_turn=lambda: ...`` is called with no arguments, the view's
    pace readable from ``mb_clock.pace()`` while it runs."""
    seen: list[float] = []
    with _client(server, lambda: seen.append(mb_clock.pace())) as stubbed:
        _search(stubbed.with_attempts(1, cadence_s=1.5), "Song 1")
        _search(stubbed, "Song 2")

    assert seen == [1.5, 1.1]
    assert len(server.requests) == 2


def test_a_no_argument_stub_of_the_clock_itself_still_works(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As ``tests/scripts/conftest.py``'s ``no_rate_limit`` and ``test_gate_fill_pg.py`` stub it:
    ``mb_clock.wait_turn`` replaced before the client is built."""
    seen: list[float] = []
    monkeypatch.setattr(mb_clock, "wait_turn", lambda: seen.append(mb_clock.pace()))

    with _client(server, None) as production:
        _search(production.with_attempts(1, cadence_s=1.5), "Song 1")
        _search(production, "Song 2")

    assert seen == [1.5, 1.1]


def test_the_seam_is_a_callable_of_no_arguments() -> None:
    assert mb_client.WaitTurn.__value__ == Callable[[], None]
