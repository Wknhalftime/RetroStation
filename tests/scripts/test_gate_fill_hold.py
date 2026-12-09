"""The 4.2 fill driver refuses a live run while MusicBrainz's hold is in force (AUD-R105; phase
4.2's staging fill, ``scripts/gate_fill.py``).

Lance, 2026-12-07: "if it says wait a day or 30 seconds or whatever, I want to obey that."

A live run would start a fill whose first turn stops at once. So while a hold longer than
``mb_clock.HOLD_LIMIT_S`` (110 s) is in force on this machine, ``--live`` is refused before any
connection or request, the refusal naming the time (UTC), the hold's file, and that the file is
to be deleted only to clear a bogus value. A non-bench database is still refused first (S10). A
hold within the limit is left to the run's first turn, and the smoke and the report, which send
nothing to MusicBrainz, are not refused.

The hold is the real one on a clock file of the test's own (``tests/conftest.py``), at real time.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import ModuleType
from typing import Any

import httpx
import psycopg
import pytest

from backend.domain.system import MusicBrainzHoldError
from backend.services import mb_clock
from tests.scripts.gate_world import load_tool

BENCH = "host=localhost dbname=retrostation_bench_gate_unit user=retrostation"  # never reached
NOT_BENCH = "host=localhost dbname=retrostation_gate_decoy_missing user=retrostation"
LIVE = ["--live", "--payoff", "10", "--tail", "10"]


@pytest.fixture
def gate_fill() -> ModuleType:
    return load_tool("gate_fill")


@pytest.fixture
def nothing_reached(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any connection or request fails the test, as ``test_gate_fill.py``'s fixture does."""

    def no_connection(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the driver connected to a database")

    def no_request(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the driver sent a request")

    monkeypatch.setattr(psycopg.Connection, "connect", classmethod(no_connection))
    monkeypatch.setattr(psycopg.AsyncConnection, "connect", classmethod(no_connection))
    monkeypatch.setattr(psycopg, "connect", no_connection)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_request)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", no_request)


def held_for(seconds: float) -> datetime:
    """Record a hold *seconds* from now; the time in force, as recorded."""
    in_force = mb_clock.hold(datetime.now(UTC) + timedelta(seconds=seconds))
    assert in_force is not None
    return in_force.until


def test_a_live_run_is_refused_while_held_before_any_connection(
    gate_fill: ModuleType, process_env: None, nothing_reached: None
) -> None:
    until = held_for(86_400)

    with pytest.raises(SystemExit) as refused:
        gate_fill.main(["--dsn", BENCH, *LIVE])

    message = str(refused.value)
    assert str(MusicBrainzHoldError(until)) in message
    assert str(mb_clock.hold_path()) in message
    assert "delete it only to clear a bogus value" in message


@pytest.mark.parametrize("flag", ["--alternate-retry", "--alternate-pace", "--alternate-agent"])
def test_every_alternation_is_refused_too(
    gate_fill: ModuleType, process_env: None, nothing_reached: None, flag: str
) -> None:
    held_for(86_400)

    with pytest.raises(SystemExit, match="MusicBrainz asked us to wait until"):
        gate_fill.main(["--dsn", BENCH, *LIVE, flag])


def test_a_non_bench_database_is_still_refused_first(
    gate_fill: ModuleType, process_env: None, nothing_reached: None
) -> None:
    held_for(86_400)

    with pytest.raises(SystemExit, match="non-bench"):
        gate_fill.main(["--dsn", NOT_BENCH, *LIVE])


def test_a_hold_within_the_limit_is_left_to_the_runs_first_turn(
    gate_fill: ModuleType, process_env: None, nothing_reached: None
) -> None:
    held_for(60)

    with pytest.raises(AssertionError, match="connected to a database"):
        gate_fill.main(["--dsn", BENCH, *LIVE])


@pytest.mark.parametrize("mode", ["--smoke", "--report"])
def test_the_smoke_and_the_report_are_not_refused(
    gate_fill: ModuleType, process_env: None, nothing_reached: None, mode: str
) -> None:
    held_for(86_400)

    with pytest.raises(AssertionError, match="connected to a database"):
        gate_fill.main(["--dsn", BENCH, mode])
