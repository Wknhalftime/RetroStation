"""The fill driver's outcome records (``scripts/gate_fill.py``): why each request it let out ended
as it did, with no database. ``test_gate_fill_outcomes_pg.py`` is its half through a live run.

The fill counts a call FAILED for a 429 or 5xx, a timeout, a network error or a dropped connection
alike, so the driver's guard records each request's own outcome. The network here is a stand-in
behind ``httpx.HTTPTransport``, answering with streamed bodies as a real connection does, and each
request goes through a real ``httpx.Client`` with the guard installed.

- **R1:** each request the guard lets through gets one record: when it went out (UTC), its kind,
  and its status code, or the class and first 200 characters of what the transport raised. The
  exception reaches the caller unchanged (the same object), and the caller reads the response as
  it would with no guard. A body that fails partway counts under its exception, its status kept.
  A refused request gets no record.
- **R2:** a non-2xx record also holds the Retry-After header (or None) and the body's first 200
  characters, as text.
- **R3:** the outcomes counted by status code and exception class, and the Retry-After values.
- **R4:** ``--outcomes`` goes with a live run only, and a file that exists is refused before any
  connection or request. Records are JSON Lines, each written as its request ends; a record
  holds its twelve fields and nothing else (no DSN). The eighth, ``pace``, is the pace its batch
  took its turns at (4.2 D27); the ninth, ``attempts``, its batch's tries a call (4.2 D28); the
  tenth, ``agent``, the tag the request went out with (4.2 D29); the eleventh, ``wait``, its
  batch's wait rule, and the twelfth, ``waited``, the seconds since the request before it the
  guard let through ended (4.2 D30); each None when not given. The guard's steady clock stands
  still here, so every wait after the first request is 0 s.
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import psycopg
import pytest

from tests.scripts.gate_world import load_tool

API = "https://musicbrainz.org/ws/2"
MBID_A = "0000000a-0000-4000-8000-000000000000"
MBID_B = "0000000b-0000-4000-8000-000000000000"
NAME_TITLE = {"query": 'artist:(HEART) AND recording:"Barracuda"', "fmt": "json", "limit": "100"}
ALIASES = {"query": f"arid:({MBID_A})", "fmt": "json", "limit": "100"}
T0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
FIELDS = [
    "at",
    "kind",
    "status",
    "error",
    "message",
    "retry_after",
    "body",
    "pace",
    "attempts",
    "agent",
    "wait",
    "waited",
]
BENCH = "host=localhost dbname=retrostation_bench_gate_unit user=retrostation"  # never reached
LIVE = ["--dsn", BENCH, "--live", "--payoff", "1", "--tail", "1"]
LONG = "x" * 150 + "é" * 100  # 250 characters: a record keeps the first 200


@pytest.fixture
def gate_fill() -> ModuleType:
    return load_tool("gate_fill")


class Chunks(httpx.SyncByteStream):
    """A body as a connection gives it, chunk by chunk, with *drop* raised after the chunks when
    given; whether the stream was closed is kept."""

    def __init__(self, *chunks: bytes, drop: BaseException | None = None) -> None:
        self.chunks = chunks
        self.drop = drop
        self.closed = False

    def __iter__(self) -> Iterator[bytes]:
        yield from self.chunks
        if self.drop is not None:
            raise self.drop

    def close(self) -> None:
        self.closed = True


type Answer = Callable[[httpx.Request], httpx.Response]


def network(monkeypatch: pytest.MonkeyPatch, *answers: Answer) -> list[httpx.Request]:
    """The network: each request gets the next answer. Returns the requests that reached it."""
    reached: list[httpx.Request] = []
    left = list(answers)

    def handle(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        reached.append(request)
        return left.pop(0)(request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    return reached


def answer(status: int, *chunks: bytes, headers: dict[str, str] | None = None) -> Answer:
    """A streamed answer, as the transport gives one: no request on it and its body unread."""
    return lambda _request: httpx.Response(status, headers=headers or {}, stream=Chunks(*chunks))


def raising(exc: BaseException) -> Answer:
    def handle(_request: httpx.Request) -> httpx.Response:
        raise exc

    return handle


def clock(*times: datetime) -> Callable[[], datetime]:
    left = list(times)
    return lambda: left.pop(0)


def guard(gate_fill: ModuleType, **given: Any) -> Any:
    given.setdefault("now", clock(T0, T0 + timedelta(seconds=1), T0 + timedelta(seconds=2)))
    given.setdefault("clock", lambda: 0.0)  # the steady clock stands still
    return gate_fill.RequestGuard(gate_fill.LIVE_KINDS, **given)


def search(params: dict[str, str] = NAME_TITLE, path: str = "recording/") -> httpx.Response:
    """A search as the fill's client sends one: a plain GET, redirects followed."""
    with httpx.Client(follow_redirects=True) as client:
        return client.get(f"{API}/{path}", params=params)


def records(found: Any) -> list[dict[str, Any]]:
    return [outcome.record() for outcome in found.outcomes]


def record(at: datetime = T0, kind: str = "name_title", **fields: Any) -> dict[str, Any]:
    return {**dict.fromkeys(FIELDS), "at": at.isoformat(), "kind": kind, **fields}


# --- R1: one record a request -------------------------------------------------------------------


def test_a_200_is_recorded_with_its_time_kind_and_status(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = json.dumps({"count": 0, "recordings": []}).encode()
    network(monkeypatch, answer(200, body, headers={"Content-Type": "application/json"}))
    watching = guard(gate_fill)

    with watching.installed():
        response = search()

    assert response.json() == {"count": 0, "recordings": []}
    assert records(watching) == [record(status=200)]
    assert dict(watching.passed) == {"name_title": 1}


def test_the_caller_reads_each_response_as_it_would_with_no_guard(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard reads each body before the caller does, then hands the same bytes on: status,
    headers, content (gzip decoded as before), text and ``elapsed`` all as with no guard."""
    sent = json.dumps({"artists": [{"id": MBID_A, "aliases": [{"name": "Sántana"}]}]}).encode()
    packed = gzip.compress(sent)
    headers = {"Content-Type": "application/json; charset=utf-8", "Content-Encoding": "gzip"}
    gzipped = answer(200, packed[:7], packed[7:], headers=headers)
    plain_503 = answer(503, b"busy, ", b"try later", headers={"Retry-After": "2"})
    network(monkeypatch, gzipped, plain_503)
    bare = [search(ALIASES, "artist/"), search()]
    network(monkeypatch, gzipped, plain_503)

    with guard(gate_fill).installed():
        guarded = [search(ALIASES, "artist/"), search()]

    for seen, before in zip(guarded, bare, strict=True):
        assert (seen.status_code, seen.headers, seen.content, seen.text) == (
            before.status_code,
            before.headers,
            before.content,
            before.text,
        )
        assert isinstance(seen.elapsed, timedelta)
    assert guarded[0].json()["artists"][0]["aliases"] == [{"name": "Sántana"}]


TRANSPORT_FAILURES = [
    pytest.param(httpx.ConnectError("[WinError 10061] connection refused"), id="connect"),
    pytest.param(httpx.ReadTimeout("The read operation timed out"), id="read-timeout"),
    pytest.param(httpx.ConnectTimeout("timed out"), id="connect-timeout"),
    pytest.param(
        httpx.RemoteProtocolError("Server disconnected without sending a response."),
        id="dropped",
    ),
    pytest.param(httpx.ReadError("[WinError 10054] reset by peer"), id="reset"),
    pytest.param(RuntimeError("the worker died"), id="not-httpx"),
    pytest.param(KeyboardInterrupt(), id="ctrl-c"),  # the call in flight when a run is killed
]


@pytest.mark.parametrize("raised", TRANSPORT_FAILURES)
def test_what_the_transport_raises_is_recorded_and_reaches_the_caller_unchanged(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch, raised: BaseException
) -> None:
    network(monkeypatch, raising(raised))
    watching = guard(gate_fill)

    with watching.installed(), pytest.raises(type(raised)) as caught:
        search()

    assert caught.value is raised
    assert records(watching) == [
        record(error=type(raised).__name__, message=str(raised)[:200]),
    ]


def test_an_exceptions_message_is_kept_to_its_first_200_characters(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    network(monkeypatch, raising(httpx.ReadTimeout(LONG)))
    watching = guard(gate_fill)

    with watching.installed(), pytest.raises(httpx.ReadTimeout):
        search()

    [found] = records(watching)
    assert found["message"] == LONG[:200]


def test_a_body_that_fails_partway_counts_under_its_exception_with_its_status_kept(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 200 whose connection drops mid-body fails the call as a refusal does: its record says
    which, and keeps the status that came before the drop."""
    dropped = httpx.RemoteProtocolError("peer closed connection without sending complete body")
    stream = Chunks(b'{"count": 1, "recor', drop=dropped)
    network(monkeypatch, lambda _request: httpx.Response(200, stream=stream))
    watching = guard(gate_fill)

    with watching.installed(), pytest.raises(httpx.RemoteProtocolError) as caught:
        search()

    assert caught.value is dropped
    assert stream.closed  # the connection given back, as the client would on the failure
    assert records(watching) == [
        record(status=200, error="RemoteProtocolError", message=str(dropped)),
    ]
    assert gate_fill.outcomes_line(watching.outcomes) == "outcomes: RemoteProtocolError × 1"


def test_every_hop_let_through_gets_a_record_and_a_refused_one_none(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    moved = {"Location": f"{API}/artist/?query=arid:({MBID_B})&fmt=json"}
    to_release = {"Location": f"{API}/release/{MBID_A}?fmt=json"}
    reached = network(
        monkeypatch,
        answer(301, b"moved", headers=moved),  # an alias search redirected to another one
        answer(200, b'{"artists": []}'),
        answer(301, b"", headers=to_release),  # a search redirected to a lookup: refused
    )
    watching = guard(gate_fill)

    with watching.installed():
        aliases = search(ALIASES, "artist/")
        with pytest.raises(gate_fill.OtherRequestError):
            search()

    assert aliases.status_code == 200
    assert len(reached) == 3  # the release hop never went out
    assert [(r["kind"], r["status"]) for r in records(watching)] == [
        ("aliases", 301),
        ("aliases", 200),
        ("name_title", 301),
    ]
    assert len(watching.outcomes) == sum(watching.passed.values()) == 3


def test_each_record_is_timed_when_its_request_went_out(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    network(monkeypatch, answer(200, b"{}"), raising(httpx.ConnectError("refused")))
    watching = guard(gate_fill, now=clock(T0, T0 + timedelta(seconds=11, microseconds=5)))

    with watching.installed():
        search()
        with pytest.raises(httpx.ConnectError):
            search()

    assert [r["at"] for r in records(watching)] == [
        "2026-12-05T10:00:00+00:00",
        "2026-12-05T10:00:11.000005+00:00",
    ]


def test_the_guards_own_clock_is_utc(gate_fill: ModuleType) -> None:
    stamp = gate_fill.RequestGuard(gate_fill.LIVE_KINDS).now()

    assert stamp.utcoffset() == timedelta(0)


# --- R2: a non-2xx record -----------------------------------------------------------------------


@pytest.mark.parametrize("status", [503, 429, 502, 404, 400])
def test_a_non_2xx_record_holds_its_retry_after_and_its_bodys_first_200_characters(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    body = LONG.encode()
    headers = {"Retry-After": "1", "Content-Type": "text/plain; charset=utf-8"}
    network(monkeypatch, answer(status, body[:100], body[100:], headers=headers))
    watching = guard(gate_fill)

    with watching.installed():
        response = search()

    assert response.text == LONG  # the caller still gets all of it
    assert records(watching) == [record(status=status, retry_after="1", body=LONG[:200])]


def test_a_non_2xx_without_retry_after_records_none(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    network(monkeypatch, answer(503, b"<html>503 Service Temporarily Unavailable</html>"))
    watching = guard(gate_fill)

    with watching.installed():
        search()

    [found] = records(watching)
    assert (found["retry_after"], found["body"]) == (
        None,
        "<html>503 Service Temporarily Unavailable</html>",
    )


def test_a_gzipped_non_2xx_body_is_recorded_as_text(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = '{"error": "Your requests are exceeding the allowable rate limit."}'
    headers = {"Content-Encoding": "gzip", "Content-Type": "application/json"}
    network(monkeypatch, answer(503, gzip.compress(sent.encode()), headers=headers))
    watching = guard(gate_fill)

    with watching.installed():
        response = search()

    assert response.json() == json.loads(sent)
    assert records(watching)[0]["body"] == sent


def test_a_2xx_record_holds_no_retry_after_and_no_body(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    network(monkeypatch, answer(200, b'{"count": 0}', headers={"Retry-After": "5"}))
    watching = guard(gate_fill)

    with watching.installed():
        search()

    assert records(watching) == [record(status=200)]


# --- R3: the counts -----------------------------------------------------------------------------


def outcome(gate_fill: ModuleType, status: int | None = None, **fields: Any) -> Any:
    return gate_fill.Outcome(at=T0.isoformat(), kind="name_title", status=status, **fields)


def test_the_outcomes_line_counts_status_codes_then_exception_classes(
    gate_fill: ModuleType,
) -> None:
    found = [
        *[outcome(gate_fill, 503, retry_after="1", body="") for _ in range(290)],
        *[outcome(gate_fill, error="RemoteProtocolError", message="") for _ in range(9)],
        *[outcome(gate_fill, 200) for _ in range(725)],
    ]

    line = gate_fill.outcomes_line(found)

    assert line == "outcomes: 200 × 725, 503 × 290, RemoteProtocolError × 9"


def test_the_outcomes_line_sorts_codes_by_number_and_classes_by_name(
    gate_fill: ModuleType,
) -> None:
    found = [
        outcome(gate_fill, error="ReadTimeout", message=""),
        *[outcome(gate_fill, 200) for _ in range(1_234)],
        outcome(gate_fill, error="ConnectError", message=""),
        outcome(gate_fill, 1_000),  # no such code; it sorts as a number
        outcome(gate_fill, 503, retry_after=None, body=""),
        outcome(gate_fill, 200, error="RemoteProtocolError", message=""),
        outcome(gate_fill, 429, retry_after=None, body=""),
    ]

    line = gate_fill.outcomes_line(found)

    assert line == (
        "outcomes: 200 × 1,234, 429 × 1, 503 × 1, 1000 × 1,"
        " ConnectError × 1, ReadTimeout × 1, RemoteProtocolError × 1"
    )


def test_no_outcome_reads_none(gate_fill: ModuleType) -> None:
    assert gate_fill.outcomes_line([]) == "outcomes: none"
    assert gate_fill.retry_after_line([]) == "Retry-After seen: none"


def test_the_retry_after_line_counts_each_value_seen(gate_fill: ModuleType) -> None:
    found = [
        *[outcome(gate_fill, 503, retry_after="1", body="") for _ in range(290)],
        *[outcome(gate_fill, 503, retry_after="30", body="") for _ in range(2)],
        outcome(gate_fill, 429, retry_after="5", body=""),
        outcome(gate_fill, 503, retry_after=None, body=""),
        outcome(gate_fill, 200),
        outcome(gate_fill, error="ReadTimeout", message=""),
    ]

    assert gate_fill.retry_after_line(found) == "Retry-After seen: 1 × 290, 5 × 1, 30 × 2"


def test_503s_without_retry_after_read_none(gate_fill: ModuleType) -> None:
    found = [outcome(gate_fill, 503, retry_after=None, body="")]

    assert gate_fill.retry_after_line(found) == "Retry-After seen: none"


# --- R4: the file -------------------------------------------------------------------------------


def test_each_record_is_one_json_line_written_as_its_request_ends(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A killed run keeps the records of the requests before the kill: each is on disk, flushed,
    before the next request goes out."""
    path = tmp_path / "outcomes.jsonl"
    seen_on_disk: list[int] = []

    def counted(answer_: Answer) -> Answer:
        def handle(request: httpx.Request) -> httpx.Response:
            seen_on_disk.append(len(path.read_text(encoding="utf-8").splitlines()))
            return answer_(request)

        return handle

    network(
        monkeypatch,
        counted(answer(200, b"{}")),
        counted(answer(503, b"busy", headers={"Retry-After": "1"})),
        counted(raising(KeyboardInterrupt())),
    )
    with gate_fill.open_outcomes(path) as log:
        watching = guard(gate_fill, log=log)
        with watching.installed():
            search()
            search(ALIASES, "artist/")
            with pytest.raises(KeyboardInterrupt):
                search()
        on_disk_before_close = path.read_text(encoding="utf-8")

    assert seen_on_disk == [0, 1, 2]
    raw = path.read_bytes()
    assert raw.decode("utf-8") == on_disk_before_close
    assert raw.endswith(b"\n") and b"\r" not in raw  # JSON Lines: one record a line
    lines = [json.loads(text) for text in raw.decode("utf-8").splitlines()]
    assert lines == records(watching)
    assert lines == [
        record(status=200),
        record(
            T0 + timedelta(seconds=1),
            "aliases",
            status=503,
            retry_after="1",
            body="busy",
            waited=0.0,
        ),
        record(T0 + timedelta(seconds=2), error="KeyboardInterrupt", message="", waited=0.0),
    ]


def test_a_record_holds_its_twelve_fields_and_nothing_else(gate_fill: ModuleType) -> None:
    shapes = [
        outcome(gate_fill, 200),
        outcome(gate_fill, 503, retry_after="1", body="busy"),
        outcome(gate_fill, error="ConnectError", message="refused"),
        outcome(gate_fill, 200, error="RemoteProtocolError", message="dropped"),
    ]

    for shape in shapes:
        assert list(shape.record()) == FIELDS
        json.dumps(shape.record())  # JSON as it stands


def test_a_new_outcomes_file_is_made_and_one_that_exists_is_refused(
    gate_fill: ModuleType, tmp_path: Path
) -> None:
    path = tmp_path / "outcomes.jsonl"
    with gate_fill.open_outcomes(path):
        pass
    assert path.read_text(encoding="utf-8") == ""
    path.write_text("run 2's records\n", encoding="utf-8")

    with pytest.raises(SystemExit, match="already exists"):
        gate_fill.open_outcomes(path)

    assert path.read_text(encoding="utf-8") == "run 2's records\n"


@pytest.fixture
def nothing_reached(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any connection or request fails the test, as in ``test_gate_fill.py``."""

    def no_connection(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the driver connected to a database")

    def no_request(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the driver sent a request")

    monkeypatch.setattr(psycopg.Connection, "connect", classmethod(no_connection))
    monkeypatch.setattr(psycopg.AsyncConnection, "connect", classmethod(no_connection))
    monkeypatch.setattr(psycopg, "connect", no_connection)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_request)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", no_request)


def test_a_live_run_whose_outcomes_file_exists_is_refused_before_any_connection(
    gate_fill: ModuleType, process_env: None, nothing_reached: None, tmp_path: Path
) -> None:
    path = tmp_path / "run-2.jsonl"
    path.write_text("run 2's records\n", encoding="utf-8")

    with pytest.raises(SystemExit, match="already exists"):
        gate_fill.main([*LIVE, "--outcomes", str(path)])

    assert path.read_text(encoding="utf-8") == "run 2's records\n"


@pytest.mark.parametrize("mode", ["--smoke", "--report"])
def test_outcomes_go_with_a_live_run_only(
    gate_fill: ModuleType, process_env: None, nothing_reached: None, tmp_path: Path, mode: str
) -> None:
    with pytest.raises(SystemExit, match="--live"):
        gate_fill.main(["--dsn", BENCH, mode, "--outcomes", str(tmp_path / "o.jsonl")])

    assert not (tmp_path / "o.jsonl").exists()


def test_the_caps_are_refused_before_the_outcomes_file(
    gate_fill: ModuleType, process_env: None, nothing_reached: None, tmp_path: Path
) -> None:
    path = tmp_path / "run-2.jsonl"
    path.write_text("", encoding="utf-8")

    with pytest.raises(SystemExit, match="2,600"):
        gate_fill.main(
            ["--dsn", BENCH, "--live", "--payoff", "2601", "--tail", "1", "--outcomes", str(path)]
        )
