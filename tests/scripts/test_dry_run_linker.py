"""The gate's artist dry run is the linker's (artist model phase 4.2 PR 2, SPEC S9, S7;
readings R-c, R-h; 0b's S3, S5; phase 4.3 S8, D1).

``scripts/dry_run_matching.py --stage artist`` runs the linker through the same code as the
task (``linker_service.plan_name``: gather the evidence, decide, plan the write). From phase
4.3 the linker is the only artist stage, with no setting (D1), and the dry run runs it whatever
the harness reports say: the sample for Link check comes from that run (R-c), and the gate the
sample feeds can't have passed before it. The flag that chose the linker and the old
engines' dry run retired with the setting (S8).

The linker's run covers its population (R-h): every undecided name (pending, in review or auto
rejected), a name on the not-an-artist list with the list's answer, and no decided or manually
rejected one. Each entry is what the task would write: the name, the status and reason, tier
``evidence``, the first linked target (or none), and every decision with its performer and its
evidence v1. Like today's, the run only reads (one READ ONLY transaction) and asks MusicBrainz
nothing: a search the cache doesn't hold is a ``wait``, never a call.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import DictRow

from backend.services import link_gate, linker_service
from backend.services.normalization import normalize_artist
from tests.scripts.gate_world import load_tool

type Conn = psycopg.Connection[DictRow]

PRINCE = "0a000000-0000-4000-8000-0000000000b1"

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("tool_env")]


@pytest.fixture(scope="module")
def dry_run() -> Any:
    return load_tool("dry_run_matching")


@pytest.fixture(autouse=True)
def reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder D16's gate reads, empty: no report passes, and the dry run runs the linker
    all the same (R-c)."""
    folder = tmp_path / "link-harness"
    folder.mkdir()
    monkeypatch.setattr(link_gate, "REPORTS", folder)
    return folder


def _artist(conn: Conn, name: str, mbid: str | None = None) -> str:
    artist_id = f"artist-{uuid4()}"
    conn.execute(
        """INSERT INTO artists (id, name, sort_name, normalized_name, mbid)
           VALUES (%s, %s, %s, %s, %s)""",
        (artist_id, name, name, normalize_artist(name), mbid),
    )
    return artist_id


def _file(conn: Conn, title: str, artist_id: str) -> None:
    work_id = f"work-{uuid4()}"
    conn.execute("INSERT INTO works (id, title) VALUES (%s, %s)", (work_id, title))
    row = conn.execute(
        """INSERT INTO performances (work_id, version_type, length_ms)
           VALUES (%s, 'original', 200000) RETURNING id""",
        (work_id,),
    ).fetchone()
    assert row is not None
    conn.execute(
        """INSERT INTO performance_credits
               (performance_id, position, artist_id, mbid, credited_name, role)
           SELECT %s, 0, a.id, a.mbid, a.name, 'main' FROM artists a WHERE a.id = %s""",
        (row["id"], artist_id),
    )
    conn.execute(
        """INSERT INTO library_files
               (file_path, file_status, work_id, performance_id, track_title, normalized_title,
                format, duration_ms)
           VALUES (%s, 'present', %s, %s, %s, %s, 'flac', 200000)""",
        (f"D:/music/{uuid4()}.flac", work_id, row["id"], title, title.lower()),
    )


def _name(conn: Conn, spelling: str, title: str, status: str = "pending") -> UUID:
    row = conn.execute(
        """INSERT INTO broadcast_artists (original_name, normalized_name, match_status)
           VALUES (%s, %s, %s) RETURNING id""",
        (spelling, normalize_artist(spelling), status),
    ).fetchone()
    assert row is not None
    conn.execute(
        """INSERT INTO track_identities
               (broadcast_artist_id, original_title, normalized_title, normalized_signature)
           VALUES (%s, %s, %s, %s)""",
        (row["id"], title, title.lower(), uuid4().hex),
    )
    return UUID(str(row["id"]))


def _prince(conn: Conn) -> tuple[UUID, str]:
    """PRINCE, pending, whom the anchor links (his file of a played title)."""
    prince = _artist(conn, "Prince", PRINCE)
    _file(conn, "Purple Rain", prince)
    name_id = _name(conn, "PRINCE", "Purple Rain")
    conn.commit()
    return name_id, prince


def _stage(doc: dict[str, Any]) -> dict[str, Any]:
    stage: dict[str, Any] = doc["sections"]["artist-stage"]
    return stage


def test_the_dry_run_runs_the_linker(dry_run: Any, bench: str, conn: Conn) -> None:
    """S9, D1: through the task's code, with no report passing; the entry is what the task's
    write would be."""
    name_id, prince = _prince(conn)

    entry = _stage(dry_run.run(bench, "artist"))[str(name_id)]

    assert (entry["name"], entry["status"], entry["reason"], entry["tier"]) == (
        "PRINCE",
        "auto_matched",
        None,
        "evidence",
    )
    assert entry["target"] == {"artist_id": prince, "mbid": PRINCE}
    [decision] = entry["decisions"]
    assert (decision["kind"], decision["key"], decision["name"]) == (
        "link",
        f"mbid:{PRINCE}",
        "Prince",
    )
    assert (decision["evidence"]["version"], decision["evidence"]["decision"]) == (1, "link")


def _snapshot(conn: Conn) -> tuple[Any, ...]:
    def rows(query: str) -> list[Any]:
        return [tuple(r.values()) for r in conn.execute(query).fetchall()]

    return (
        rows("SELECT id, match_status, reason_code FROM broadcast_artists ORDER BY id"),
        rows("SELECT broadcast_artist_id, artist_id, state FROM log_name_links ORDER BY 1, 2"),
        rows("SELECT count(*) FROM linker_decisions"),
        rows("SELECT count(*) FROM mb_cache"),
        rows("SELECT count(*) FROM artists"),
    )


def test_the_linker_s_dry_run_writes_nothing(dry_run: Any, bench: str, conn: Conn) -> None:
    """S5 of 0b: no status, link, decision, cache row or artist is written."""
    _prince(conn)
    _name(conn, "BLUE OYSTER CULT", "Burnin' for You")
    conn.commit()
    before = _snapshot(conn)

    dry_run.run(bench, "artist")

    conn.rollback()
    assert _snapshot(conn) == before


def test_a_search_the_cache_lacks_is_a_wait_not_a_call(
    dry_run: Any, bench: str, conn: Conn
) -> None:
    """E1: the cache alone answers; a missing search makes the name wait."""
    name_id = _name(conn, "BLUE OYSTER CULT", "Burnin' for You")
    conn.commit()

    entry = _stage(dry_run.run(bench, "artist"))[str(name_id)]

    assert (entry["status"], entry["reason"], entry["target"]) == (
        "needs_review",
        "WAITING_FOR_MUSICBRAINZ",
        None,
    )
    assert [(d["kind"], d["key"]) for d in entry["decisions"]] == [("wait", None)]


def test_the_linker_s_run_covers_its_population(dry_run: Any, bench: str, conn: Conn) -> None:
    """R-h: the undecided names and a listed one (the list's answer); never a decided name or
    a manually rejected one."""
    names = {
        status: _name(conn, f"ACT {n}", "Song", status=status)
        for n, status in enumerate(
            ("pending", "needs_review", "auto_rejected", "auto_matched", "manual_matched")
        )
    }
    rejected = _name(conn, "ACT R", "Song", status="manual_rejected")
    listed = _name(conn, "SPOT BREAK", "Song", status="needs_review")
    conn.execute(
        """INSERT INTO log_name_placeholders (normalized_name, added_by)
           VALUES (%s, 'curator') ON CONFLICT DO NOTHING""",
        (normalize_artist("SPOT BREAK"),),
    )
    conn.commit()

    stage = _stage(dry_run.run(bench, "artist"))

    assert set(stage) == {
        str(names["pending"]),
        str(names["needs_review"]),
        str(names["auto_rejected"]),
        str(listed),
    }
    assert str(rejected) not in stage
    assert (stage[str(listed)]["status"], stage[str(listed)]["reason"]) == (
        "needs_review",
        "NO_CANDIDATES",
    )
    assert stage[str(listed)]["decisions"] == []


def test_the_dry_run_plans_through_the_task_s_own_function(dry_run: Any) -> None:
    """S9, 0b's S6: the dry run calls the function the stage calls, so it decides what the task
    would."""
    assert dry_run.plan_name is linker_service.plan_name
