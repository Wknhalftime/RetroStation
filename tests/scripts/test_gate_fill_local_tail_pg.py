"""A ``--local-search`` run's tail past the 4,100 (``scripts/gate_fill.py``; 4.2 D31, amending
D23) through the fill's real tasks on the bench database; ``test_gate_fill_local_tail.py`` is its
half with none.

Lance, 2026-12-17: "Yes, finish them", answering "Finish the 6,557 remaining searches on the local
copy before the review sample?". D23 held the tail to 4,100 searches in all to spare
musicbrainz.org; a local search asks it nothing.

Only the network is a stand-in: two of the rig's ``MbServer``, the local search service
(127.0.0.1) and musicbrainz.org, with the driver's guard in front of both.

- **P1, a spent tail:** with 4,100 of 4,100 used, a local run still asks the tail's search, at
  the local service only; the website gets the alias search and nothing else.
- **P2, the ledger counts it:** the local search is in the ledger and in the report's line
  ("4,101 of 4,100 used on this copy, 0 left").
- **P3, the website gets no room back:** local searches use the 4,100 up as website ones do, so a
  website run after a local one is held to what is left, and one on a spent tail is refused.
- **P4, the flag alone opens nothing:** on a spent tail, ``--local-search`` is refused while the
  copy's name searches go to musicbrainz.org, and a run without it is refused while they go to
  the local service; no request, no row.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from types import ModuleType
from uuid import uuid4

import httpx
import psycopg
import pytest
from huey.storage import MemoryStorage
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from backend.config import get_settings
from backend.services import mb_clock
from tests.integration.cache_fill_rig import Asked, MbServer, catalog_artist, line, log_name
from tests.scripts.gate_world import load_tool

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration

LOCAL = "http://127.0.0.1:5000/ws/2"
MBID = "0000001e-0000-4000-8000-000000000000"
TAIL = Asked("name_title", ("HEART",), "Magic Man")
ALIASES = Asked("aliases", mbids=frozenset({MBID}))


def live(tail: int, *flags: str) -> list[str]:
    return ["--live", "--payoff", "0", "--tail", str(tail), *flags]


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


@pytest.fixture(autouse=True)
def queue(process_env: None, queue_in_memory: MemoryStorage, no_rate_limit: None) -> MemoryStorage:
    queue_in_memory.flush_queue()
    queue_in_memory.flush_schedule()
    return queue_in_memory


@pytest.fixture(autouse=True)
def no_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    """No hold on this machine's clock file, whatever the real one says."""
    monkeypatch.setattr(mb_clock, "held", lambda *_args, **_kwargs: None)


@pytest.fixture(autouse=True)
def search_url(process_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MB_LOCAL_SEARCH_URL", LOCAL)
    get_settings.cache_clear()


def choose(conn: Conn, value: str) -> None:
    """The copy's stored search choice, as the settings route stores it."""
    conn.execute(
        """INSERT INTO user_settings (key, value) VALUES ('musicbrainz_search_source', %s)
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""",
        (value,),
    )
    conn.commit()


def seed(conn: Conn, *, used: int) -> None:
    """One tail pair, the catalog's one MBID, and an earlier run that used *used* of the tail's
    4,100; committed."""
    line(conn, log_name(conn, "HEART"), "Magic Man", plays=50)  # tail: no file holds it
    catalog_artist(conn, "Santana", MBID)  # aliases
    at = datetime(2026, 12, 16, 22, tzinfo=UTC)
    conn.execute(
        """INSERT INTO progress_tracking
               (task_id, task_type, status, progress_data, started_at, updated_at)
           VALUES (%s, 'mb_cache_fill', 'completed', %s, %s, %s)""",
        (
            f"mb_cache_fill:{uuid4()}",
            Jsonb({"run_started_at": at.isoformat(), "calls": {"tail": used}}),
            at,
            at,
        ),
    )
    conn.commit()


def fill_row_count(conn: Conn) -> int:
    conn.rollback()
    row = conn.execute(
        "SELECT count(*) AS n FROM progress_tracking WHERE task_type = 'mb_cache_fill'"
    ).fetchone()
    conn.rollback()
    assert row is not None
    return int(row["n"])


# --- P1 and P2: a local run on a spent tail, and the ledger ---------------------------------------


def test_a_local_run_asks_the_tail_past_the_total_and_the_ledger_counts_it(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    services: Services,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(conn, used=4_100)
    choose(conn, "local_db")

    code, out = drive(gate_fill, capsys, bench, *live(10, "--local-search"))

    assert code == 0
    assert services.local.requests == [TAIL]
    assert services.website.requests == [ALIASES]  # the alias step stays on the website
    report = gate_fill.read_report(bench)
    assert (report.tail_used, report.tail_left) == (4_101, 0)
    assert "the tail (D23): 4,101 of 4,100 used on this copy, 0 left" in out
    assert report.work_left["tail"].keys == 0


# --- P3: the website gets no room back ------------------------------------------------------------


def test_a_website_run_after_a_local_one_is_held_to_what_is_left(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    services: Services,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """4,098 used, then one local search: 1 left, not 2."""
    seed(conn, used=4_098)
    choose(conn, "local_db")
    assert drive(gate_fill, capsys, bench, *live(10, "--local-search"))[0] == 0
    choose(conn, "api")
    asked = (list(services.local.requests), list(services.website.requests))

    message = refused(gate_fill, capsys, bench, *live(2))

    assert "4,099 of 4,100 used on this copy, 1 left" in message
    assert (services.local.requests, services.website.requests) == asked
    assert drive(gate_fill, capsys, bench, *live(1))[0] == 0  # what is left may still be asked


def test_a_website_run_on_a_spent_tail_is_refused(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    services: Services,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(conn, used=4_100)
    choose(conn, "api")
    rows = fill_row_count(conn)

    message = refused(gate_fill, capsys, bench, *live(1))

    assert "4,100 of 4,100 used on this copy, 0 left" in message
    assert (services.local.requests, services.website.requests) == ([], [])
    assert fill_row_count(conn) == rows


# --- P4: the flag alone opens nothing -------------------------------------------------------------


@pytest.mark.parametrize(
    ("stored", "flags", "named"),
    [
        pytest.param("api", ["--local-search"], "musicbrainz_search_source", id="flag-on-website"),
        pytest.param("local_db", [], "0 left", id="no-flag-on-local"),
    ],
)
def test_the_flag_and_the_copys_choice_must_agree_on_a_spent_tail(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    services: Services,
    capsys: pytest.CaptureFixture[str],
    stored: str,
    flags: list[str],
    named: str,
) -> None:
    seed(conn, used=4_100)
    choose(conn, stored)
    rows = fill_row_count(conn)

    message = refused(gate_fill, capsys, bench, *live(1, *flags))

    assert named in message
    assert (services.local.requests, services.website.requests) == ([], [])
    assert fill_row_count(conn) == rows
