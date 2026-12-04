"""The D4-capped fill driver (``scripts/gate_fill.py``) through the fill's real tasks on the bench
database; ``test_gate_fill.py`` is its half with no database.

The fill runs as the app runs it: its start task, then each batch it queues, in process
(``call_local``), its SQL, and the real ``MusicBrainzApiClient`` the batch builds. Only the network
is a stand-in: the rig's ``MbServer`` answers behind ``httpx.HTTPTransport``, the transport every
real client sends through, and the driver's guard sits in front of it. The machine-wide clock is
skipped (``no_rate_limit``), and Huey's queue is in memory (``queue_in_memory``), so a hand-off
that got past the driver would show there.

One seed gives each tier one item: a name's payoff and tail pairs, an untagged file with a joiner
(C68), a manual featuring name (C18), a queued pair (confirmations), a file whose release names its
recording (work links) and the catalog's one MBID (aliases).

- **Live:** only payoff's, tail's and the alias step's searches go out, in tier order, through the
  real client (the app's User-Agent, one turn on the machine-wide clock a request); the zeroed
  tiers make no call; ``--payoff`` and ``--tail`` are the run's caps; nothing reaches a queue; a
  re-check is counted and saved, never run; the bench password is in none of the driver's output
  or its ``--out``; every patch the driver made is put back, after a clean run and a failed one.
- **The guard on a real run:** with a cap leaked and the plan check off, a later batch's release
  lookup is refused before the network and the run stops.
- **Report:** per tier calls, refused, skipped, requests and answered from cache; D14's lines;
  mb_cache rows added since the run started, by key prefix; the tail's calls across runs; each
  tier's work left. Alone, it asks nothing and writes nothing, from the command line too (S10).
- **Smoke:** every tier at 0: one batch, "nothing to fill", no request; its guard refuses any.
- **Zero checks:** a leaked cap is refused at the plan, before any request; a zeroed tier's call in
  a batch stops the run after that batch.
- **The tail's room:** the tail's total counts every earlier fill run's tail calls on the copy, a
  swept Ctrl-C row's included with one more for the call it killed, and bounds each failed
  batch's; another task's failed rows count for nothing.
- A run already in progress is not started, and the refusal names the safe recovery.

The bench DSN carries the test password, so it is kept out of what a failing test prints: the
``bench`` fixture here is a ``MaskedDsn``, whose repr (what pytest shows for each frame's arguments
and in an assert's values) has the password masked; and the driver's output is checked for the
password as soon as it is read, then shown again masked. A frame that holds a plain copy of the
DSN (inside psycopg, say, or the driver) can still print it, and so can the text diff of an assert
that compares the DSN itself (no test here makes one).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from huey.storage import MemoryStorage
from psycopg import sql as pg_sql
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from backend.domain.enums import FillTier
from backend.services import mb_clock
from backend.services.cache_fill_constants import FILL_LIMITS
from backend.services.mb_client import _USER_AGENT
from tests.integration.cache_fill_rig import (
    Asked,
    MbServer,
    Name,
    catalog_artist,
    confirmation,
    library_file,
    line,
    link,
    log_name,
    nonzero,
    status_of,
)
from tests.integration.work_link_seed import recording_mbid, release_mbid, song
from tests.scripts.gate_world import load_tool, run_guarded

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration

T0 = datetime(2026, 11, 22, 9, tzinfo=UTC)


def mbid(n: int) -> str:
    return f"{n:08x}-0000-4000-8000-000000000000"


PAYOFF = Asked("name_title", ("HEART",), "Barracuda")
TAIL = Asked("name_title", ("HEART",), "Magic Man")
ALIASES = Asked("aliases", mbids=frozenset({mbid(30)}))
C68 = Asked("name_title", ("Simon", "Garfunkel"), "The Boxer")
LIVE = ["--live", "--payoff", "10", "--tail", "10"]


@dataclass(frozen=True)
class Seeded:
    heart: Name


def seed_every_tier(conn: Conn) -> Seeded:
    """One item a tier, as ``test_cache_fill_tiers_pg.py`` seeds each; committed."""
    heart = log_name(conn, "HEART")
    line(conn, heart, "Barracuda", plays=5)  # payoff: a present file holds the title
    library_file(conn, "Barracuda", mbids=[mbid(1)])
    line(conn, heart, "Magic Man", plays=50)  # tail: no file holds it
    library_file(conn, "The Boxer", artist="Simon & Garfunkel")  # C68: untagged, a joiner
    santana = catalog_artist(conn, "Santana", mbid(30))  # aliases: the catalog's one MBID
    featuring = log_name(conn, "SANTANA FT. ROB THOMAS", "manual_matched")  # C18
    link(conn, featuring, santana, origin="manual")
    line(conn, featuring, "Smooth", plays=9)
    confirmation(conn, log_name(conn, "KANSAS"), "Dust in the Wind", T0)  # confirmations
    song(conn, "Linked Song", recording_mbid(1), release_mbid(1))  # work links
    conn.commit()
    return Seeded(heart)


def password_of(dsn: str) -> str | None:
    password = psycopg.conninfo.conninfo_to_dict(dsn).get("password")
    return None if password is None else str(password)


def masked(text: str, dsn: str) -> str:
    """*text* with *dsn*'s password masked."""
    password = password_of(dsn)
    return text.replace(password, "***") if password else text


class MaskedDsn(str):
    """A DSN whose repr masks its password: pytest prints each frame's arguments, and an
    assert's values, with repr."""

    __slots__ = ()

    def __repr__(self) -> str:
        return repr(masked(str(self), self))


@pytest.fixture
def bench(bench: str) -> MaskedDsn:
    """The conftest's bench database, its DSN masked wherever pytest shows it; ``conn``,
    ``server`` and every test here take this one."""
    return MaskedDsn(bench)


@pytest.fixture
def gate_fill() -> ModuleType:
    return load_tool("gate_fill")


@dataclass
class Network(MbServer):
    """The rig's MusicBrainz, keeping each request's User-Agent too."""

    agents: list[str] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.agents.append(request.headers.get("User-Agent", ""))
        return super().__call__(request)


@pytest.fixture
def server(bench: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Network]:
    """MusicBrainz, behind the transport every real client sends through."""
    observer: Conn = psycopg.connect(bench, row_factory=dict_row, autocommit=True)
    stand_in = Network(observer)

    def network(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        return stand_in(request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", network)
    yield stand_in
    observer.close()


@pytest.fixture
def queue(process_env: None, queue_in_memory: MemoryStorage, no_rate_limit: None) -> MemoryStorage:
    """Huey's queue in memory and empty; the driver's process environment put back after it."""
    queue_in_memory.flush_queue()
    queue_in_memory.flush_schedule()
    return queue_in_memory


def queued(queue: MemoryStorage) -> int:
    """What reached Huey: queued or scheduled."""
    return int(queue.queue_size()) + int(queue.schedule_size())


def fill_rows(conn: Conn) -> list[dict[str, Any]]:
    """The fill's progress rows, oldest first: status and progress_data."""
    conn.rollback()
    rows = conn.execute(
        """SELECT status, progress_data FROM progress_tracking
           WHERE task_type = 'mb_cache_fill' ORDER BY started_at, updated_at"""
    ).fetchall()
    return [{"status": r["status"], **dict(r["progress_data"])} for r in rows]


def fill_row(
    conn: Conn,
    *,
    run: str | None,
    status: str,
    progress: dict[str, Any],
    at: datetime,
    task_type: str = "mb_cache_fill",
) -> str:
    """A batch's row of an earlier run, as the task leaves it (a FAILED row has no run); or,
    given *task_type*, another task's row. Returns its task id."""
    data = progress if run is None else {"run_started_at": run, **progress}
    task_id = f"{task_type}:{uuid4()}"
    conn.execute(
        """INSERT INTO progress_tracking
               (task_id, task_type, status, progress_data, started_at, updated_at)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (task_id, task_type, status, Jsonb(data), at, at),
    )
    return task_id


def every_table(conn: Conn) -> dict[str, str]:
    """Each table's rows, hashed: the same before and after means nothing was written."""
    conn.rollback()
    tables = [
        r["tablename"]
        for r in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
        ).fetchall()
    ]
    hashed: dict[str, str] = {}
    for table in tables:
        row = conn.execute(
            pg_sql.SQL(
                "SELECT md5(coalesce(string_agg(t::text, '|' ORDER BY t::text), '')) AS h FROM {} t"
            ).format(pg_sql.Identifier(table))
        ).fetchone()
        assert row is not None
        hashed[table] = str(row["h"])
    conn.rollback()
    return hashed


def leaking(gate_fill: ModuleType, tier: FillTier, cap: int, **changes: Any) -> Any:
    """``gate_fill.fill_limits`` with *tier*'s cap left at the app's *cap*: a leak to catch."""
    real = gate_fill.fill_limits

    def leaked(base: Any, *, payoff: int, tail: int) -> Any:
        limits = real(base, payoff=payoff, tail=tail)
        return replace(limits, caps={**limits.caps, tier: cap}, **changes)

    return leaked


def plan_check_off(gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The driver's plan check, let by and recorded: each plan it was asked about."""
    asked: list[Any] = []

    def let_by(plan: Any, _zeroed: Any) -> None:
        asked.append(plan)

    monkeypatch.setattr(gate_fill, "refuse_zeroed_plan", let_by)
    return asked


def patch_points() -> dict[str, Any]:
    """What the driver may patch while it runs; it must put each back as it was."""
    from backend.tasks import cache_fill_tasks
    from backend.tasks.cue_huey_app import cue_huey
    from backend.tasks.huey_app import huey

    names = ("FILL_LIMITS", "plan_run", "run_batch", "MusicBrainzApiClient", "rematch_names_task")
    return {
        **{f"cache_fill_tasks.{name}": getattr(cache_fill_tasks, name) for name in names},
        "huey.enqueue": huey.enqueue,
        "huey.pending": huey.pending,
        "cue_huey.enqueue": cue_huey.enqueue,
        "HTTPTransport.handle_request": httpx.HTTPTransport.handle_request,
        "mb_clock.wait_turn": mb_clock.wait_turn,
    }


def ran(done: subprocess.CompletedProcess[str]) -> tuple[int, str, str]:
    """A run's code and output, without its arguments: they hold the bench DSN, and a failed
    assert on the run itself would print them."""
    return done.returncode, done.stdout, done.stderr


def no_password_in(bench: str, **shown: str) -> None:
    """The bench DSN's password (the test one, which the dev default carries) is in none of the
    named texts. A failure names the texts that held it, never their contents; so it runs before
    any assert that could print raw output."""
    password = password_of(bench)
    if password:
        held = [name for name, text in shown.items() if password in text]
        assert not held, f"the password was shown in: {', '.join(held)}"


def checked_output(capsys: pytest.CaptureFixture[str], bench: str) -> str:
    """The driver's output so far, read and checked for the password, then shown again (masked,
    though the check found nothing to mask) so a failed test's captured output still holds it.
    Returns its stdout."""
    shown = capsys.readouterr()
    no_password_in(bench, stdout=shown.out, stderr=shown.err)
    sys.stdout.write(masked(shown.out, bench))
    sys.stderr.write(masked(shown.err, bench))
    return shown.out


def drive(
    gate_fill: ModuleType, capsys: pytest.CaptureFixture[str], bench: str, *args: str
) -> tuple[int, str]:
    """``main(["--dsn", bench, *args])``: its exit code and stdout. Its output is checked for
    the password as soon as ``main`` ends, however it ends, before any assert can show it."""
    try:
        code: int = gate_fill.main(["--dsn", bench, *args])
    finally:
        out = checked_output(capsys, bench)
    return code, out


# --- live ---------------------------------------------------------------------------------------


def test_a_live_run_asks_only_payoff_tail_and_alias_searches(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: Network,
    queue: MemoryStorage,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    seeded = seed_every_tier(conn)
    rechecks = tmp_path / "rechecks.json"
    turns: list[None] = []
    monkeypatch.setattr(mb_clock, "wait_turn", lambda: turns.append(None))
    before = patch_points()

    code, _out = drive(gate_fill, capsys, bench, *LIVE, "--out", str(rechecks))

    saved = rechecks.read_text(encoding="utf-8") if rechecks.exists() else ""
    no_password_in(bench, out_file=saved)
    assert code == 0
    # Tier order; no C68, C18 or confirmation search and no release lookup went out.
    assert server.requests == [PAYOFF, TAIL, ALIASES]
    # The real client sent them: the app's User-Agent, with no address in it, and one turn on
    # the machine-wide clock a request (no timer of the driver's own).
    assert server.agents == [_USER_AGENT] * 3
    assert "@" not in _USER_AGENT
    assert len(turns) == 3
    [row] = fill_rows(conn)
    assert (row["status"], row["ended"], row["requests"]) == ("completed", "done", 3)
    assert nonzero(row["calls"]) == {"payoff": 1, "tail": 1, "aliases": 1}
    assert queued(queue) == 0  # nothing reached a queue
    # The run's re-checks are counted and their names saved, never run: HEART is still in review.
    assert status_of(conn, seeded.heart) == "needs_review"
    assert json.loads(saved)["names"] == [seeded.heart.normalized]
    assert patch_points() == before  # every patch put back after a clean run


@pytest.mark.parametrize(
    ("payoff", "tail", "asked"),
    [
        pytest.param(1, 0, [PAYOFF, ALIASES], id="payoff-only"),
        pytest.param(0, 1, [TAIL, ALIASES], id="tail-only"),
        pytest.param(0, 0, [ALIASES], id="aliases-only"),  # aliases are uncapped
    ],
)
def test_a_live_runs_caps_are_its_payoff_and_tail(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: Network,
    queue: MemoryStorage,
    capsys: pytest.CaptureFixture[str],
    payoff: int,
    tail: int,
    asked: list[Asked],
) -> None:
    seed_every_tier(conn)

    code, _out = drive(
        gate_fill, capsys, bench, "--live", "--payoff", str(payoff), "--tail", str(tail)
    )

    assert code == 0
    assert server.requests == asked


def test_a_live_runs_report_reads_each_tier_and_the_tails_room(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: Network,
    queue: MemoryStorage,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed_every_tier(conn)
    assert drive(gate_fill, capsys, bench, *LIVE)[0] == 0

    report = gate_fill.read_report(bench)

    one = gate_fill.TierLine(calls=1, refused=0, skipped=0, requests=1, from_cache=0)
    none = gate_fill.TierLine(calls=0, refused=0, skipped=0, requests=0, from_cache=0)
    assert report.tiers == {
        "payoff": one,
        "c68": none,
        "c18": none,
        "confirmations": none,
        "work_links": none,
        "tail": one,
        "aliases": one,
    }
    assert (report.requests, report.from_cache) == (3, 0)
    assert set(report.d14) == {"run", "payoff", "tail", "aliases"}
    assert not any(ratios.needs_a_look for ratios in report.d14.values())
    assert report.cache_added == {"recording-name-title": 2, "artist-aliases": 1}
    assert (report.tail_used, report.tail_left, report.uncounted_batches) == (1, 4_099, 0)
    assert {tier: (w.keys, w.requests) for tier, w in report.work_left.items()} == {
        "payoff": (0, 0),
        "c68": (1, 1),
        "c18": (1, 1),
        "confirmations": (1, 1),
        "work_links": (1, 1),
        "tail": (0, 0),
        "aliases": (0, 0),
    }
    assert (report.last["status"], report.last["ended"]) == ("completed", "done")


# --- the report alone ---------------------------------------------------------------------------


def test_the_report_alone_asks_nothing_and_writes_nothing(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: Network,
    queue: MemoryStorage,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed_every_tier(conn)
    progress = {
        "calls": {"payoff": 40, "tail": 60},
        "failed": {"tail": 45},
        "skipped": {},
        "requests": 100,
        "detail": "tail, 60 of 60 (cap 4,100), 45 failed",
        "ended": "done",
        "cut_off": False,
        "next_batch": False,
    }
    fill_row(conn, run="2026-12-01T10:00:00+00:00", status="completed", progress=progress, at=T0)
    conn.commit()
    before = every_table(conn)

    code, out = drive(gate_fill, capsys, bench, "--report")

    assert code == 0
    assert server.requests == []
    assert every_table(conn) == before
    assert queued(queue) == 0
    assert "needs a look" in out
    report = gate_fill.read_report(bench)
    assert report.tiers["tail"] == gate_fill.TierLine(
        calls=60, refused=45, skipped=0, requests=60, from_cache=0
    )
    # The tail's total counts calls, refused ones too, as the run's caps do.
    assert (report.tail_used, report.tail_left) == (60, 4_040)
    assert report.d14["payoff"].needs_a_look is False
    assert report.d14["tail"].needs_a_look is True  # 15 answers for 60 requests, 75% refused
    assert report.d14["run"].needs_a_look is True  # 55 answers for 100 requests, 45% refused


@pytest.mark.slow
def test_the_report_and_the_smoke_run_from_the_command_line_on_the_named_copy_only(
    conn: Conn, bench: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S10: under ``gate_guard.py``, with DATABASE_URL naming the decoy and every proxy a dead
    port, the driver opens the named copy only, imports no test code, and sends nothing."""
    seed_every_tier(conn)
    progress = {"calls": {"payoff": 2, "tail": 7}, "requests": 9, "ended": "done"}
    fill_row(conn, run="2026-12-01T10:00:00+00:00", status="completed", progress=progress, at=T0)
    conn.commit()
    before = every_table(conn)
    for proxy in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        for name in (proxy, proxy.lower()):  # httpx reads either case
            monkeypatch.setenv(name, "http://127.0.0.1:9")  # nothing listens: a request fails
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)

    code, out, err = ran(run_guarded(bench, "gate_fill.py", "--dsn", bench, "--report"))

    no_password_in(bench, stdout=out, stderr=err)  # first: the asserts below may print both
    assert code == 0, err[-3000:]
    assert re.search(r"\b4,093\b", out)  # the tail's room: 4,100 less 7
    assert every_table(conn) == before

    code, out, err = ran(run_guarded(bench, "gate_fill.py", "--dsn", bench, "--smoke"))

    no_password_in(bench, stdout=out, stderr=err)
    assert code == 0, err[-3000:]
    assert [(row["status"], row.get("detail")) for row in fill_rows(conn)] == [
        ("completed", None),
        ("completed", "nothing to fill"),
    ]


# --- smoke --------------------------------------------------------------------------------------


def test_the_smoke_asks_nothing_and_ends_with_nothing_to_fill(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: Network,
    queue: MemoryStorage,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed_every_tier(conn)
    before = patch_points()

    code, _out = drive(gate_fill, capsys, bench, "--smoke")

    assert code == 0
    assert patch_points() == before  # every patch put back after the smoke
    assert server.requests == []
    [row] = fill_rows(conn)
    assert (row["status"], row["detail"], row["ended"], row["requests"]) == (
        "completed",
        "nothing to fill",
        "done",
        0,
    )
    assert nonzero(row["calls"]) == {}
    assert queued(queue) == 0


def test_the_smokes_guard_refuses_any_request_on_the_task_path(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: Network,
    queue: MemoryStorage,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed_every_tier(conn)
    leaked = gate_fill.fill_limits(FILL_LIMITS, payoff=10, tail=10)
    monkeypatch.setattr(gate_fill, "smoke_limits", lambda _base: leaked)
    checked = plan_check_off(gate_fill, monkeypatch)
    before = patch_points()

    code, _out = drive(gate_fill, capsys, bench, "--smoke")

    assert code == 1
    assert checked  # the plan check was asked and let the leak by: the guard is what's left
    assert server.requests == []  # refused before the network
    assert [row["status"] for row in fill_rows(conn)] == ["failed"]
    assert patch_points() == before  # every patch put back after a smoke that failed


# --- zero checks --------------------------------------------------------------------------------


def test_a_leaked_cap_is_refused_at_the_plan_before_any_request(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: Network,
    queue: MemoryStorage,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed_every_tier(conn)
    monkeypatch.setattr(gate_fill, "fill_limits", leaking(gate_fill, FillTier.C68, 300))
    before = patch_points()

    code, out = drive(gate_fill, capsys, bench, *LIVE)

    assert code == 1
    assert server.requests == []
    assert [row["status"] for row in fill_rows(conn)] == ["failed"]
    assert re.search(r"(?im)^stopped\b.*\bc68\b", out)  # the stop names it
    assert patch_points() == before  # every patch put back after a run that failed


def test_a_zeroed_tiers_call_in_a_batch_stops_the_run(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: Network,
    queue: MemoryStorage,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed_every_tier(conn)
    monkeypatch.setattr(
        gate_fill, "fill_limits", leaking(gate_fill, FillTier.C68, 300, batch_calls=2)
    )
    checked = plan_check_off(gate_fill, monkeypatch)
    before = patch_points()

    code, _out = drive(gate_fill, capsys, bench, *LIVE)

    assert code == 1
    assert checked
    assert server.requests == [PAYOFF, C68]  # no later batch: the tail and aliases never went out
    assert [row["status"] for row in fill_rows(conn)] == ["failed"]
    assert queued(queue) == 0
    assert patch_points() == before  # every patch put back after the zero check's stop


def test_the_live_guard_stops_a_later_batchs_release_lookup(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: Network,
    queue: MemoryStorage,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Work links' cap leaked, the plan check off and a call a batch: batch 1 is the payoff's
    search; batch 2's release lookup is refused by the guard before the network, and the run
    stops there (the tail's search and the alias step's never go out)."""
    seed_every_tier(conn)
    leaked = leaking(gate_fill, FillTier.WORK_LINKS, 3_000, batch_calls=1)
    monkeypatch.setattr(gate_fill, "fill_limits", leaked)
    checked = plan_check_off(gate_fill, monkeypatch)
    before = patch_points()

    code, out = drive(gate_fill, capsys, bench, *LIVE)

    assert code == 1
    assert checked
    assert server.requests == [PAYOFF]
    assert [row["status"] for row in fill_rows(conn)] == ["completed", "failed"]
    assert re.search(r"(?im)^stopped\b.*/ws/2/release/", out)
    assert queued(queue) == 0
    assert patch_points() == before  # every patch put back after a batch that failed


# --- the tail's room ----------------------------------------------------------------------------


def test_the_tails_room_counts_every_earlier_run(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: Network,
    queue: MemoryStorage,
    capsys: pytest.CaptureFixture[str],
) -> None:
    earlier, later = "2026-11-30T10:00:00+00:00", "2026-12-01T10:00:00+00:00"
    # A run's rows are cumulative: its last row holds the run's calls.
    fill_row(conn, run=earlier, status="completed", progress={"calls": {"tail": 1_000}}, at=T0)
    fill_row(
        conn,
        run=earlier,
        status="completed",
        progress={"calls": {"payoff": 9, "tail": 3_000}},
        at=T0 + timedelta(minutes=2),
    )
    fill_row(
        conn,
        run=later,
        status="completed",
        progress={"calls": {"tail": 300}},
        at=T0 + timedelta(days=1),
    )
    fill_row(  # stopped with Ctrl-C and swept to failed: its counts are kept and count, and
        conn,  # its run gets one more, the call in flight when it was killed: 501
        run=later,
        status="failed",
        progress={"calls": {"tail": 500}},
        at=T0 + timedelta(days=1, minutes=2),
    )
    fill_row(  # a batch that failed keeps no counts: its 3 calls so far and 1 in flight, at most
        conn,
        run=None,
        status="failed",
        progress={"processed": 3, "total": 100, "error": "boom"},
        at=T0 + timedelta(days=1, minutes=4),
    )
    fill_row(  # another task's failed row, the same shape (one copied over from dev): no count
        conn,
        run=None,
        status="failed",
        progress={"processed": 50, "total": 100, "error": "boom"},
        at=T0 + timedelta(days=1, minutes=6),
        task_type="mb_enrichment",
    )
    conn.commit()

    try:
        with pytest.raises(SystemExit) as refused:
            gate_fill.main(["--dsn", bench, "--live", "--payoff", "0", "--tail", "596"])
    finally:  # checked however main ended: refused, returned, or raised something else
        checked_output(capsys, bench)

    message = str(refused.value)
    no_password_in(bench, message=message)
    assert re.search(r"3,505 of 4,100 .*595 left", message)  # 3,000 + 501 + 4
    assert server.requests == []
    assert len(fill_rows(conn)) == 5  # no run started
    report = gate_fill.read_report(bench)
    assert (report.tail_used, report.tail_left, report.uncounted_batches) == (3_505, 595, 1)
    assert drive(gate_fill, capsys, bench, "--live", "--payoff", "0", "--tail", "595")[0] == 0
    assert server.requests == []


def test_a_run_in_progress_is_not_started(
    gate_fill: ModuleType,
    conn: Conn,
    bench: str,
    server: Network,
    queue: MemoryStorage,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A run stopped with Ctrl-C leaves its RUNNING row, and nothing sweeps the copy. The refusal
    names the row and the safe recovery, marking it failed: that keeps its counts in the tail's
    ledger with one more for the call it killed. A DELETE would drop its calls (up to a batch),
    and marking it completed would drop that one."""
    seed_every_tier(conn)
    running = fill_row(
        conn,
        run="2026-12-01T10:00:00+00:00",
        status="running",
        progress={"calls": {"tail": 40}},
        at=T0,
    )
    conn.commit()

    code, out = drive(gate_fill, capsys, bench, *LIVE)

    assert code == 1
    assert server.requests == []
    assert [row["status"] for row in fill_rows(conn)] == ["running"]
    assert "did not start" in out
    assert running in out
    assert re.search(r"(?i)\bmark\b[^\n]*\bfailed\b", out)

    conn.execute("UPDATE progress_tracking SET status = 'failed' WHERE task_id = %s", (running,))
    conn.commit()  # the recovery, as the refusal names it

    assert gate_fill.read_report(bench).tail_used == 41  # its 40, and the call it killed
    code, _out = drive(gate_fill, capsys, bench, "--live", "--payoff", "0", "--tail", "0")
    assert code == 0
    assert server.requests == [ALIASES]
