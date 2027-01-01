"""What a Credit picks line plays now: the air-play view at the line's latest play (phase 3a PR 3,
SPEC S9), found through the line's own plays.

A line's plays resolve alike except for the format override of the station they aired on, so each
line here has plays on an AOR station, whose format the work overrides, and on a CHR station,
where the master plays: the answer tells which play the read took. Two plays at the same time are
on two logs (``UNIQUE (identity_id, playlist_id, played_at)``); the larger play id is the latest.

The plan test is the guard for the speed, whatever the table sizes, and it needs both its rules:

- No scan uses the ``played_at`` index. Walking the play log backwards by time until one of the
  line's plays turns up took 20 s for ten rarely played lines (7.7 million plays). With full
  sorts disabled and incremental sorts on, the planner takes that index wherever the query lets it.
- Every scan of ``play_events`` is keyed on a line or a play. Reading every play instead (to fence,
  to rank, or to resolve through an unfenced view) is as slow, and never touches that index.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.db.repositories.credit_picks import PgCreditPickRepository
from tests.integration import credit_picks_seed as seed
from tests.integration.credit_picks_seed import Conn
from tests.integration.test_playable_schedule_fence import (
    CONDITIONS,
    PLAYS,
    StatementRecorder,
    outline,
    plan_of,
    walk,
)

pytestmark = pytest.mark.integration

LONG_AGO = datetime(1994, 4, 8, 9, tzinfo=UTC)
LATER = datetime(1994, 4, 9, 9, tzinfo=UTC)
RECENT = datetime(2026, 12, 1, 9, tzinfo=UTC)
LOW_ID = UUID(int=1)
HIGH_ID = UUID(int=2**128 - 1)

BY_TIME = "idx_play_events_played_at"
KEYED = re.compile(r"\b(identity_id|id) = ")


class World:
    """A work with a master and an AOR override, and a log for each of the two stations."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn
        self.work = seed.work(conn, "Lightning Crashes")
        self.master = seed.copy(conn, self.work)
        seed.master(conn, self.work, self.master)
        self.aor_copy = seed.copy(conn, self.work)
        seed.override(conn, self.work, "AOR", self.aor_copy)
        self.aor = self._log(seed.station(conn, "KISW", "AOR"))
        self.chr = self._log(seed.station(conn, "KUBE", "CHR"))

    def _log(self, station_id: UUID) -> UUID:
        row = self._conn.execute(
            """INSERT INTO playlists (name, content_hash, station_id)
               VALUES (%s, %s, %s) RETURNING id""",
            (f"log-{uuid4()}.csv", uuid4().hex, station_id),
        ).fetchone()
        assert row is not None
        return UUID(str(row["id"]))

    def line(self) -> UUID:
        return seed.line(self._conn, "Lightning Crashes", self.master)

    def play(
        self, identity_id: UUID, log: UUID, at: datetime, *, play_id: UUID | None = None
    ) -> None:
        self._conn.execute(
            """INSERT INTO play_events (id, identity_id, playlist_id, played_at)
               VALUES (%s, %s, %s, %s)""",
            (play_id if play_id is not None else uuid4(), identity_id, log, at),
        )


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row) as connection:
        yield connection


@pytest.fixture
def world(conn: Conn) -> World:
    return World(conn)


def plays_now(conn: Conn, *identity_ids: UUID) -> dict[UUID, tuple[UUID | None, str | None]]:
    shown = PgCreditPickRepository(conn).lines_shown(identity_ids)
    return {i: (s.plays_now_file_id, s.plays_now_source) for i, s in shown.items()}


def test_a_line_that_last_played_long_ago_shows_its_own_latest_play(
    conn: Conn, world: World
) -> None:
    """Another line's newer plays don't stand in for it, and its older play doesn't win, though
    each line's older play has the larger id."""
    ended_on_chr, ended_on_aor, current = world.line(), world.line(), world.line()
    world.play(ended_on_chr, world.aor, LONG_AGO, play_id=UUID(int=11))
    world.play(ended_on_chr, world.chr, LATER, play_id=UUID(int=1))
    world.play(ended_on_aor, world.chr, LONG_AGO, play_id=UUID(int=12))
    world.play(ended_on_aor, world.aor, LATER, play_id=UUID(int=2))
    world.play(current, world.chr, LONG_AGO, play_id=UUID(int=13))
    world.play(current, world.aor, RECENT, play_id=UUID(int=3))

    assert plays_now(conn, ended_on_chr, ended_on_aor, current) == {
        ended_on_chr: (world.master, "master"),
        ended_on_aor: (world.aor_copy, "override"),
        current: (world.aor_copy, "override"),
    }


def test_a_line_with_no_plays_is_shown_playing_nothing(conn: Conn, world: World) -> None:
    silent, played = world.line(), world.line()
    world.play(played, world.chr, RECENT)

    shown = PgCreditPickRepository(conn).lines_shown([silent, played])

    assert set(shown) == {silent, played}
    assert (shown[silent].plays, shown[silent].work_id) == (0, world.work)
    assert (shown[silent].plays_now_file_id, shown[silent].plays_now_source) == (None, None)
    assert (shown[played].plays_now_file_id, shown[played].plays_now_source) == (
        world.master,
        "master",
    )


def test_the_larger_play_id_wins_a_tie_on_played_at(conn: Conn, world: World) -> None:
    """Either way round, so neither the station nor the insert order can be what decides."""
    chr_wins, aor_wins = world.line(), world.line()
    low, high = sorted((uuid4(), uuid4()))
    world.play(chr_wins, world.chr, LATER, play_id=HIGH_ID)
    world.play(chr_wins, world.aor, LATER, play_id=LOW_ID)
    world.play(aor_wins, world.chr, LATER, play_id=low)
    world.play(aor_wins, world.aor, LATER, play_id=high)

    assert plays_now(conn, chr_wins, aor_wins) == {
        chr_wins: (world.master, "master"),
        aor_wins: (world.aor_copy, "override"),
    }


def test_the_read_looks_up_only_the_lines_own_plays(conn: Conn, world: World) -> None:
    line = world.line()
    world.play(line, world.chr, LONG_AGO)
    recorder = StatementRecorder(conn)
    PgCreditPickRepository(cast(Conn, recorder)).lines_shown([line])
    conn.execute("SELECT set_config('enable_sort', 'off', true)")
    conn.execute("SELECT set_config('enable_incremental_sort', 'on', true)")
    named = conn.execute("SELECT to_regclass(%s) IS NOT NULL AS found", (BY_TIME,)).fetchone()
    assert named is not None and named["found"], f"{BY_TIME} is gone: name its successor here"

    plans = [plan_of(conn, query, params) for query, params in recorder.statements]

    scans = [(n, plan) for plan in plans for n in walk(plan) if n.get("Relation Name") == PLAYS]
    assert scans, "the read no longer reads play_events"
    for plan in plans:
        assert BY_TIME not in {n.get("Index Name") for n in walk(plan)}, outline(plan)
    for scan, plan in scans:
        keys = " ".join(str(scan.get(condition, "")) for condition in CONDITIONS)
        assert KEYED.search(keys), "a scan reads every play:\n" + outline(plan)
