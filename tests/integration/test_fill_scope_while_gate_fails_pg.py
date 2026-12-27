"""While the link gate fails, the cache fill searches pending names too (artist model phase 4.3,
the costs PR, COST-1; Lance 2026-12-24: "Follow-up PR"; AUD-R091, AUD-R120), on PostgreSQL.

While the harness gate fails (``link_gate.harness_passed`` at the thresholds the artist task
builds from the settings), the artist stage writes nothing and its names stay pending
(AUD-R120). A re-check rewinds the names it takes to pending, so they left the fill's payoff and
tail for good, and the linker never got the searches it reads (phase-4-3-pr1-build-check.md,
COST-1). So while the gate fails, payoff and tail take pending names as well as names in review
or auto rejected, in the same order. While it passes, pending names wait for the artist stage,
as AUD-R091 has it. A manually rejected name is searched in neither case (AUD-R029).

The gate fails when its newest report failed, when that report was made at other thresholds,
or when there is no report.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.services import link_gate
from tests.integration.cache_fill_rig import Asked, Conn, Fill, library_file, line, log_name
from tests.linker_rig import pin_link_gate, task_thresholds

pytestmark = pytest.mark.integration

BOTH = [
    Asked("name_title", ("STYX",), "Renegade"),  # payoff, by plays: the pending name's
    Asked("name_title", ("HEART",), "Barracuda"),  # the name in review's
    Asked("name_title", ("STYX",), "Come Sail Away"),  # tail: no file holds it
]
IN_REVIEW_ONLY = [Asked("name_title", ("HEART",), "Barracuda")]


def mbid(n: int) -> str:
    return f"{n:08x}-0000-4000-8000-000000000000"


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row) as connection:
        yield connection


@pytest.fixture
def fill(conn: Conn, migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Fill]:
    rig = Fill(conn, migrated_db, monkeypatch)
    yield rig
    rig.close()


def _seed(conn: Conn) -> None:
    """HEART in review, STYX pending (as a re-check leaves it) and REO manually rejected, each
    with a title a present file holds; STYX also plays a title no file holds."""
    heart = log_name(conn, "HEART")
    styx = log_name(conn, "STYX", "pending")
    reo = log_name(conn, "REO SPEEDWAGON", "manual_rejected")
    line(conn, heart, "Barracuda", plays=5)
    line(conn, styx, "Renegade", plays=20, status="pending")
    line(conn, styx, "Come Sail Away", plays=40, status="pending")
    line(conn, reo, "Keep On Loving You", plays=60, status="manual_rejected")
    library_file(conn, "Barracuda", mbids=[mbid(1)])
    library_file(conn, "Renegade", mbids=[mbid(2)])
    library_file(conn, "Keep On Loving You", mbids=[mbid(3)])


def _failed_report(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    pin_link_gate(monkeypatch, folder, task_thresholds(), passed=False)


def _other_thresholds(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    made_at = replace(task_thresholds(), common_acts=task_thresholds().common_acts + 1)
    pin_link_gate(monkeypatch, folder, made_at, passed=True)


def _no_report(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    folder.mkdir(parents=True)
    monkeypatch.setattr(link_gate, "REPORTS", folder)


@pytest.mark.parametrize(
    "gate_fails", [_failed_report, _other_thresholds, _no_report], ids=lambda f: f.__name__[1:]
)
def test_while_the_gate_fails_payoff_and_tail_take_pending_names(
    conn: Conn,
    fill: Fill,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    gate_fails: Callable[[pytest.MonkeyPatch, Path], None],
) -> None:
    gate_fails(monkeypatch, tmp_path / "reports")
    assert not link_gate.harness_passed(task_thresholds())
    _seed(conn)

    fill.run()

    assert fill.server.asked("name_title") == BOTH


def test_while_the_gate_passes_pending_names_wait_for_the_artist_stage(
    conn: Conn, fill: Fill, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A control: this passes before the change too, and must still pass after it."""
    pin_link_gate(monkeypatch, tmp_path / "reports", task_thresholds(), passed=True)
    assert link_gate.harness_passed(task_thresholds())
    _seed(conn)

    fill.run()

    assert fill.server.asked("name_title") == IN_REVIEW_ONLY
