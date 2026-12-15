"""The run-7 driver's local search (``scripts/gate_fill.py --local-search``, AUD-R108) through
the fill's real tasks on the bench database; ``test_gate_fill_local.py`` is its half with none.

Lance, 2026-12-14: "Ok go ahead and set up a local db search option but allow the old APi code
to stay. If there is a pythonic way to do that please do it".

The fill runs as the app runs it, in process, with the real clients each batch builds. Only the
network is a stand-in: two of the rig's ``MbServer``, the local search service (127.0.0.1) and
musicbrainz.org, behind ``httpx.HTTPTransport``, with the driver's guard in front of both.

- **P1, a local run:** with the copy's ``musicbrainz_search_source`` at ``local_db`` and
  ``MB_LOCAL_SEARCH_URL`` set, ``--local-search`` sends payoff's and tail's name searches to the
  local service and the alias search to musicbrainz.org; only the website's request takes a turn
  on the machine-wide clock; the batch's requests count both; the local line is printed; the
  name searches' cache rows say "local" and the alias row "musicbrainz.org" (ask 7).
- **P2, no surprise either way:** ``--local-search`` is refused while the copy's effective
  search source is the website, and a live run without it is refused while it is local; both
  before any request and before any fill row.
- **P3, the URL decides:** without ``MB_LOCAL_SEARCH_URL`` a stored local choice is ignored, and
  the run is today's.
- **P4, an outage stops the run:** the local service down, the run stops on its first search
  with the service's address in the ``stopped:`` line; the website is never asked instead, and
  the batch's row is FAILED.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from dataclasses import dataclass
from types import ModuleType
from typing import Any

import httpx
import psycopg
import pytest
from huey.storage import MemoryStorage
from psycopg.rows import DictRow, dict_row

from backend.config import get_settings
from backend.services import mb_clock
from tests.integration.cache_fill_rig import (
    Asked,
    MbServer,
    catalog_artist,
    library_file,
    line,
    log_name,
    nonzero,
)
from tests.scripts.gate_world import load_tool

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration

LOCAL = "http://127.0.0.1:5000/ws/2"
LIVE = ["--live", "--payoff", "10", "--tail", "10"]


def mbid(n: int) -> str:
    return f"{n:08x}-0000-4000-8000-000000000000"


PAYOFF = Asked("name_title", ("HEART",), "Barracuda")
TAIL = Asked("name_title", ("HEART",), "Magic Man")
ALIASES = Asked("aliases", mbids=frozenset({mbid(30)}))


# --- the bench DSN kept out of what a failing test prints (as test_gate_fill_pg.py does) ---------


def password_of(dsn: str) -> str | None:
    password = psycopg.conninfo.conninfo_to_dict(dsn).get("password")
    return None if password is None else str(password)


def masked(text: str, dsn: str) -> str:
    password = password_of(dsn)
    return text.replace(password, "***") if password else text


class MaskedDsn(str):
    """A DSN whose repr masks its password."""

    __slots__ = ()

    def __repr__(self) -> str:
        return repr(masked(str(self), self))


@pytest.fixture
def bench(bench: str) -> MaskedDsn:
    return MaskedDsn(bench)


def no_password_in(bench: str, **shown: str) -> None:
    password = password_of(bench)
    if password:
        held = [name for name, text in shown.items() if password in text]
        assert not held, f"the password was shown in: {', '.join(held)}"


def drive(
    gate_fill: ModuleType, capsys: pytest.CaptureFixture[str], bench: str, *args: str
) -> tuple[int, str]:
    """``main(["--dsn", bench, *args])``: its exit code and stdout, checked for the password as
    soon as ``main`` ends, however it ends."""
    try:
        code: int = gate_fill.main(["--dsn", bench, *args])
    finally:
        shown = capsys.readouterr()
        no_password_in(bench, stdout=shown.out, stderr=shown.err)
        sys.stdout.write(masked(shown.out, bench))
        sys.stderr.write(masked(shown.err, bench))
    return code, shown.out


def refused(
    gate_fill: ModuleType, capsys: pytest.CaptureFixture[str], bench: str, *args: str
) -> str:
    """The message ``main`` refused *args* with."""
    with pytest.raises(SystemExit) as stopped:
        drive(gate_fill, capsys, bench, *args)
    message = str(stopped.value)
    no_password_in(bench, message=message)
    return message


# --- the world ----------------------------------------------------------------------------------


@pytest.fixture
def gate_fill() -> ModuleType:
    return load_tool("gate_fill")


@dataclass
class Services:
    local: MbServer
    website: MbServer


@pytest.fixture
def services(bench: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Services]:
    """The local search service and musicbrainz.org, behind the transport every real client
    sends through, told apart by host."""
    observer: Conn = psycopg.connect(bench, row_factory=dict_row, autocommit=True)
    both = Services(MbServer(observer), MbServer(observer))

    def network(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        server = both.local if request.url.host == "127.0.0.1" else both.website
        return server(request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", network)
    yield both
    observer.close()


@pytest.fixture
def queue(process_env: None, queue_in_memory: MemoryStorage, no_rate_limit: None) -> MemoryStorage:
    queue_in_memory.flush_queue()
    queue_in_memory.flush_schedule()
    return queue_in_memory


@pytest.fixture
def no_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    """No hold on this machine's clock file, whatever the real one says."""
    monkeypatch.setattr(mb_clock, "held", lambda *_args, **_kwargs: None)


@pytest.fixture
def turns(monkeypatch: pytest.MonkeyPatch) -> list[None]:
    """Each turn taken on the machine-wide clock."""
    taken: list[None] = []
    monkeypatch.setattr(mb_clock, "wait_turn", lambda: taken.append(None))
    return taken


def search_url(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    """The driver's ``MB_LOCAL_SEARCH_URL`` (empty is unset)."""
    monkeypatch.setenv("MB_LOCAL_SEARCH_URL", url)
    get_settings.cache_clear()


def choose(conn: Conn, value: str) -> None:
    """The copy's stored search choice, as the settings route stores it."""
    conn.execute(
        """INSERT INTO user_settings (key, value) VALUES ('musicbrainz_search_source', %s)
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""",
        (value,),
    )
    conn.commit()


def seed(conn: Conn) -> None:
    """A payoff pair, a tail pair and the catalog's one MBID; committed."""
    heart = log_name(conn, "HEART")
    line(conn, heart, "Barracuda", plays=5)  # payoff: a present file holds the title
    library_file(conn, "Barracuda", mbids=[mbid(1)])
    line(conn, heart, "Magic Man", plays=50)  # tail: no file holds it
    catalog_artist(conn, "Santana", mbid(30))  # aliases
    conn.commit()


def fill_rows(conn: Conn) -> list[dict[str, Any]]:
    conn.rollback()
    rows = conn.execute(
        """SELECT status, progress_data FROM progress_tracking
           WHERE task_type = 'mb_cache_fill' ORDER BY started_at, updated_at"""
    ).fetchall()
    return [{"status": r["status"], **dict(r["progress_data"])} for r in rows]


def row_sources(conn: Conn) -> dict[str, set[str]]:
    """The sources of the cache rows, the name searches' apart from the rest (ask 7, Lance:
    "Add a source column")."""
    conn.rollback()
    rows = conn.execute("SELECT cache_key, source FROM mb_cache").fetchall()
    conn.rollback()
    found: dict[str, set[str]] = {}
    for row in rows:
        named = row["cache_key"].startswith("recording-name-title:")
        found.setdefault("name searches" if named else "the rest", set()).add(row["source"])
    return found


def queued(queue: MemoryStorage) -> int:
    return int(queue.queue_size()) + int(queue.schedule_size())


def local_line(out: str) -> str:
    [found] = [text for text in out.splitlines() if text.startswith("local searches:")]
    return found


# --- P1: a local run ----------------------------------------------------------------------------


def test_a_local_run_searches_names_locally_and_aliases_on_the_website(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    services: Services,
    queue: MemoryStorage,
    no_hold: None,
    turns: list[None],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(conn)
    choose(conn, "local_db")
    search_url(monkeypatch, LOCAL)

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--local-search")

    assert code == 0
    assert services.local.requests == [PAYOFF, TAIL]
    assert services.website.requests == [ALIASES]
    assert len(turns) == 1  # the website's request took its turn; a local one takes none
    assert "the guard let through: 1 aliases, 2 local_name_title" in out.splitlines()
    assert local_line(out).startswith("local searches: 2 (answered 2, failed 0), slowest ")
    [row] = fill_rows(conn)
    assert (row["status"], row["ended"], row["requests"]) == ("completed", "done", 3)
    assert nonzero(row["calls"]) == {"payoff": 1, "tail": 1, "aliases": 1}
    assert queued(queue) == 0
    assert row_sources(conn) == {"name searches": {"local"}, "the rest": {"musicbrainz.org"}}


# --- P2: no surprise either way -----------------------------------------------------------------


@pytest.mark.parametrize("stored", [None, "api"], ids=["no-row", "api"])
def test_local_search_is_refused_while_the_copy_searches_the_website(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    services: Services,
    queue: MemoryStorage,
    no_hold: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stored: str | None,
) -> None:
    seed(conn)
    if stored is not None:
        choose(conn, stored)
    search_url(monkeypatch, LOCAL)

    message = refused(gate_fill, capsys, bench, *LIVE, "--local-search")

    assert "musicbrainz_search_source" in message
    assert (services.local.requests, services.website.requests) == ([], [])
    assert fill_rows(conn) == []


def test_a_website_run_is_refused_while_the_copy_searches_locally(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    services: Services,
    queue: MemoryStorage,
    no_hold: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(conn)
    choose(conn, "local_db")
    search_url(monkeypatch, LOCAL)

    message = refused(gate_fill, capsys, bench, *LIVE)

    assert "--local-search" in message
    assert (services.local.requests, services.website.requests) == ([], [])
    assert fill_rows(conn) == []


# --- P3: the URL decides ------------------------------------------------------------------------


def test_without_the_url_a_stored_local_choice_leaves_the_run_on_the_website(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    services: Services,
    queue: MemoryStorage,
    no_hold: None,
    turns: list[None],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(conn)
    choose(conn, "local_db")
    search_url(monkeypatch, "")

    code, out = drive(gate_fill, capsys, bench, *LIVE)

    assert code == 0
    assert services.local.requests == []
    assert services.website.requests == [PAYOFF, TAIL, ALIASES]
    assert len(turns) == 3
    assert "local searches" not in out


# --- P4: an outage stops the run ----------------------------------------------------------------


def test_a_local_outage_stops_the_run_and_never_asks_the_website(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    services: Services,
    queue: MemoryStorage,
    no_hold: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(conn)
    choose(conn, "local_db")
    search_url(monkeypatch, LOCAL)
    services.local.down = "connect"

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--local-search")

    assert code == 1
    [stopped] = [text for text in out.splitlines() if text.startswith("stopped: ")]
    assert "127.0.0.1:5000" in stopped
    assert services.local.requests == [PAYOFF]  # D4's one try a call
    assert services.website.requests == []
    assert local_line(out).startswith("local searches: 1 (answered 0, failed 1), slowest ")
    [row] = fill_rows(conn)
    assert row["status"] == "failed"
    assert queued(queue) == 0
