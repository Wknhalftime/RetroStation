"""The run-7 driver's local search (``scripts/gate_fill.py --local-search``, AUD-R108), with no
database. ``test_gate_fill_local_pg.py`` is its half through the fill's real tasks.

Lance, 2026-12-14: "Ok go ahead and set up a local db search option but allow the old APi code
to stay. If there is a pythonic way to do that please do it".

- **L1, the guard (D25 kept):** a local run's guard lets through ``LOCAL_LIVE_KINDS``, the local
  service's name and title search (``local_name_title``) and the website's alias search; it
  refuses a website name search, so the run proves that none went out, and anything else on the
  local service (its alias search, C18's search, another port or path, a POST, an extra
  parameter). The requests checked are the ones the real clients build. With no local base, a
  request to this machine is refused, as today. The flag and the field are off by default.
- **L2, outcomes kept apart:** a local request's outcome is a ``LocalOutcome`` (when, status or
  exception, seconds) in ``guard.local_outcomes``; ``guard.outcomes`` and the ``--outcomes``
  file hold the website's requests only, so every existing line reads as today. A local request
  never moves the website's ``waited``. What the transport raised reaches the caller unchanged.
- **L3, the local line:** ``local searches: N (answered A, failed F), slowest S s``, printed at
  hand-over for a local run only.
- **L4, the command line:** ``--local-search`` goes with ``--live`` only, and is refused without
  ``MB_LOCAL_SEARCH_URL`` before any connection.
- **L5, a local outage stops the drive:** ``LocalSearchUnavailableError`` ends it with
  ``stopped: …``, beside ``MusicBrainzRefusingError``.
"""

from __future__ import annotations

import io
import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from types import ModuleType
from typing import Any

import httpx
import psycopg
import pytest

from backend.config import get_settings
from backend.domain.system import LocalSearchUnavailableError
from backend.services import mb_clock
from backend.services.cache_fill_constants import FILL_LIMITS
from backend.services.mb_client import MusicBrainzApiClient
from backend.services.mb_endpoint import local_endpoint
from backend.services.mb_local_search import NoCache
from tests.scripts.gate_world import load_tool

LOCAL = "http://127.0.0.1:5000/ws/2"
API = "https://musicbrainz.org/ws/2"
MBID_A = "0000000a-0000-4000-8000-000000000000"
BENCH = "host=localhost dbname=retrostation_bench_gate_unit user=retrostation"  # never reached
LIVE = ["--dsn", BENCH, "--live", "--payoff", "1", "--tail", "1"]
EMPTY = {"count": 0, "recordings": []}
T0 = datetime(2026, 12, 14, 10, tzinfo=UTC)
AT = T0.isoformat()


@pytest.fixture
def gate_fill() -> ModuleType:
    return load_tool("gate_fill")


@pytest.fixture
def search_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("MB_LOCAL_SEARCH_URL", LOCAL)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def no_search_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("MB_LOCAL_SEARCH_URL", "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def no_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    """No hold on this machine's clock file, whatever the real one says."""
    monkeypatch.setattr(mb_clock, "held", lambda *_args, **_kwargs: None)


@pytest.fixture
def no_connection(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Any connection the driver opens is recorded and refused."""
    opened: list[str] = []

    def refused(*_args: Any, **_kwargs: Any) -> Any:
        opened.append("connect")
        raise AssertionError("the driver connected")

    monkeypatch.setattr(psycopg, "connect", refused)
    return opened


# --- requests as the real clients build them ----------------------------------------------------


def captured(ask: Callable[[MusicBrainzApiClient], object], *, local: bool) -> httpx.Request:
    """The one request *ask* makes through a real client, at the local service or the website,
    answered with an empty result; nothing cached."""
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if request.url.path.rstrip("/").endswith("/artist"):
            return httpx.Response(200, json={"count": 0, "artists": []})
        return httpx.Response(200, json=EMPTY)

    kwargs: dict[str, Any] = {"endpoint": local_endpoint(LOCAL)} if local else {}
    client = MusicBrainzApiClient(
        NoCache(), transport=httpx.MockTransport(answer), wait_turn=lambda: None, **kwargs
    )
    with client:
        ask(client)
    [request] = sent
    return request


def name_title(client: MusicBrainzApiClient) -> object:
    return client.search_recordings_by_name_title(["HEART"], "Barracuda")


def aliases(client: MusicBrainzApiClient) -> object:
    return client.search_artist_aliases_by_mbids([MBID_A])


def c18(client: MusicBrainzApiClient) -> object:
    return client.search_recording(MBID_A, "Smooth")


def local_guard(gate_fill: ModuleType, **given: Any) -> Any:
    return gate_fill.RequestGuard(gate_fill.LOCAL_LIVE_KINDS, local=LOCAL, **given)


# --- L1: the guard ------------------------------------------------------------------------------


def test_a_local_runs_kinds_are_the_local_name_search_and_the_website_alias_search(
    gate_fill: ModuleType,
) -> None:
    assert frozenset({"local_name_title", "aliases"}) == gate_fill.LOCAL_LIVE_KINDS
    assert frozenset({"name_title", "aliases"}) == gate_fill.LIVE_KINDS  # today's, unchanged


def test_the_flag_and_the_field_are_off_by_default(gate_fill: ModuleType) -> None:
    args = gate_fill._parser().parse_args(["--dsn", BENCH, "--live"])

    assert args.local_search is False
    assert gate_fill.RequestGuard(gate_fill.LIVE_KINDS).local is None


def test_a_local_guard_lets_the_local_name_search_through(gate_fill: ModuleType) -> None:
    guard = local_guard(gate_fill)

    kind = guard.check(captured(name_title, local=True))

    assert kind == "local_name_title"
    assert dict(guard.passed) == {"local_name_title": 1}


def test_a_title_only_local_search_is_let_through_too(gate_fill: ModuleType) -> None:
    """A name with no searchable words is searched by its title alone (E5)."""
    request = captured(lambda c: c.search_recordings_by_name_title([], "Barracuda"), local=True)

    assert local_guard(gate_fill).check(request) == "local_name_title"


def test_a_local_guard_lets_the_website_alias_search_through(gate_fill: ModuleType) -> None:
    guard = local_guard(gate_fill)

    assert guard.check(captured(aliases, local=False)) == "aliases"
    assert dict(guard.passed) == {"aliases": 1}


def test_a_local_guard_refuses_a_website_name_search(gate_fill: ModuleType) -> None:
    """So a local run proves that no name search went to musicbrainz.org."""
    guard = local_guard(gate_fill)

    with pytest.raises(gate_fill.OtherRequestError):
        guard.check(captured(name_title, local=False))
    assert dict(guard.passed) == {}


def _built(method: str, url: str, **params: str) -> httpx.Request:
    query = {"query": 'artist:(HEART) AND recording:"Barracuda"', "fmt": "json", "limit": "25"}
    return httpx.Request(method, url, params={**query, **params})


REFUSED_LOCALLY: list[Any] = [
    pytest.param(lambda: captured(aliases, local=True), id="local-aliases"),
    pytest.param(lambda: captured(c18, local=True), id="local-c18"),
    pytest.param(lambda: _built("GET", "http://127.0.0.1:5001/ws/2/recording/"), id="another-port"),
    pytest.param(
        lambda: _built("GET", "http://127.0.0.1:5000/other/recording/"), id="another-path"
    ),
    pytest.param(
        lambda: _built("GET", "https://127.0.0.1:5000/ws/2/recording/"), id="another-scheme"
    ),
    pytest.param(lambda: _built("POST", f"{LOCAL}/recording/"), id="post"),
    pytest.param(lambda: _built("GET", f"{LOCAL}/recording/", inc="isrcs"), id="extra-param"),
    pytest.param(lambda: _built("GET", f"{LOCAL}/release/"), id="release"),
]


@pytest.mark.parametrize("build", REFUSED_LOCALLY)
def test_a_local_guard_refuses_anything_else_on_the_local_service(
    gate_fill: ModuleType, build: Callable[[], httpx.Request]
) -> None:
    guard = local_guard(gate_fill)

    with pytest.raises(gate_fill.OtherRequestError):
        guard.check(build())
    assert dict(guard.passed) == {}


def test_without_a_local_base_a_request_to_this_machine_is_refused(gate_fill: ModuleType) -> None:
    """Today's guard: a website run never lets a local request out."""
    guard = gate_fill.RequestGuard(gate_fill.LIVE_KINDS)

    with pytest.raises(gate_fill.OtherRequestError):
        guard.check(captured(name_title, local=True))


# --- L2: outcomes kept apart --------------------------------------------------------------------


class Network:
    """The network behind the transport: each request's answer by host, with a steady clock
    that the answer moves on by *seconds*."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 0.0
        self.seconds: dict[str, float] = {"127.0.0.1": 4.0, "musicbrainz.org": 1.0}
        self.fail: dict[str, BaseException] = {}
        self.reached: list[str] = []
        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", self._handle)

    def _handle(self, _transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        self.reached.append(host)
        self.now += self.seconds[host]
        if host in self.fail:
            raise self.fail[host]
        if request.url.path.rstrip("/").endswith("/artist"):
            return httpx.Response(200, json={"count": 0, "artists": []})
        return httpx.Response(200, json=EMPTY)

    def clock(self) -> float:
        return self.now


def send(request: httpx.Request) -> httpx.Response:
    """*request* through a plain client, as the fill's client sends one."""
    with httpx.Client(follow_redirects=True) as client:
        return client.send(request)


def watched(gate_fill: ModuleType, network: Network, **given: Any) -> Any:
    return local_guard(gate_fill, now=lambda: T0, clock=network.clock, **given)


def test_local_requests_are_kept_apart_from_the_websites(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = Network(monkeypatch)
    local, website = captured(name_title, local=True), captured(aliases, local=False)
    guard = watched(gate_fill, network)

    with guard.installed():
        for request in (local, website, local):
            assert send(request).status_code == 200

    assert network.reached == ["127.0.0.1", "musicbrainz.org", "127.0.0.1"]
    assert [outcome.kind for outcome in guard.outcomes] == ["aliases"]
    assert [(o.status, o.error, o.seconds) for o in guard.local_outcomes] == [
        (200, None, 4.0),
        (200, None, 4.0),
    ]
    assert dict(guard.passed) == {"local_name_title": 2, "aliases": 1}


def test_a_local_failure_is_kept_and_reaches_the_caller_unchanged(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = Network(monkeypatch)
    refused = httpx.ConnectError("[WinError 10061] connection refused")
    network.fail["127.0.0.1"] = refused
    guard = watched(gate_fill, network)

    with guard.installed(), pytest.raises(httpx.ConnectError) as raised:
        send(captured(name_title, local=True))

    assert raised.value is refused
    [kept] = guard.local_outcomes
    assert (kept.status, kept.error) == (None, "ConnectError")
    assert guard.outcomes == []


def test_a_local_request_never_moves_the_websites_wait(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``waited`` is the gap musicbrainz.org saw since its last request ended (4.2 D30)."""
    network = Network(monkeypatch)
    local, website = captured(name_title, local=True), captured(aliases, local=False)
    guard = watched(gate_fill, network)

    with guard.installed():
        send(website)  # 0 -> 1
        network.now += 1.0
        send(local)  # 2 -> 6
        network.now += 1.0
        send(website)  # 7 -> 8

    assert [outcome.waited for outcome in guard.outcomes] == [None, 6.0]


def test_the_outcomes_file_holds_the_websites_requests_only(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = Network(monkeypatch)
    log = io.StringIO()
    guard = watched(gate_fill, network, log=log)

    with guard.installed():
        send(captured(name_title, local=True))
        send(captured(aliases, local=False))

    lines = [json.loads(line) for line in log.getvalue().splitlines()]
    assert [line["kind"] for line in lines] == ["aliases"]


# --- L3: the local line -------------------------------------------------------------------------


def test_the_local_line_counts_answers_and_failures_and_names_the_slowest(
    gate_fill: ModuleType,
) -> None:
    kept = [
        gate_fill.LocalOutcome(at=AT, status=200, error=None, seconds=0.07),
        gate_fill.LocalOutcome(at=AT, status=200, error=None, seconds=21.46),  # after a restart
        gate_fill.LocalOutcome(at=AT, status=503, error=None, seconds=1.0),
        gate_fill.LocalOutcome(at=AT, status=None, error="ReadTimeout", seconds=60.02),
    ]

    line = gate_fill.local_line(kept)

    assert line == "local searches: 4 (answered 2, failed 2), slowest 60.0 s"


def test_the_local_line_with_no_local_request(gate_fill: ModuleType) -> None:
    assert gate_fill.local_line([]) == "local searches: none"


def _handed_over(gate_fill: ModuleType, guard: Any, capsys: pytest.CaptureFixture[str]) -> str:
    gate_fill._hand_over(guard, gate_fill._Capture(), None, gate_fill.Alternations(), live=True)
    return capsys.readouterr().out


def test_a_local_runs_hand_over_prints_the_local_line(
    gate_fill: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    guard = local_guard(gate_fill)
    guard.local_outcomes.append(gate_fill.LocalOutcome(at=AT, status=200, error=None, seconds=1))

    out = _handed_over(gate_fill, guard, capsys)

    assert "local searches: 1 (answered 1, failed 0), slowest 1.0 s" in out.splitlines()


def test_a_website_runs_hand_over_prints_no_local_line(
    gate_fill: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _handed_over(gate_fill, gate_fill.RequestGuard(gate_fill.LIVE_KINDS), capsys)

    assert "local searches" not in out


# --- L4: the command line -----------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["--smoke", "--report"])
def test_local_search_goes_with_a_live_run_only(
    gate_fill: ModuleType, search_url: None, no_connection: list[str], mode: str
) -> None:
    with pytest.raises(SystemExit) as refused:
        gate_fill.main(["--dsn", BENCH, mode, "--local-search"])

    assert "--local-search" in str(refused.value)
    assert "--live only" in str(refused.value)
    assert no_connection == []


def test_a_local_run_is_refused_without_the_search_url_before_any_connection(
    gate_fill: ModuleType, no_search_url: None, no_hold: None, no_connection: list[str]
) -> None:
    with pytest.raises(SystemExit) as refused:
        gate_fill.main([*LIVE, "--local-search"])

    assert "MB_LOCAL_SEARCH_URL" in str(refused.value)
    assert no_connection == []


def test_a_non_bench_database_is_still_refused_first(
    gate_fill: ModuleType, no_search_url: None, no_connection: list[str]
) -> None:
    """S10: the bench check runs before anything else, the local flag's checks included."""
    not_bench = "host=localhost dbname=retrostation_gate_decoy_missing user=retrostation"

    with pytest.raises(SystemExit) as refused:
        gate_fill.main(["--dsn", not_bench, "--smoke", "--local-search"])

    assert "non-bench" in str(refused.value)
    assert no_connection == []


# --- L5: a local outage stops the drive ---------------------------------------------------------


def test_a_local_outage_stops_the_drive_with_its_message(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.tasks import cache_fill_tasks

    message = f"local search at {LOCAL} failed (name_title): ConnectError"

    def down(*_args: Any, **_kwargs: Any) -> None:
        raise LocalSearchUnavailableError(message)

    monkeypatch.setattr(cache_fill_tasks.mb_cache_fill_task, "call_local", down)
    limits = gate_fill.fill_limits(FILL_LIMITS, payoff=1, tail=1)

    stopped = gate_fill._drive(
        limits,
        local_guard(gate_fill),
        gate_fill.ZEROED,
        gate_fill._Capture(),
        gate_fill.Alternations(),
    )

    assert stopped == f"stopped: {message}"
