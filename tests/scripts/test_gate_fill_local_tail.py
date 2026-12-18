"""A ``--local-search`` run's tail past the 4,100 (``scripts/gate_fill.py``; 4.2 D31, amending
D23), at the command line, with no database. ``test_gate_fill_local_tail_pg.py`` is its half
through the fill's real tasks, where the copy's ledger is read.

Lance, 2026-12-17: "Yes, finish them", answering "Finish the 6,557 remaining searches on the local
copy before the review sample?". D23 held the tail to 4,100 searches in all to spare
musicbrainz.org; a local search asks it nothing.

- **C1, a local run's ``--tail`` has no ceiling:** 6,557 gets past the command line's checks to
  the copy, and still names a cap: a missing or negative one is refused.
- **C2, the website's ceiling stands:** the same ``--tail`` without ``--local-search`` is refused
  before any connection, whether ``MB_LOCAL_SEARCH_URL`` is set or not.
- **C3, payoff's ceiling stands** for a local run too.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import ModuleType
from typing import Any

import psycopg
import pytest

from backend.config import get_settings
from backend.services import mb_clock
from tests.scripts.gate_world import load_tool

LOCAL = "http://127.0.0.1:5000/ws/2"
BENCH = "host=localhost dbname=retrostation_bench_gate_unit user=retrostation"  # never reached


class ReachedTheCopyError(Exception):
    """The driver passed its command line's checks and opened a connection."""


@pytest.fixture
def gate_fill() -> ModuleType:
    return load_tool("gate_fill")


@pytest.fixture(autouse=True)
def no_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    """No hold on this machine's clock file, whatever the real one says."""
    monkeypatch.setattr(mb_clock, "held", lambda *_args, **_kwargs: None)


@pytest.fixture(autouse=True)
def connections(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each connection the driver opens, stopped there."""
    opened: list[str] = []

    def reached(*_args: Any, **_kwargs: Any) -> Any:
        opened.append("connect")
        raise ReachedTheCopyError

    monkeypatch.setattr(psycopg, "connect", reached)
    return opened


@pytest.fixture
def search_url(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The driver's ``MB_LOCAL_SEARCH_URL``: set, or the test's own value (empty is unset)."""
    monkeypatch.setenv("MB_LOCAL_SEARCH_URL", getattr(request, "param", LOCAL))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def live(payoff: int, tail: int, *flags: str) -> list[str]:
    return ["--dsn", BENCH, "--live", "--payoff", str(payoff), "--tail", str(tail), *flags]


# --- C1: a local run's --tail has no ceiling ----------------------------------------------------


@pytest.mark.parametrize("tail", [4_100, 4_101, 6_557])
def test_a_local_runs_tail_passes_the_command_line_at_any_size(
    gate_fill: ModuleType,
    process_env: None,
    search_url: None,
    connections: list[str],
    tail: int,
) -> None:
    with pytest.raises(ReachedTheCopyError):
        gate_fill.main(live(0, tail, "--local-search"))

    assert connections == ["connect"]


def test_a_local_runs_negative_tail_is_refused(
    gate_fill: ModuleType, search_url: None, connections: list[str]
) -> None:
    with pytest.raises(SystemExit, match="--tail -1: a cap is 0 or more"):
        gate_fill.main(live(0, -1, "--local-search"))

    assert connections == []


def test_a_local_run_still_names_its_tail(
    gate_fill: ModuleType, search_url: None, connections: list[str]
) -> None:
    with pytest.raises(SystemExit, match="--payoff and --tail"):
        gate_fill.main(["--dsn", BENCH, "--live", "--payoff", "0", "--local-search"])

    assert connections == []


# --- C2: the website's ceiling stands -----------------------------------------------------------


@pytest.mark.parametrize("search_url", [LOCAL, ""], ids=["url-set", "no-url"], indirect=True)
def test_a_website_runs_tail_over_the_total_is_refused_before_any_connection(
    gate_fill: ModuleType, search_url: None, connections: list[str]
) -> None:
    with pytest.raises(SystemExit) as refused:
        gate_fill.main(live(0, 6_557))

    assert "--tail 6,557 is over 4,100" in str(refused.value)
    assert connections == []


# --- C3: payoff's ceiling stands ----------------------------------------------------------------


def test_a_local_runs_payoff_over_its_ceiling_is_refused(
    gate_fill: ModuleType, search_url: None, connections: list[str]
) -> None:
    with pytest.raises(SystemExit) as refused:
        gate_fill.main(live(2_601, 10, "--local-search"))

    assert "--payoff 2,601 is over 2,600" in str(refused.value)
    assert connections == []
