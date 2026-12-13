"""The fixed User-Agent and the driver's tag alternation (``scripts/gate_fill.py``; 4.1 D24, 4.2
D29), with no database. ``test_gate_fill_agent_pg.py`` is its half through live runs on the bench
database.

4.1 D24 fixes our tag's contact to the project's public repo, in MusicBrainz's "name/version
( contact )" form, still with no email, and run 6 crosses it with the old tag, batch by batch,
alongside D23's retry test.

- **G1, the tag:** the client sends
  ``RetroStation/0.1.0 ( https://github.com/Wknhalftime/RetroStation )``. The old tag,
  ``RetroStation/0.1.0 (https://github.com/retrostation)``, is a literal in the driver alone:
  no backend file holds its contact.
- **G2, the alternation:** ``--alternate-agent`` makes a live run's batches alternate the tag,
  new first. With ``--alternate-retry`` too, they cycle (1 try, new), (3 tries, new), (1 try,
  old), (3 tries, old), so each pair runs equally often. Without it every batch sends the new
  tag.
- **G3, each outcome's tag:** the guard records the tag on the request as it went out, read from
  the request, not the batch's plan: "new" or "old", or None for a request carrying neither (a
  test's plain client). It is the record's tenth field (``agent``), after the tries; 4.2 D30's
  wait fields follow it. Older records read with None there.
- **G4, the sums by tag:** each tag's, and with the tries alternated each pair's, requests,
  answered, refused and skipped, and the requests right after an answer and those refused, as
  the pace lines count them (the request before it in the run, whatever its side, answered).
- **G5, the report:** the two tags named, then a line a tag, then a line a pair when the tries
  alternate too, numbers only; "by tag: none" when nothing went out.
- **G6, the caps line** names the tag's alternation.
- **G7, no request without ``--live``:** ``--alternate-agent`` goes with a live run only, with or
  without ``--alternate-retry``, never with ``--alternate-pace``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import psycopg
import pytest

from backend.services import mb_client
from backend.services.cache_fill_constants import FILL_LIMITS
from tests.scripts.gate_world import load_tool

ROOT = Path(__file__).resolve().parents[2]
API = "https://musicbrainz.org/ws/2"
BENCH = "host=localhost dbname=retrostation_bench_gate_unit user=retrostation"  # never reached
NAME_TITLE = {"query": 'artist:(HEART) AND recording:"Barracuda"', "fmt": "json", "limit": "100"}
LIVE = ["--dsn", BENCH, "--live", "--payoff", "1", "--tail", "1"]
NEW = "RetroStation/0.1.0 ( https://github.com/Wknhalftime/RetroStation )"
OLD = "RetroStation/0.1.0 (https://github.com/retrostation)"
T0 = datetime(2026, 12, 6, 22, 0, tzinfo=UTC)


@pytest.fixture
def gate_fill() -> ModuleType:
    return load_tool("gate_fill")


def outcome(
    gate_fill: ModuleType,
    attempts: int | None,
    agent: str | None,
    status: int | None,
    error: str | None = None,
) -> Any:
    return gate_fill.Outcome(
        at=T0.isoformat(),
        kind="name_title",
        status=status,
        error=error,
        pace=1.1,
        attempts=attempts,
        agent=agent,
    )


# --- G1: the tag --------------------------------------------------------------------------------


def test_the_client_sends_the_fixed_tag() -> None:
    assert mb_client._USER_AGENT == NEW


def test_the_tag_is_name_version_and_a_contact_with_no_email() -> None:
    assert re.fullmatch(r"[A-Za-z]+/\d+\.\d+\.\d+ \( https://\S+ \)", mb_client._USER_AGENT)
    assert "@" not in mb_client._USER_AGENT


def test_the_old_tag_is_a_literal_in_the_driver_alone(gate_fill: ModuleType) -> None:
    assert gate_fill.OLD_AGENT == OLD
    holders = [
        path.relative_to(ROOT).as_posix()
        for folder in ("backend", "scripts", "frontend/src")
        for path in (ROOT / folder).rglob("*")
        if path.is_file()
        and path.suffix in {".py", ".ts", ".tsx", ".liq", ".json", ".toml"}
        and "github.com/retrostation" in path.read_text(encoding="utf-8", errors="replace")
    ]
    assert holders == ["scripts/gate_fill.py"]


# --- G2: the alternation ------------------------------------------------------------------------


def test_the_tags_alternate_new_first(gate_fill: ModuleType) -> None:
    tags = [gate_fill.batch_agent(n, alternate=True, crossed=False) for n in range(1, 5)]

    assert gate_fill.ALTERNATING_AGENTS == ("new", "old")
    assert tags == ["new", "old", "new", "old"]


def test_crossed_with_the_tries_each_pair_runs_in_turn(gate_fill: ModuleType) -> None:
    pairs = [
        (
            gate_fill.batch_attempts(FILL_LIMITS, n, alternate=True),
            gate_fill.batch_agent(n, alternate=True, crossed=True),
        )
        for n in range(1, 9)
    ]

    assert pairs == [(1, "new"), (3, "new"), (1, "old"), (3, "old")] * 2


def test_without_the_option_every_batch_sends_the_new_tag(gate_fill: ModuleType) -> None:
    assert [gate_fill.batch_agent(n, alternate=False, crossed=False) for n in (1, 2, 3)] == [
        "new"
    ] * 3
    assert [gate_fill.batch_agent(n, alternate=False, crossed=True) for n in (1, 2, 3)] == [
        "new"
    ] * 3


# --- G3: each outcome's tag ---------------------------------------------------------------------


def answering(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """A network answering 200, noting each request's User-Agent as it arrived."""
    seen: list[str | None] = []

    def handle(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("User-Agent"))
        return httpx.Response(200, json={}, request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    return seen


def clock(*times: datetime) -> Callable[[], datetime]:
    left = list(times)
    return lambda: left.pop(0)


def search(agent: str | None) -> None:
    headers = {} if agent is None else {"User-Agent": agent}
    with httpx.Client(headers=headers) as client:
        client.get(f"{API}/recording/", params=NAME_TITLE)


def test_the_guard_records_the_tag_the_request_went_out_with(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = answering(monkeypatch)
    later = clock(*(T0 + timedelta(seconds=n) for n in range(3)))
    guard = gate_fill.RequestGuard(gate_fill.LIVE_KINDS, now=later)

    with guard.installed():
        search(NEW)
        search(OLD)
        search(None)

    assert [o.record()["agent"] for o in guard.outcomes] == ["new", "old", None]
    assert seen[:2] == [NEW, OLD]  # the guard changes no header


def test_the_tag_follows_the_tries(gate_fill: ModuleType) -> None:
    assert list(outcome(gate_fill, 1, "new", 200).record())[7:10] == ["pace", "attempts", "agent"]
    assert gate_fill.Outcome(at=T0.isoformat(), kind="name_title").agent is None


@pytest.mark.parametrize(
    "extra",
    [{}, {"pace": 1.5}, {"pace": 1.1, "attempts": 3}],
    ids=["seven fields", "eight fields", "nine fields"],
)
def test_older_records_still_read(gate_fill: ModuleType, extra: dict[str, Any]) -> None:
    record = {
        "at": T0.isoformat(),
        "kind": "name_title",
        "status": 503,
        "error": None,
        "message": None,
        "retry_after": "1",
        "body": "busy",
        **extra,
    }

    read = gate_fill.Outcome(**record)

    assert read.agent is None
    assert read.record()["agent"] is None
    assert gate_fill.agent_lines([read]) == {}


# --- G4: the sums by tag ------------------------------------------------------------------------

# (tries, tag, status, exception class): one crossed run's requests, in order.
RUN: list[tuple[int, str, int | None, str | None]] = [
    (1, "new", 200, None),  # 0  the run's first
    (1, "new", 503, None),  # 1  after an answer: refused
    (3, "new", 503, None),  # 2  a batch's first, after a refusal
    (3, "new", 200, None),  # 3  its retry, after a refusal
    (3, "new", 200, None),  # 4  after an answer: answered
    (1, "old", 429, None),  # 5  a batch's first, after an answer: refused
    (1, "old", 200, None),  # 6  after a refusal
    (1, "old", 404, None),  # 7  after an answer: skipped
    (3, "old", 200, None),  # 8  a batch's first, after a skip
    (3, "old", None, "ReadTimeout"),  # 9  after an answer: refused
]


def run_outcomes(gate_fill: ModuleType) -> list[Any]:
    return [outcome(gate_fill, *request) for request in RUN]


def line(gate_fill: ModuleType, *counts: int) -> Any:
    names = ("requests", "answered", "refused", "skipped", "after_answer", "after_answer_refused")
    return gate_fill.PaceLine(**dict(zip(names, counts, strict=True)))


def test_the_sums_by_tag(gate_fill: ModuleType) -> None:
    lines = gate_fill.agent_lines(run_outcomes(gate_fill))

    assert list(lines) == ["new", "old"]
    assert lines["new"] == line(gate_fill, 5, 3, 2, 0, 2, 1)
    assert lines["old"] == line(gate_fill, 5, 2, 2, 1, 3, 2)


def test_the_sums_by_pair_in_the_cycles_order(gate_fill: ModuleType) -> None:
    lines = gate_fill.pair_lines(run_outcomes(gate_fill))

    assert list(lines) == [(1, "new"), (3, "new"), (1, "old"), (3, "old")]
    assert lines[1, "new"] == line(gate_fill, 2, 1, 1, 0, 1, 1)
    assert lines[3, "new"] == line(gate_fill, 3, 2, 1, 0, 1, 0)
    assert lines[1, "old"] == line(gate_fill, 3, 1, 1, 1, 2, 1)
    assert lines[3, "old"] == line(gate_fill, 2, 1, 1, 0, 1, 1)


def test_the_pairs_add_up_to_the_tags(gate_fill: ModuleType) -> None:
    tags = gate_fill.agent_lines(run_outcomes(gate_fill))
    pairs = gate_fill.pair_lines(run_outcomes(gate_fill))

    for tag in ("new", "old"):
        mine = [found for (_tries, of), found in pairs.items() if of == tag]
        assert sum(found.requests for found in mine) == tags[tag].requests
        assert sum(found.after_answer for found in mine) == tags[tag].after_answer
        assert sum(found.after_answer_refused for found in mine) == (tags[tag].after_answer_refused)


def test_a_record_with_no_tag_is_in_no_line_but_still_comes_before(gate_fill: ModuleType) -> None:
    outcomes = [outcome(gate_fill, None, None, 200), outcome(gate_fill, 1, "new", 503)]

    assert gate_fill.agent_lines(outcomes) == {"new": line(gate_fill, 1, 0, 1, 0, 1, 1)}
    assert gate_fill.pair_lines(outcomes) == {(1, "new"): line(gate_fill, 1, 0, 1, 0, 1, 1)}


# --- G5: the report -----------------------------------------------------------------------------

TAGS = f"tags (4.1 D24): new {NEW}, old {OLD}"


def test_the_report_names_the_tags_then_a_line_a_tag_then_a_line_a_pair(
    gate_fill: ModuleType,
) -> None:
    printed = gate_fill.agent_report(run_outcomes(gate_fill), crossed=True)

    assert printed == [
        TAGS,
        "tag new: 5 requests, 3 answered, 2 refused, 0 skipped; right after an answer: 2, of them"
        " refused 1 (50%)",
        "tag old: 5 requests, 2 answered, 2 refused, 1 skipped; right after an answer: 3, of them"
        " refused 2 (67%)",
        "1 try, tag new: 2 requests, 1 answered, 1 refused, 0 skipped; right after an answer: 1,"
        " of them refused 1 (100%)",
        "3 tries, tag new: 3 requests, 2 answered, 1 refused, 0 skipped; right after an answer:"
        " 1, of them refused 0 (0%)",
        "1 try, tag old: 3 requests, 1 answered, 1 refused, 1 skipped; right after an answer: 2,"
        " of them refused 1 (50%)",
        "3 tries, tag old: 2 requests, 1 answered, 1 refused, 0 skipped; right after an answer:"
        " 1, of them refused 1 (100%)",
    ]
    assert not any("kept" in text or "keep" in text for text in printed)


def test_without_the_tries_crossed_no_pair_lines(gate_fill: ModuleType) -> None:
    outcomes = [outcome(gate_fill, 1, "new", 200), outcome(gate_fill, 1, "old", 503)]

    assert gate_fill.agent_report(outcomes, crossed=False) == [
        TAGS,
        "tag new: 1 request, 1 answered, 0 refused, 0 skipped; right after an answer: 0, of them"
        " refused 0",
        "tag old: 1 request, 0 answered, 1 refused, 0 skipped; right after an answer: 1, of them"
        " refused 1 (100%)",
    ]


def test_nothing_sent_reads_none(gate_fill: ModuleType) -> None:
    assert gate_fill.agent_report([], crossed=True) == ["by tag: none"]


# --- G6: the caps line --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("retry", "cycle"), [(False, "new / old"), (True, "new, new, old, old")], ids=["alone", "both"]
)
def test_the_caps_line_names_the_tags_alternation(
    gate_fill: ModuleType, retry: bool, cycle: str
) -> None:
    limits = gate_fill.fill_limits(FILL_LIMITS, payoff=10, tail=10)

    found = gate_fill.limits_line(
        limits, alternate=False, alternate_retry=retry, alternate_agent=True
    )

    assert found.endswith(f", 120 minutes a run; the User-Agent alternating {cycle} by batch")


# --- G7: no request without --live -------------------------------------------------------------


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


@pytest.mark.parametrize("mode", ["--smoke", "--report"])
def test_the_tags_alternation_goes_with_a_live_run_only(
    gate_fill: ModuleType, process_env: None, nothing_reached: None, mode: str
) -> None:
    with pytest.raises(SystemExit, match="--alternate-agent go with --live only"):
        gate_fill.main(["--dsn", BENCH, mode, "--alternate-agent"])


def test_the_tags_alternation_alone_names_no_mode_and_is_refused(
    gate_fill: ModuleType, process_env: None, nothing_reached: None
) -> None:
    with pytest.raises(SystemExit, match="name one of --live, --smoke or --report"):
        gate_fill.main(["--dsn", BENCH, "--alternate-agent"])


@pytest.mark.parametrize(
    "flags",
    [["--alternate-agent"], ["--alternate-agent", "--alternate-retry"]],
    ids=["tag", "tag and tries"],
)
def test_the_pace_alternation_runs_alone(
    gate_fill: ModuleType, process_env: None, nothing_reached: None, flags: list[str]
) -> None:
    with pytest.raises(SystemExit, match="--alternate-pace runs alone, not with"):
        gate_fill.main([*LIVE, "--alternate-pace", *flags])


def test_the_tag_and_the_tries_alternate_together(
    gate_fill: ModuleType, process_env: None, nothing_reached: None
) -> None:
    """Refused by nothing: the run goes on to the copy (here, a connection the test stops)."""
    with pytest.raises(AssertionError, match="the driver connected to a database"):
        gate_fill.main([*LIVE, "--alternate-agent", "--alternate-retry"])
