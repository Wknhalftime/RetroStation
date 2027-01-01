"""When and where a version text was first played (versions phase 2b PR 3, SPEC S7): the earliest
play, in a station's log, of the lines that carry the text, found through each line's own plays.

Two plays at the same time are in two logs (``UNIQUE (identity_id, playlist_id, played_at)``);
the first call letters in the alphabet win. Both variants of the read are asked every question:
every work (the Unmapped versions page) and the scoped one (the work page, the counts).

The plan test is the guard for the speed: walking the play log by ``played_at`` until one of the
line's plays turned up took about a second a line (7.7 million plays), so the Unmapped versions
page never answered. With sorts disabled the planner takes that index wherever the query lets
it, whatever the table sizes. Each scan of ``play_events`` must also have a condition on the
line's identity; a Filter counts, because a tiny table may be scanned that way.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import cast

import psycopg
import pytest
from psycopg.rows import dict_row

from backend.db.repositories.version_entries import PgVersionEntryRepository
from tests.integration.test_playable_schedule_fence import (
    CONDITIONS,
    PLAYS,
    StatementRecorder,
    outline,
    plan_of,
    walk,
)
from tests.routers import version_pages_seed as seed
from tests.routers.version_pages_seed import Conn

pytestmark = pytest.mark.integration

EARLY = datetime(1994, 4, 8, 9, tzinfo=UTC)
LATER = datetime(1994, 4, 9, 9, tzinfo=UTC)
RECENT = datetime(2026, 12, 1, 9, tzinfo=UTC)

BY_TIME = "idx_play_events_played_at"
BY_LINE = re.compile(r"\bidentity_id = ")

type First = tuple[date | None, str | None]


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row) as connection:
        yield connection


def first_plays(conn: Conn, work_id: str) -> dict[str, First]:
    """Each of the work's texts -> its first play's day and station, the same by both variants."""
    repo = PgVersionEntryRepository(conn)
    every, scoped = (
        {r.version_text: (r.first_seen, r.first_station) for r in rows if r.work_id == work_id}
        for rows in (repo.entry_rows(None), repo.entry_rows([work_id]))
    )
    assert every == scoped
    return every


def test_a_line_that_first_played_late_shows_its_own_first_play(conn: Conn) -> None:
    """Another line's earlier plays don't stand in for it, and its later play doesn't win."""
    work = seed.work(conn)
    copy = seed.file(conn, work)
    old, late = (seed.line(conn, f"Enter Sandman ({v})", copy) for v in ("Live", "Demo"))
    seed.plays(conn, old, seed.station(conn, "KISW"), EARLY, RECENT)
    seed.plays(conn, late, seed.station(conn, "KUBE"), RECENT)
    seed.plays(conn, late, seed.station(conn, "WXRT"), LATER)

    assert first_plays(conn, work) == {
        "live": (EARLY.date(), "KISW"),
        "demo": (LATER.date(), "WXRT"),
    }


def test_the_first_call_letters_win_a_tie_on_played_at(conn: Conn) -> None:
    """Either way round, so neither the insert order nor the log can be what decides; the
    station that loses is created first, so reading the stations in order can't either."""
    work = seed.work(conn)
    copy = seed.file(conn, work)
    wxrt, kisw = seed.station(conn, "WXRT"), seed.station(conn, "KISW")
    one, other = (seed.line(conn, f"Enter Sandman ({v})", copy) for v in ("Live", "Demo"))
    for line, stations in ((one, (kisw, wxrt)), (other, (wxrt, kisw))):
        for station in stations:
            seed.plays(conn, line, station, EARLY)

    assert first_plays(conn, work) == {
        "live": (EARLY.date(), "KISW"),
        "demo": (EARLY.date(), "KISW"),
    }


def test_a_text_on_several_lines_takes_the_earliest_of_them(conn: Conn) -> None:
    """The earliest play of any line, and the first call letters when two lines tie, whichever
    of the two was written first."""
    work = seed.work(conn)
    copy = seed.file(conn, work)
    wxrt, kisw = seed.station(conn, "WXRT"), seed.station(conn, "KISW")
    for version, *lines in (
        ("Live", (wxrt, EARLY), (kisw, LATER)),
        ("Demo", (wxrt, EARLY), (kisw, EARLY)),
        ("Acoustic", (kisw, EARLY), (wxrt, EARLY)),
    ):
        for station, played_at in lines:
            line = seed.line(conn, f"Enter Sandman ({version})", copy)
            seed.plays(conn, line, station, played_at)

    assert first_plays(conn, work) == {
        "live": (EARLY.date(), "WXRT"),
        "demo": (EARLY.date(), "KISW"),
        "acoustic": (EARLY.date(), "KISW"),
    }


def test_a_play_in_no_stations_log_is_passed_over(conn: Conn) -> None:
    """It isn't counted as a play, so it isn't the first one: the station's next play is, and a
    line with no other play has none."""
    work = seed.work(conn)
    copy = seed.file(conn, work)
    aired, unaired = (seed.line(conn, f"Enter Sandman ({v})", copy) for v in ("Live", "Demo"))
    log = conn.execute(
        "INSERT INTO playlists (name, content_hash) VALUES ('loose.csv', 'loose') RETURNING id"
    ).fetchone()
    assert log is not None
    for line in (aired, unaired):
        conn.execute(
            "INSERT INTO play_events (identity_id, playlist_id, played_at) VALUES (%s, %s, %s)",
            (line, log["id"], EARLY),
        )
    seed.plays(conn, aired, seed.station(conn, "KISW"), LATER)

    assert first_plays(conn, work) == {"live": (LATER.date(), "KISW"), "demo": (None, None)}


def test_a_text_with_no_plays_has_no_first_play(conn: Conn) -> None:
    """A line that never played, and a version entry no line carries."""
    work = seed.work(conn)
    copy = seed.file(conn, work)
    seed.line(conn, "Enter Sandman (Live)", copy)
    seed.entry(conn, work, "unplugged", copy)

    assert first_plays(conn, work) == {"live": (None, None), "unplugged": (None, None)}


@pytest.mark.parametrize("scoped", [False, True], ids=["every work", "scoped"])
def test_the_read_never_walks_the_play_log_by_time(conn: Conn, scoped: bool) -> None:
    work = seed.work(conn)
    line = seed.line(conn, "Enter Sandman (Live)", seed.file(conn, work))
    seed.plays(conn, line, seed.station(conn, "KISW"), EARLY)
    recorder = StatementRecorder(conn)
    PgVersionEntryRepository(cast(Conn, recorder)).entry_rows([work] if scoped else None)
    assert recorder.statements
    conn.execute("SELECT set_config('enable_sort', 'off', true)")
    conn.execute("SELECT set_config('enable_incremental_sort', 'on', true)")
    found = conn.execute("SELECT to_regclass(%s) IS NOT NULL AS found", (BY_TIME,)).fetchone()
    assert found is not None and found["found"], f"{BY_TIME} is gone: this test guards nothing"

    plans = [plan_of(conn, query, params) for query, params in recorder.statements]

    assert any(n.get("Relation Name") == PLAYS for plan in plans for n in walk(plan))
    for plan in plans:
        for node in walk(plan):
            assert node.get("Index Name") != BY_TIME, outline(plan)
            if node.get("Relation Name") == PLAYS:
                conditions = [str(node.get(key, "")) for key in CONDITIONS]
                assert any(BY_LINE.search(c) for c in conditions), outline(plan)
