"""The harness's fixtures, exported from the copy (artist model phase 4.2 PR 2, SPEC S6, S7, E5;
D3, D10, D11; design C7, C12, C23, C51; readings H-a, H-e).

``scripts/link_fixture_export.py --dsn <copy> --out <folder>`` writes one fixture per name the
linker reads (R-h: every undecided name, and a listed one as a placeholder, C7), in the format
PR 1's loader reads (``backend/services/link_fixtures``): its name, its plays (C12 counts
plays), whether it's a placeholder, its sample (``random`` or ``sweep_made``, D3) and labels,
and the ``decide()`` input the task would gather for it (``gather_evidence``, from the cache
alone). A sampled name goes under ``sample/``, every other under ``queue/``. A link's label is
Lance's when he gave one, else Claude's; a link nobody labelled has none, so the harness counts
it unlabelled.

D11 (Lance, 2026-12-01: "As recommended"; it supersedes D10's E5 note, "export at the loosest
``common_acts``"): gathering reads the MusicBrainz cache until every word of the name is explained
or the sources run out (D18), so a fixture is ``decide()``'s exact input only at the thresholds it
was gathered at. Each fixture records them (``gathered``), and the harness refuses a run at any
others, naming the file; tuning is a re-export on the kept copy (cache-only, no calls). A
fixture with no record (a named case, or one written by hand) is never refused.
"""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

from backend.config import get_settings
from backend.db.repositories.link_evidence import PgLinkEvidenceRepository
from backend.domain.linking import decide
from backend.services.link_evidence import EvidenceSources, gather_evidence
from backend.services.link_fixtures import load_fixture, load_fixtures
from backend.services.normalization import normalize_artist
from backend.services.repository_factory import build_thresholds
from tests.scripts.gate_world import decoy_dsn, load_tool

type Conn = psycopg.Connection[DictRow]

PRINCE = "0a000000-0000-4000-8000-0000000000b1"

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("tool_env")]


@pytest.fixture(scope="module")
def export() -> Any:
    return load_tool("link_fixture_export")


@pytest.fixture(scope="module")
def harness() -> Any:
    return load_tool("link_harness")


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


def _station(conn: Conn) -> UUID:
    row = conn.execute(
        """INSERT INTO stations (call_letters, format_name) VALUES ('KLNK', 'AOR')
           ON CONFLICT (call_letters) DO UPDATE SET call_letters = EXCLUDED.call_letters
           RETURNING id"""
    ).fetchone()
    assert row is not None
    return UUID(str(row["id"]))


def _name(
    conn: Conn,
    spelling: str,
    *played: tuple[str, int],
    status: str = "needs_review",
    normalized: str | None = None,
) -> UUID:
    row = conn.execute(
        """INSERT INTO broadcast_artists (original_name, normalized_name, match_status)
           VALUES (%s, %s, %s) RETURNING id""",
        (spelling, normalized or normalize_artist(spelling), status),
    ).fetchone()
    assert row is not None
    for title, plays in played or (("Song", 1),):
        line = conn.execute(
            """INSERT INTO track_identities
                   (broadcast_artist_id, original_title, normalized_title, normalized_signature)
               VALUES (%s, %s, %s, %s) RETURNING id""",
            (row["id"], title, title.lower(), uuid4().hex),
        ).fetchone()
        assert line is not None
        conn.execute(
            """INSERT INTO station_identity_plays (station_id, identity_id, play_count)
               VALUES (%s, %s, %s)""",
            (_station(conn), line["id"], plays),
        )
    return UUID(str(row["id"]))


def _sampled(conn: Conn, name_id: UUID, key: str, source: str = "random") -> UUID:
    row = conn.execute(
        """INSERT INTO link_check_sample
               (broadcast_artist_id, log_name, decision, target_key, target_mbid, target_name,
                evidence, source)
           VALUES (%s, 'NAME', 'link', %s, NULL, 'T', %s, %s) RETURNING id""",
        (name_id, key, Jsonb({"version": 1}), source),
    ).fetchone()
    assert row is not None
    return UUID(str(row["id"]))


def _label(conn: Conn, sample_id: UUID, label: str, by: str) -> None:
    conn.execute(
        """INSERT INTO link_check_labels (sample_id, label, labelled_by, sure, basis)
           VALUES (%s, %s, %s, %s, %s)""",
        (
            sample_id,
            label,
            by,
            True if by == "claude" else None,
            ["artist_entry"] if by == "claude" else None,
        ),
    )


def _run(export: Any, bench: str, out: Path) -> dict[str, dict[str, Any]]:
    """Export, then every fixture written, by the name's id."""
    assert export.main(["--dsn", bench, "--out", str(out)]) == 0
    docs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(out.rglob("*.json"))]
    return {doc["id"]: doc for doc in docs}


def _folder_of(out: Path, name_id: UUID) -> str:
    [path] = [p for p in out.rglob("*.json") if json.loads(p.read_text())["id"] == str(name_id)]
    return path.parent.name


def test_every_name_the_linker_reads_gets_a_fixture(
    export: Any, bench: str, conn: Conn, tmp_path: Path
) -> None:
    """R-h, C7: the undecided names, and a listed one as a placeholder; no decided name."""
    undecided = [
        _name(conn, f"ACT {status}", status=status)
        for status in ("pending", "needs_review", "auto_rejected")
    ]
    decided = [
        _name(conn, f"ACT {status}", status=status)
        for status in ("auto_matched", "manual_matched", "manual_rejected")
    ]
    listed = _name(conn, "SPOT BREAK")
    conn.execute(
        """INSERT INTO log_name_placeholders (normalized_name, added_by)
           VALUES ('spot break', 'curator') ON CONFLICT DO NOTHING"""
    )
    conn.commit()

    docs = _run(export, bench, tmp_path / "out")

    assert set(docs) == {str(n) for n in (*undecided, listed)}
    assert not set(docs) & {str(n) for n in decided}
    assert docs[str(listed)]["placeholder"] is True
    assert {docs[str(n)]["placeholder"] for n in undecided} == {False}


def test_a_fixture_holds_what_the_task_would_gather(
    export: Any, bench: str, conn: Conn, tmp_path: Path
) -> None:
    """S6, C51: the loader reads back the evidence gather_evidence gives on the copy, so the
    harness runs decide() on the task's own input."""
    prince = _artist(conn, "Prince", PRINCE)
    _file(conn, "Purple Rain", prince)
    name_id = _name(conn, "PRINCE", ("Purple Rain", 40), ("When Doves Cry", 9))
    conn.commit()
    out = tmp_path / "out"
    _run(export, bench, out)

    [fixture] = load_fixtures(out)
    thresholds = build_thresholds(get_settings()).linking
    cache = load_tool("dry_run_matching").ReadOnlyMusicBrainzCache(conn)  # as the dry run reads
    sources = EvidenceSources(evidence=PgLinkEvidenceRepository(conn), cache=cache)
    gathered = gather_evidence(name_id, "PRINCE", sources, thresholds)

    assert fixture.evidence == gathered
    assert decide(fixture.evidence, thresholds) == decide(gathered, thresholds)
    assert (fixture.name, fixture.plays, fixture.sample) == ("PRINCE", 49, None)


def test_sampled_names_go_under_sample_with_their_labels(
    export: Any, bench: str, conn: Conn, tmp_path: Path
) -> None:
    """C23, D3: Lance's label wins over Claude's; a link only Claude labelled keeps Claude's;
    a link nobody labelled has none. Every other name is under queue/."""
    random_name = _name(conn, "RANDOM")
    swept_name = _name(conn, "SWEPT")
    plain = _name(conn, "PLAIN")
    first = _sampled(conn, random_name, "mbid:one")
    second = _sampled(conn, random_name, "mbid:two")
    _sampled(conn, random_name, "mbid:three")
    _label(conn, first, "right", "claude")
    _label(conn, first, "wrong", "lance")
    _label(conn, second, "right", "claude")
    _label(conn, _sampled(conn, swept_name, "mbid:swept", "sweep_made"), "wrong", "claude")
    conn.commit()
    out = tmp_path / "out"

    docs = _run(export, bench, out)

    assert (docs[str(random_name)]["sample"], docs[str(random_name)]["labels"]) == (
        "random",
        {"mbid:one": "wrong", "mbid:two": "right"},
    )
    assert (docs[str(swept_name)]["sample"], docs[str(swept_name)]["labels"]) == (
        "sweep_made",
        {"mbid:swept": "wrong"},
    )
    assert (docs[str(plain)]["sample"], docs[str(plain)]["labels"]) == (None, {})
    assert [_folder_of(out, n) for n in (random_name, swept_name, plain)] == [
        "sample",
        "sample",
        "queue",
    ]


def test_two_names_of_one_spelling_get_two_files(
    export: Any, bench: str, conn: Conn, tmp_path: Path
) -> None:
    first, second = _name(conn, "KAI"), _name(conn, "KAI", normalized="kai 2")
    conn.commit()
    out = tmp_path / "out"

    docs = _run(export, bench, out)

    assert set(docs) == {str(first), str(second)}
    assert len(list(out.rglob("*.json"))) == 2


def test_the_export_writes_nothing_to_the_copy(
    export: Any, bench: str, conn: Conn, tmp_path: Path
) -> None:
    _name(conn, "BLUE OYSTER CULT", ("Burnin' for You", 3))
    conn.commit()

    def counts() -> list[Any]:
        tables = ("broadcast_artists", "log_name_links", "linker_decisions", "mb_cache")
        query = sql.SQL("SELECT count(*) AS n FROM {}")
        return [conn.execute(query.format(sql.Identifier(t))).fetchone() for t in tables]

    before = counts()
    _run(export, bench, tmp_path / "out")
    conn.rollback()

    assert counts() == before


def test_the_export_refuses_a_database_that_isn_t_a_copy(
    export: Any, bench: str, tmp_path: Path
) -> None:
    with pytest.raises(SystemExit, match="bench"):
        export.main(["--dsn", decoy_dsn(bench), "--out", str(tmp_path / "out")])

    assert not (tmp_path / "out").exists()


# --- D11: the thresholds a fixture was gathered at -----------------------------------------------


def test_the_export_records_the_thresholds_it_gathered_at(
    export: Any, bench: str, conn: Conn, tmp_path: Path
) -> None:
    name_id = _name(conn, "PRINCE")
    conn.commit()

    docs = _run(export, bench, tmp_path / "out")

    assert docs[str(name_id)]["gathered"] == asdict(build_thresholds(get_settings()).linking)


def test_the_harness_refuses_thresholds_a_fixture_wasn_t_gathered_at(
    export: Any, harness: Any, bench: str, conn: Conn, tmp_path: Path
) -> None:
    """At the thresholds it was gathered at the fixture runs; at any other, the harness names
    the file and runs nothing."""
    _name(conn, "PRINCE")
    conn.commit()
    out = tmp_path / "fixtures"
    _run(export, bench, out)
    [path] = list(out.rglob("*.json"))
    gathered = build_thresholds(get_settings()).linking

    harness.run(out, tmp_path / "same", gathered, date(2026, 12, 1))
    with pytest.raises(ValueError, match=rf"{path.name}.*gathered"):
        harness.run(out, tmp_path / "other", replace(gathered, common_acts=4), date(2026, 12, 1))

    assert not (tmp_path / "other").exists()


def test_a_fixture_with_no_record_is_never_refused(harness: Any, tmp_path: Path) -> None:
    """The named cases and hand-written fixtures carry none (PR 1's test_threshold_change), so
    they run at any thresholds."""
    named = Path(__file__).resolve().parents[1] / "fixtures" / "linking" / "named"
    assert all(load_fixture(p).gathered is None for p in named.glob("*.json"))
    loose = replace(build_thresholds(get_settings()).linking, common_acts=9, title_lead=4)

    report = harness.run(named, tmp_path / "out", loose, date(2026, 12, 1))

    assert (tmp_path / "out" / "2026-12-01.json").exists()
    assert report["named"]["passed"] + len(report["named"]["failed"]) == len(
        list(named.glob("*.json"))
    )
