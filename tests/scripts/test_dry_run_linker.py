"""The gate's artist dry run follows the linker setting (artist model phase 4.2 PR 2, SPEC S9,
S7; D5; readings R-c, R-h; 0b's S3, S5).

``scripts/dry_run_matching.py --stage artist`` follows the copy's setting as the task does
(``linker_mode``: the ``artist_linker`` row, and D16's gate at every run, the newest harness
report passing at the run's thresholds). At ``linker`` it runs the linker through the same code
as the task (``linker_service.plan_name``: gather the evidence, decide, plan the write), not
today's engines. ``--linker`` runs it whatever the row and the reports say: the sample for Link
check comes from that run (R-c), because the gate the sample feeds can't have passed yet. With
no row, ``dry_run``, or a ``linker`` row the gate doesn't open, the dry run is today's, entry
for entry (0b's locked ``test_dry_run_matching.py`` stays as it is).

The linker's run covers its population (R-h): every undecided name (pending, in review or auto
rejected), a name on the not-an-artist list with the list's answer, and no decided or manually
rejected one. Each entry is what the task would write: the name, the status and reason, tier
``evidence``, the first linked target (or none), and every decision with its performer and its
evidence v1. Like today's, the run only reads (one READ ONLY transaction) and asks MusicBrainz
nothing: a search the cache doesn't hold is a ``wait``, never a call.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import DictRow

from backend.config import get_settings
from backend.services import link_gate, linker_service
from backend.services.normalization import normalize_artist
from backend.services.repository_factory import build_thresholds
from tests.scripts.gate_world import load_tool, read_json

type Conn = psycopg.Connection[DictRow]

PRINCE = "0a000000-0000-4000-8000-0000000000b1"

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("tool_env")]


@pytest.fixture(scope="module")
def dry_run() -> Any:
    return load_tool("dry_run_matching")


@pytest.fixture(autouse=True)
def reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder D16's gate reads, empty unless a case writes a passing report."""
    folder = tmp_path / "link-harness"
    folder.mkdir()
    monkeypatch.setattr(link_gate, "REPORTS", folder)
    return folder


def _passing_report(folder: Path) -> None:
    """A passing report at the thresholds the dry run builds, no named case failing."""
    doc = {
        "date": "2026-12-01",
        "thresholds": asdict(build_thresholds(get_settings()).linking),
        "named": {"passed": 11, "failed": []},
        "gate": {"passed": True},
    }
    (folder / "2026-12-01.json").write_text(json.dumps(doc), encoding="utf-8")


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


def _setting(conn: Conn, value: str) -> None:
    conn.execute("INSERT INTO user_settings (key, value) VALUES ('artist_linker', %s)", (value,))


def _prince(conn: Conn) -> tuple[UUID, str]:
    """PRINCE, pending, whom the anchor links (his file of a played title); today's stage
    links him by his exact name."""
    prince = _artist(conn, "Prince", PRINCE)
    _file(conn, "Purple Rain", prince)
    name_id = _name(conn, "PRINCE", "Purple Rain")
    conn.commit()
    return name_id, prince


def _stage(doc: dict[str, Any]) -> dict[str, Any]:
    stage: dict[str, Any] = doc["sections"]["artist-stage"]
    return stage


def test_the_setting_at_linker_runs_the_linker(
    dry_run: Any, bench: str, conn: Conn, reports: Path
) -> None:
    """S9: with the gate open, through the task's code; the entry is what its write would
    be."""
    name_id, prince = _prince(conn)
    _setting(conn, "linker")
    conn.commit()
    _passing_report(reports)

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


def test_the_linker_flag_runs_it_whatever_the_row_says(
    dry_run: Any, bench: str, conn: Conn, tmp_path: Path
) -> None:
    """R-c: the sample's run, with no row and no report: the gate can't pass before it."""
    name_id, _ = _prince(conn)
    out = tmp_path / "artist.json"

    assert dry_run.main(["--dsn", bench, "--stage", "artist", "--linker", "--out", str(out)]) == 0

    entry = _stage(read_json(out))[str(name_id)]
    assert entry["tier"] == "evidence"
    assert [d["kind"] for d in entry["decisions"]] == ["link"]


@pytest.mark.parametrize("row", [None, "dry_run", "linker"])
def test_no_row_or_dry_run_keeps_today_s_dry_run(
    dry_run: Any, bench: str, conn: Conn, row: str | None
) -> None:
    """D5, D16: today's engines decide, and the entry has today's keys and nothing more. A
    ``linker`` row counts only while the gate is open, and here no report passes."""
    name_id, prince = _prince(conn)
    if row is not None:
        _setting(conn, row)
        conn.commit()

    entry = _stage(dry_run.run(bench, "artist"))[str(name_id)]

    assert set(entry) == {"name", "status", "tier", "target", "score", "reason"}
    assert (entry["status"], entry["tier"], entry["target"]) == (
        "auto_matched",
        "normalization",
        {"artist_id": prince, "mbid": PRINCE},
    )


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

    dry_run.run(bench, "artist", linker=True)

    conn.rollback()
    assert _snapshot(conn) == before


def test_a_search_the_cache_lacks_is_a_wait_not_a_call(
    dry_run: Any, bench: str, conn: Conn
) -> None:
    """E1: the cache alone answers; a missing search makes the name wait."""
    name_id = _name(conn, "BLUE OYSTER CULT", "Burnin' for You")
    conn.commit()

    entry = _stage(dry_run.run(bench, "artist", linker=True))[str(name_id)]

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

    stage = _stage(dry_run.run(bench, "artist", linker=True))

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


def test_the_linker_flag_is_the_artist_stage_s(dry_run: Any, bench: str, tmp_path: Path) -> None:
    out = tmp_path / "identity.json"

    with pytest.raises(SystemExit):
        dry_run.main(["--dsn", bench, "--stage", "identity", "--linker", "--out", str(out)])

    assert not out.exists()


def test_the_dry_run_plans_through_the_task_s_own_function(dry_run: Any) -> None:
    """S9, 0b's S6: the dry run calls the function the stage calls, so it decides what the task
    would."""
    assert dry_run.plan_name is linker_service.plan_name
