"""The linker's ports for tests that run the artist stage (artist model phase 4.3 PR 1, D1).

From phase 4.3 the stage always runs the linker, and the linker writes only while the gate
(``link_gate.harness_passed``) holds at its thresholds. A test that runs the stage pins the gate
with a harness report of its own (``pin_link_gate``), so it never depends on the newest report
committed under ``audit/link-harness``.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.rows import tuple_row

from backend.config import get_settings
from backend.db.repositories.artist_names import PgArtistNameRepository
from backend.db.repositories.link_evidence import PgLinkEvidenceRepository
from backend.db.repositories.linker_decisions import PgLinkerDecisionRepository
from backend.db.repositories.musicbrainz_cache import PgMusicBrainzCacheRepository
from backend.domain.cache_fill import NamePair
from backend.domain.enums import FillTier
from backend.domain.linking import LinkingThresholds
from backend.domain.system import MusicBrainzCache
from backend.services import link_gate
from backend.services.cache_fill_service import _pair_calls
from backend.services.linker_service import LinkerInputs
from backend.services.normalization import normalize_artist
from backend.services.repository_factory import build_thresholds
from tests.fakes.artist_names import FakeArtistNameRepository
from tests.fakes.link_evidence import FakeLinkEvidenceRepository
from tests.fakes.linker_decisions import FakeLinkerDecisionRepository
from tests.fakes.musicbrainz_cache import FakeMusicBrainzCacheRepository

RIG_THRESHOLDS = LinkingThresholds()


def fake_linker_inputs(
    thresholds: LinkingThresholds = RIG_THRESHOLDS, run_id: str | None = None
) -> LinkerInputs:
    """The linker over empty fakes: no evidence and nothing cached."""
    return LinkerInputs(
        evidence=FakeLinkEvidenceRepository(),
        cache=FakeMusicBrainzCacheRepository(),
        decisions=FakeLinkerDecisionRepository(),
        aliases=FakeArtistNameRepository(),
        thresholds=thresholds,
        run_id=run_id,
    )


def task_thresholds() -> LinkingThresholds:
    """The thresholds the artist task builds from the settings."""
    return build_thresholds(get_settings()).linking


def pg_linker_inputs(
    conn: psycopg.Connection[Any],
    thresholds: LinkingThresholds | None = None,
    run_id: str | None = None,
) -> LinkerInputs:
    """The linker's PostgreSQL ports on *conn*, as the task builds them."""
    return LinkerInputs(
        evidence=PgLinkEvidenceRepository(conn),
        cache=PgMusicBrainzCacheRepository(conn),
        decisions=PgLinkerDecisionRepository(conn),
        aliases=PgArtistNameRepository(conn),
        thresholds=task_thresholds() if thresholds is None else thresholds,
        run_id=run_id,
    )


def cache_search(
    conn: psycopg.Connection[Any],
    spelling: str,
    title: str,
    mbid: str | None,
    credited: str | None = None,
) -> None:
    """MusicBrainz's answer to the name + title search the 4.1 fill makes for *spelling* and
    *title*: one recording at 100 credited to *mbid* as *credited*, or with *mbid* None no
    recording at all, cached under the key the linker reads. It doesn't commit: the stage reads
    it on *conn*."""
    pair = NamePair(
        normalized_name=normalize_artist(spelling),
        original_name=spelling,
        normalized_title=title.lower(),
        title=title,
        plays=1,
        in_library=False,
        common=False,
    )
    [call] = _pair_calls(FillTier.PAYOFF, [pair], task_thresholds().name_max_len)
    recordings: list[dict[str, Any]] = []
    if mbid is not None:
        credit = [{"name": credited, "joinphrase": "", "artist": {"id": mbid, "name": credited}}]
        recordings.append(
            {"id": str(uuid4()), "score": 100, "title": title, "artist-credit": credit}
        )
    now = datetime.now(tz=UTC)
    PgMusicBrainzCacheRepository(conn).set(
        MusicBrainzCache(
            id=uuid4(),
            cache_key=call.key,
            entity_type="recording-name-title",
            entity_mbid="",
            response_data={"count": len(recordings), "recordings": recordings},
            cached_at=now,
            expires_at=now + timedelta(days=30),
        )
    )


def credit_file(conn: psycopg.Connection[Any], title: str, artist_id: str) -> None:
    """A present library file of *title* whose performance credits the catalog artist
    *artist_id* (3a): the evidence the linker's anchor links on. It doesn't commit."""
    work_id = f"work-{uuid4()}"
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute("INSERT INTO works (id, title) VALUES (%s, %s)", (work_id, title))
        row = cur.execute(
            """INSERT INTO performances (work_id, version_type, length_ms)
               VALUES (%s, 'original', 200000) RETURNING id""",
            (work_id,),
        ).fetchone()
        assert row is not None
        cur.execute(
            """INSERT INTO performance_credits
                   (performance_id, position, artist_id, mbid, credited_name, role)
               SELECT %s, 0, a.id, a.mbid, a.name, 'main' FROM artists a WHERE a.id = %s""",
            (row[0], artist_id),
        )
        cur.execute(
            """INSERT INTO library_files
                   (file_path, file_status, work_id, performance_id, track_title,
                    normalized_title, format, duration_ms)
               VALUES (%s, 'present', %s, %s, %s, %s, 'flac', 200000)""",
            (f"D:/music/{uuid4()}.flac", work_id, row[0], title, title.lower()),
        )


def write_harness_report(
    folder: Path, thresholds: LinkingThresholds, *, passed: bool, date: str = "2026-12-01"
) -> Path:
    """A harness report as ``poe link-harness`` writes it: made at *thresholds*, eleven named
    cases run and none failing, and its own gate *passed*."""
    folder.mkdir(parents=True, exist_ok=True)
    doc = {
        "date": date,
        "thresholds": asdict(thresholds),
        "named": {"passed": 11, "failed": []},
        "gate": {"passed": passed},
    }
    path = folder / f"{date}.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def pin_link_gate(
    monkeypatch: pytest.MonkeyPatch,
    folder: Path,
    thresholds: LinkingThresholds,
    *,
    passed: bool = True,
) -> Path:
    """Point the gate at *folder*, holding one report at *thresholds*; returns the folder."""
    write_harness_report(folder, thresholds, passed=passed)
    monkeypatch.setattr(link_gate, "REPORTS", folder)
    return folder


def refuse_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any HTTP request before it leaves the machine. The linker reads only the cache,
    so a test of it sends none; the retired stage searched MusicBrainz, so this keeps a run of
    the same test on the code before phase 4.3 from reaching it."""

    def refused(*_args: object, **_kwargs: object) -> NoReturn:
        raise AssertionError("a stage sent an HTTP request")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refused)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refused)
