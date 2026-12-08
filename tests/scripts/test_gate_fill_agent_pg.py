"""The driver's tag alternation (``scripts/gate_fill.py``; 4.2 D29, 4.1 D24) through live runs on
the bench database: the fill's real tasks and the real ``MusicBrainzApiClient``, with only the
network a stand-in behind ``httpx.HTTPTransport`` (the rig's ``MbServer``), noting each request's
User-Agent as it arrived. ``test_gate_fill_agent.py`` is the half with no database.

The clocks are stand-ins, as in ``test_gate_fill_retry_pg.py``: the machine-wide clock's turns
wait for nothing, and tenacity's waits and D10's pause step the rig's clock instead of sleeping.
Each batch makes one call here (the driver's limits leaked to ``batch_calls=1``): a run's payoff
call, its two tail calls and its alias call are four batches, one whole cycle when the tries
alternate too.

- **G2:** with ``--alternate-agent`` the batches send the new tag, then the old, in turn; with
  ``--alternate-retry`` too, the pairs (1 try, new), (3 tries, new), (1 try, old), (3 tries,
  old). Without it, every request carries the client's new tag. The app's tag is put back after.
- **G3:** each outcome record holds the tag its request arrived with.
- **G5:** the tag lines follow the tries lines.
- **G6:** the caps line names the tag's alternation.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import psycopg
import pytest
from huey.storage import MemoryStorage
from psycopg.rows import DictRow, dict_row

from backend.services import mb_client, mb_clock
from backend.services.mb_client import MusicBrainzApiClient
from backend.tasks import cache_fill_tasks
from tests.integration.cache_fill_rig import (
    MbServer,
    catalog_artist,
    library_file,
    line,
    log_name,
)
from tests.scripts.gate_world import load_tool

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration

NEW = "RetroStation/0.1.0 ( https://github.com/Wknhalftime/RetroStation )"
OLD = "RetroStation/0.1.0 (https://github.com/retrostation)"
LIVE = ["--live", "--payoff", "10", "--tail", "10"]


def mbid(n: int) -> str:
    return f"{n:08x}-0000-4000-8000-000000000000"


def seed(conn: Conn) -> None:
    """A payoff pair, two tail pairs and the catalog's one MBID: four calls."""
    heart = log_name(conn, "HEART")
    line(conn, heart, "Barracuda", plays=5)  # payoff: a present file holds the title
    library_file(conn, "Barracuda", mbids=[mbid(1)])
    line(conn, heart, "Magic Man", plays=50)  # the tail: no file holds these
    line(conn, heart, "Crazy on You", plays=40)
    catalog_artist(conn, "Santana", mbid(30))  # aliases
    conn.commit()


# --- the password kept out of what a failing test prints (as test_gate_fill_pg.py does) ---------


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
    """The bench password is in none of the named texts; a failure names them, never their
    contents."""
    password = password_of(bench)
    if password:
        held = [name for name, text in shown.items() if password in text]
        assert not held, f"the password was shown in: {', '.join(held)}"


def drive(
    gate_fill: ModuleType, capsys: pytest.CaptureFixture[str], bench: str, *args: str
) -> tuple[int, str]:
    """``main(["--dsn", bench, *args])``: its exit code and stdout, checked for the password as
    soon as ``main`` ends, then shown again masked."""
    try:
        code: int = gate_fill.main(["--dsn", bench, *args])
    finally:
        shown = capsys.readouterr()
        no_password_in(bench, stdout=shown.out, stderr=shown.err)
        sys.stdout.write(masked(shown.out, bench))
        sys.stderr.write(masked(shown.err, bench))
    return code, shown.out


# --- fixtures -----------------------------------------------------------------------------------


@pytest.fixture
def gate_fill(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The driver, its live limits leaked to one call a batch: four batches a run here."""
    tool = load_tool("gate_fill")
    real = tool.fill_limits

    def one_call_a_batch(base: Any, *, payoff: int, tail: int) -> Any:
        return replace(real(base, payoff=payoff, tail=tail), batch_calls=1)

    monkeypatch.setattr(tool, "fill_limits", one_call_a_batch)
    return tool


class Network:
    """MusicBrainz behind the transport every real client sends through, each request's
    User-Agent noted as it arrived."""

    def __init__(self, server: MbServer) -> None:
        self.server = server
        self.agents: list[str | None] = []

    def __call__(self, _transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        self.agents.append(request.headers.get("User-Agent"))
        return self.server(request)


@pytest.fixture
def network(
    bench: str,
    process_env: None,
    queue_in_memory: MemoryStorage,
    no_rate_limit: None,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Network]:
    """The network, Huey's queue in memory and empty, the machine-wide clock waiting for
    nothing, and tenacity's waits and D10's pause stepping the rig's clock."""
    queue_in_memory.flush_queue()
    queue_in_memory.flush_schedule()
    observer: Conn = psycopg.connect(bench, row_factory=dict_row, autocommit=True)
    server = MbServer(observer)
    stand_in = Network(server)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", stand_in)
    monkeypatch.setattr(mb_clock, "wait_turn", lambda: None)
    monkeypatch.setattr(cache_fill_tasks, "sleep", server.pause)
    retry = MusicBrainzApiClient._fetch.retry  # type: ignore[attr-defined]
    monkeypatch.setattr(retry, "sleep", server.pause)
    yield stand_in
    observer.close()


def caps_line(out: str) -> str:
    [found] = [text for text in out.splitlines() if text.startswith("caps: ")]
    return found


def records_of(path: Path) -> list[dict[str, Any]]:
    return [json.loads(text) for text in path.read_text(encoding="utf-8").splitlines()]


def after(out: str, first: str, count: int) -> list[str]:
    """The *count* lines after the output's line *first*."""
    lines = out.splitlines()
    at = lines.index(first)
    return lines[at + 1 : at + 1 + count]


TAG_LINES = ("tags (4.1 D24)", "tag new", "tag old", "by tag")


# --- G2, G3, G6: each batch's tag and each record's ---------------------------------------------


def test_crossed_with_the_tries_the_batches_run_each_pair_in_turn(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    network: Network,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    seed(conn)
    path = tmp_path / "outcomes.jsonl"

    code, out = drive(
        gate_fill,
        capsys,
        bench,
        *LIVE,
        "--alternate-retry",
        "--alternate-agent",
        "--outcomes",
        str(path),
    )

    written = path.read_text(encoding="utf-8")
    no_password_in(bench, outcomes_file=written)
    assert code == 0
    assert network.agents == [NEW, NEW, OLD, OLD]
    records = records_of(path)
    assert [(r["attempts"], r["agent"]) for r in records] == [
        (1, "new"),
        (3, "new"),
        (1, "old"),
        (3, "old"),
    ]
    assert caps_line(out).endswith(
        ", 120 minutes a run; the User-Agent alternating new, new, old, old by batch"
    )
    assert mb_client._USER_AGENT == NEW  # the app's tag put back


def test_the_tag_alone_alternates_new_then_old(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    network: Network,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    seed(conn)
    path = tmp_path / "outcomes.jsonl"

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--alternate-agent", "--outcomes", str(path))

    assert code == 0
    assert network.agents == [NEW, OLD, NEW, OLD]
    assert [(r["attempts"], r["agent"]) for r in records_of(path)] == [
        (1, "new"),
        (1, "old"),
        (1, "new"),
        (1, "old"),
    ]
    assert caps_line(out).endswith(
        ", 120 minutes a run; the User-Agent alternating new / old by batch"
    )
    assert mb_client._USER_AGENT == NEW


def test_a_run_without_it_sends_the_new_tag_every_time(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    network: Network,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    seed(conn)
    path = tmp_path / "outcomes.jsonl"

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--alternate-retry", "--outcomes", str(path))

    assert code == 0
    assert network.agents == [NEW] * 4
    assert [r["agent"] for r in records_of(path)] == ["new"] * 4
    assert caps_line(out).endswith(", 120 minutes a run")
    assert not any(text.startswith(TAG_LINES) for text in out.splitlines())


# --- G5: the tag lines --------------------------------------------------------------------------


def test_the_tag_lines_follow_the_tries_lines(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    network: Network,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """(1 try, new) payoff answered; (3 tries, new) the first tail refused, then answered on its
    retry; (1 try, old) the second tail refused; (3 tries, old) the alias search answered."""
    seed(conn)
    network.server.script = [None, "503", None, "503", None]

    code, out = drive(gate_fill, capsys, bench, *LIVE, "--alternate-retry", "--alternate-agent")

    assert code == 0
    lines = out.splitlines()
    first = next(n for n, text in enumerate(lines) if text.startswith("tags (4.1 D24)"))
    assert lines[first - 1].startswith("3 tries: ")  # the tries lines' last
    assert lines[first : first + 7] == [
        f"tags (4.1 D24): new {NEW}, old {OLD}",
        "tag new: 3 requests, 2 answered, 1 refused, 0 skipped; right after an answer: 1, of them"
        " refused 1 (100%)",
        "tag old: 2 requests, 1 answered, 1 refused, 0 skipped; right after an answer: 1, of them"
        " refused 1 (100%)",
        "1 try, tag new: 1 request, 1 answered, 0 refused, 0 skipped; right after an answer: 0,"
        " of them refused 0",
        "3 tries, tag new: 2 requests, 1 answered, 1 refused, 0 skipped; right after an answer:"
        " 1, of them refused 1 (100%)",
        "1 try, tag old: 1 request, 0 answered, 1 refused, 0 skipped; right after an answer: 1,"
        " of them refused 1 (100%)",
        "3 tries, tag old: 1 request, 1 answered, 0 refused, 0 skipped; right after an answer:"
        " 0, of them refused 0",
    ]
    assert lines[first + 7].startswith("re-checks: ")
