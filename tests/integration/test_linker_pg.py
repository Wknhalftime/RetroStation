"""The linker on PostgreSQL (artist model phase 4.2 PR 2, SPEC S4, S5, E1, E2; D2, D5; design
C16, C30, C36; AUD-R018; migration 0059).

``artist_matching_task`` runs here for real, on the test database, its one hand-off (identity
matching) recorded instead of queued:

- with no ``artist_linker`` row (D5) the linker dry-runs: it records its decisions in
  ``linker_decisions`` and links nothing, and today's stage writes as before (C16);
- with the row at ``linker``, the linker writes: an evidence link (tier ``evidence``, evidence
  v1, which 0044's CHECK takes), the name's status from its links (C36), and its decisions;
- E2 (AUD-R018): a name the curator decides while the linker runs keeps the curator's decision.
  The linker's guarded status write fails, so it writes no link either;
- D2: a name that isn't pending is never written. The re-check's rewind decides what is pending,
  as today;
- E1: a name whose needed search isn't cached waits (``WAITING_FOR_MUSICBRAINZ``, which no CHECK
  refuses), and its songs stay as they were.

Migration 0059's three tables each reach ``broadcast_artists`` by a cascading foreign key, so
deleting a log name (or the tests' TRUNCATE) takes its rows with it.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from backend.config import get_settings
from backend.db.repositories.artist_names import PgArtistNameRepository
from backend.db.repositories.artists import PgArtistRepository
from backend.db.repositories.broadcast_artists import PgBroadcastArtistRepository
from backend.db.repositories.broadcast_track_identities import PgBroadcastTrackIdentityRepository
from backend.db.repositories.link_evidence import PgLinkEvidenceRepository
from backend.db.repositories.linker_decisions import PgLinkerDecisionRepository
from backend.db.repositories.log_name_links import PgLogNameLinkRepository
from backend.db.repositories.log_name_placeholders import PgLogNamePlaceholderRepository
from backend.db.repositories.mapping_rules import PgMappingRuleRepository
from backend.db.repositories.matches import PgMatchRepository
from backend.db.repositories.musicbrainz_cache import PgMusicBrainzCacheRepository
from backend.db.repositories.user_settings import PgUserSettingRepository
from backend.domain.linking import LinkingThresholds, PlayedTitle
from backend.services import link_gate
from backend.services.artist_matching_service import (
    ArtistMatchingRepos,
    match_artists_for_playlist,
)
from backend.services.linker_service import LinkerInputs
from backend.services.log_name_link_service import LogNameLinkService
from backend.services.normalization import normalize_artist
from backend.services.repository_factory import build_thresholds
from tests.fakes.mb_client import FakeMbClient

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration

PRINCE = "0a000000-0000-4000-8000-0000000000b1"


def _current() -> LinkingThresholds:
    """The thresholds the task builds (``build_thresholds``), which the gate compares (D16)."""
    return build_thresholds(get_settings()).linking


@pytest.fixture(autouse=True)
def passing_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """D16: a stored ``linker`` runs the linker only while the newest harness report passes at
    the run's thresholds, with no named case failing; here it does."""
    folder = tmp_path / "link-harness"
    folder.mkdir()
    doc = {
        "date": "2026-12-01",
        "thresholds": asdict(_current()),
        "named": {"passed": 11, "failed": []},
        "gate": {"passed": True},
    }
    (folder / "2026-12-01.json").write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.setattr(link_gate, "REPORTS", folder)


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row, autocommit=True) as connection:
        yield connection


@pytest.fixture
def task(migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[MagicMock]:
    """``artist_matching_task`` on the test database; its hand-off recorded, not queued."""
    monkeypatch.setenv("DATABASE_URL", migrated_db)
    get_settings.cache_clear()
    identity = MagicMock()
    monkeypatch.setattr("backend.tasks.identity_matching_tasks.identity_matching_task", identity)
    yield identity
    get_settings.cache_clear()


class _Seed:
    def __init__(self, conn: Conn) -> None:
        self.conn = conn
        station = conn.execute(
            "INSERT INTO stations (call_letters, format_name) VALUES ('KLNK', 'AOR') RETURNING id"
        ).fetchone()
        assert station is not None
        playlist = conn.execute(
            """INSERT INTO playlists (name, content_hash, station_id)
               VALUES ('log.csv', %s, %s) RETURNING id""",
            (uuid4().hex, station["id"]),
        ).fetchone()
        assert playlist is not None
        self.playlist_id = UUID(str(playlist["id"]))

    def artist(self, name: str, mbid: str | None = None) -> str:
        artist_id = f"artist-{uuid4()}"
        self.conn.execute(
            """INSERT INTO artists (id, name, sort_name, normalized_name, mbid)
               VALUES (%s, %s, %s, %s, %s)""",
            (artist_id, name, name, normalize_artist(name), mbid),
        )
        return artist_id

    def file(self, title: str, artist_id: str) -> None:
        """A present file of *title* whose performance credits *artist_id* (3a)."""
        work_id = f"work-{uuid4()}"
        self.conn.execute("INSERT INTO works (id, title) VALUES (%s, %s)", (work_id, title))
        row = self.conn.execute(
            """INSERT INTO performances (work_id, version_type, length_ms)
               VALUES (%s, 'original', 200000) RETURNING id""",
            (work_id,),
        ).fetchone()
        assert row is not None
        self.conn.execute(
            """INSERT INTO performance_credits
                   (performance_id, position, artist_id, mbid, credited_name, role)
               SELECT %s, 0, a.id, a.mbid, a.name, 'main' FROM artists a WHERE a.id = %s""",
            (row["id"], artist_id),
        )
        self.conn.execute(
            """INSERT INTO library_files
                   (file_path, file_status, work_id, performance_id, track_title,
                    normalized_title, format, duration_ms)
               VALUES (%s, 'present', %s, %s, %s, %s, 'flac', 200000)""",
            (f"D:/music/{uuid4()}.flac", work_id, row["id"], title, title.lower()),
        )

    def name(self, spelling: str, *titles: str, status: str = "pending") -> UUID:
        """A log name in *status* that played each of *titles* once on the playlist, each a
        pending line."""
        row = self.conn.execute(
            """INSERT INTO broadcast_artists (original_name, normalized_name, match_status)
               VALUES (%s, %s, %s) RETURNING id""",
            (spelling, normalize_artist(spelling), status),
        ).fetchone()
        assert row is not None
        name_id = UUID(str(row["id"]))
        for title in titles or ("Song",):
            line = self.conn.execute(
                """INSERT INTO track_identities
                       (broadcast_artist_id, original_title, normalized_title,
                        normalized_signature)
                   VALUES (%s, %s, %s, %s) RETURNING id""",
                (name_id, title, title.lower(), uuid4().hex),
            ).fetchone()
            assert line is not None
            self.conn.execute(
                """INSERT INTO play_events (identity_id, playlist_id, played_at)
                   VALUES (%s, %s, '2026-11-01T08:00:00Z')""",
                (line["id"], self.playlist_id),
            )
        return name_id

    def setting(self, value: str) -> None:
        self.conn.execute(
            "INSERT INTO user_settings (key, value) VALUES ('artist_linker', %s)", (value,)
        )

    # --- reading ------------------------------------------------------------------------------

    def status(self, name_id: UUID) -> tuple[str, str | None]:
        row = self.conn.execute(
            "SELECT match_status, reason_code FROM broadcast_artists WHERE id = %s", (name_id,)
        ).fetchone()
        assert row is not None
        return row["match_status"], row["reason_code"]

    def links(self, name_id: UUID) -> list[dict[str, Any]]:
        return list(
            self.conn.execute(
                """SELECT artist_id, state, origin, evidence FROM log_name_links
                   WHERE broadcast_artist_id = %s ORDER BY artist_id""",
                (name_id,),
            ).fetchall()
        )

    def decisions(self, name_id: UUID) -> list[dict[str, Any]]:
        return list(
            self.conn.execute(
                """SELECT run_id, decision, target_key, target_name, evidence
                   FROM linker_decisions WHERE broadcast_artist_id = %s ORDER BY decided_at""",
                (name_id,),
            ).fetchall()
        )

    def line_statuses(self, name_id: UUID) -> set[tuple[str, str | None]]:
        rows = self.conn.execute(
            "SELECT match_status, reason_code FROM track_identities WHERE broadcast_artist_id = %s",
            (name_id,),
        ).fetchall()
        return {(r["match_status"], r["reason_code"]) for r in rows}


@pytest.fixture
def seed(conn: Conn) -> _Seed:
    return _Seed(conn)


def _run_task(seed: _Seed) -> None:
    from backend.tasks.artist_matching_tasks import artist_matching_task

    artist_matching_task.call_local(str(seed.playlist_id))


def test_the_task_dry_runs_by_default(seed: _Seed, task: MagicMock) -> None:
    """S5, D5, C16: no row, so today's stage links PRINCE by its exact name, and the linker
    only records the link its anchor would make, with its evidence; the identity stage is
    handed on."""
    prince = seed.artist("Prince", PRINCE)
    seed.file("Purple Rain", prince)
    name_id = seed.name("PRINCE", "Purple Rain")

    _run_task(seed)

    [link] = seed.links(name_id)
    assert (link["artist_id"], link["state"], link["evidence"]["tier"]) == (
        prince,
        "active",
        "normalization",
    )
    assert seed.status(name_id) == ("auto_matched", None)
    [decision] = seed.decisions(name_id)
    assert (decision["decision"], decision["target_key"], decision["target_name"]) == (
        "link",
        f"mbid:{PRINCE}",
        "Prince",
    )
    assert (decision["run_id"], decision["evidence"]["version"]) == (None, 1)
    task.assert_called_once_with(str(seed.playlist_id))


def test_the_task_links_with_the_setting_at_linker(seed: _Seed, task: MagicMock) -> None:
    """S4, C30, C36: the anchor links PRINCE through his file of a played title; the link is
    automatic, tier evidence, evidence v1, and the name is auto_matched."""
    prince = seed.artist("Prince", PRINCE)
    seed.file("Purple Rain", prince)
    name_id = seed.name("PRINCE", "Purple Rain")
    seed.setting("linker")

    _run_task(seed)

    [link] = seed.links(name_id)
    assert (link["artist_id"], link["state"], link["origin"]) == (prince, "active", "automatic")
    assert (link["evidence"]["version"], link["evidence"]["tier"]) == (1, "evidence")
    assert link["evidence"]["decision"] == "link"
    assert seed.status(name_id) == ("auto_matched", None)
    assert [d["decision"] for d in seed.decisions(name_id)] == ["link"]
    task.assert_called_once_with(str(seed.playlist_id))


class _CuratorDecidesMidRun(PgLinkEvidenceRepository):
    """While the linker reads the name's played titles, the curator links it by hand on
    another connection and commits (the Resolution Center's Resolve)."""

    def __init__(self, conn: Conn, other: Conn, name_id: UUID, artist_id: str) -> None:
        super().__init__(conn)
        self._other = other
        self._name_id = name_id
        self._artist_id = artist_id

    def played_titles(self, broadcast_artist_id: UUID) -> list[PlayedTitle]:
        if broadcast_artist_id == self._name_id:
            LogNameLinkService(
                PgLogNameLinkRepository(self._other),
                PgArtistRepository(self._other),
                PgBroadcastArtistRepository(self._other),
            ).link_by_hand(broadcast_artist_id, self._artist_id)
            self._other.commit()
        return super().played_titles(broadcast_artist_id)


def test_user_wins(seed: _Seed, migrated_db: str) -> None:
    """E2, AUD-R018: the curator links PRINCE to another artist while the linker decides it.
    The linker's guarded write fails, so nothing of its own is written: the name stays
    manual_matched with the curator's one link."""
    prince = seed.artist("Prince", PRINCE)
    other = seed.artist("Prince Buster", "0a000000-0000-4000-8000-0000000000b2")
    seed.file("Purple Rain", prince)
    name_id = seed.name("PRINCE", "Purple Rain")
    seed.setting("linker")

    with (
        psycopg.connect(migrated_db, row_factory=dict_row) as conn,
        psycopg.connect(migrated_db, row_factory=dict_row) as curator,
    ):
        match_artists_for_playlist(
            playlist_id=seed.playlist_id,
            repos=ArtistMatchingRepos(
                broadcast_artist_repo=PgBroadcastArtistRepository(conn),
                track_identity_repo=PgBroadcastTrackIdentityRepository(conn),
                artist_repo=PgArtistRepository(conn),
                match_repo=PgMatchRepository(conn),
                rules_repo=PgMappingRuleRepository(conn),
                link_repo=PgLogNameLinkRepository(conn),
                placeholders=PgLogNamePlaceholderRepository(conn),
                linker=LinkerInputs(
                    evidence=_CuratorDecidesMidRun(conn, curator, name_id, other),
                    cache=PgMusicBrainzCacheRepository(conn),
                    decisions=PgLinkerDecisionRepository(conn),
                    settings=PgUserSettingRepository(conn),
                    aliases=PgArtistNameRepository(conn),
                    thresholds=_current(),
                ),
            ),
            mb_client=FakeMbClient(),
        )
        conn.commit()

    assert seed.status(name_id) == ("manual_matched", None)
    assert [(link["artist_id"], link["origin"]) for link in seed.links(name_id)] == [
        (other, "manual")
    ]


def test_a_name_that_is_not_pending_is_never_written(seed: _Seed, task: MagicMock) -> None:
    """D2: the linker takes the stage's pending names only, so a name in review that no rewind
    sent back to pending keeps its status, links nothing and gets no decision; the pending
    name beside it is linked."""
    prince = seed.artist("Prince", PRINCE)
    seed.file("Purple Rain", prince)
    name_id = seed.name("PRINCE", "Purple Rain", status="needs_review")
    madonna = seed.artist("Madonna", "0a000000-0000-4000-8000-0000000000b3")
    seed.file("Vogue", madonna)
    pending = seed.name("MADONNA", "Vogue")
    seed.setting("linker")

    _run_task(seed)

    assert seed.status(name_id) == ("needs_review", None)
    assert seed.links(name_id) == []
    assert seed.decisions(name_id) == []
    assert [link["evidence"]["tier"] for link in seed.links(pending)] == ["evidence"]


def test_a_name_waits_for_its_search_on_postgres(seed: _Seed, task: MagicMock) -> None:
    """E1: nothing local and no cached search: WAITING_FOR_MUSICBRAINZ, and its line stays
    pending (no cascade)."""
    name_id = seed.name("BLUE OYSTER CULT", "Burnin' for You")
    seed.setting("linker")

    _run_task(seed)

    assert seed.status(name_id) == ("needs_review", "WAITING_FOR_MUSICBRAINZ")
    assert seed.links(name_id) == []
    assert seed.line_statuses(name_id) == {("pending", None)}
    assert [(d["decision"], d["target_key"]) for d in seed.decisions(name_id)] == [("wait", None)]


# --- migration 0059 -------------------------------------------------------------------------------


def _three_rows(conn: Conn, name_id: UUID) -> UUID:
    conn.execute(
        """INSERT INTO linker_decisions
               (broadcast_artist_id, run_id, decision, target_key, target_name, evidence)
           VALUES (%s, NULL, 'link', 'mbid:x', 'X', %s)""",
        (name_id, Jsonb({"version": 1})),
    )
    sample = conn.execute(
        """INSERT INTO link_check_sample
               (broadcast_artist_id, log_name, decision, target_key, target_mbid, target_name,
                evidence, source)
           VALUES (%s, 'NAME', 'link', 'mbid:x', 'x', 'X', %s, 'random') RETURNING id""",
        (name_id, Jsonb({"version": 1})),
    ).fetchone()
    assert sample is not None
    conn.execute(
        """INSERT INTO link_check_labels (sample_id, label, labelled_by, sure, basis)
           VALUES (%s, 'right', 'claude', true, ARRAY['artist_entry'])""",
        (sample["id"],),
    )
    return UUID(str(sample["id"]))


def _count(conn: Conn, table: str) -> int:
    row = conn.execute(
        sql.SQL("SELECT count(*) AS n FROM {}").format(sql.Identifier(table))
    ).fetchone()
    assert row is not None
    return int(row["n"])


def test_the_linker_tables_cascade_from_their_log_name(seed: _Seed) -> None:
    """0059: each table reaches broadcast_artists by a cascading foreign key, so no row
    outlives its name, and the tests' TRUNCATE empties them all."""
    name_id = seed.name("NAME")
    _three_rows(seed.conn, name_id)

    seed.conn.execute(
        """DELETE FROM play_events WHERE identity_id IN
               (SELECT id FROM track_identities WHERE broadcast_artist_id = %s)""",
        (name_id,),
    )
    seed.conn.execute("DELETE FROM track_identities WHERE broadcast_artist_id = %s", (name_id,))
    seed.conn.execute("DELETE FROM broadcast_artists WHERE id = %s", (name_id,))

    assert [
        _count(seed.conn, t) for t in ("linker_decisions", "link_check_sample", "link_check_labels")
    ] == [0, 0, 0]


@pytest.mark.parametrize(
    ("statement", "value"),
    [
        ("UPDATE linker_decisions SET decision = %s", "maybe"),
        ("UPDATE link_check_sample SET source = %s", "chosen"),
        ("UPDATE link_check_labels SET label = %s", "unsure"),
        ("UPDATE link_check_labels SET labelled_by = %s", "someone"),
    ],
)
def test_the_linker_tables_take_only_their_words(seed: _Seed, statement: str, value: str) -> None:
    """0059's CHECKs: decision link/suggest/review/wait; source random/sweep_made; label
    right/wrong; labelled_by claude/lance."""
    _three_rows(seed.conn, seed.name("NAME"))

    with pytest.raises(psycopg.errors.CheckViolation):
        seed.conn.execute(statement, (value,))


def test_a_sample_row_has_one_label_by_each_labeller(seed: _Seed) -> None:
    """0059: UNIQUE (sample_id, labelled_by), so Done twice can't leave two of Lance's."""
    sample_id = _three_rows(seed.conn, seed.name("NAME"))

    with pytest.raises(psycopg.errors.UniqueViolation):
        seed.conn.execute(
            """INSERT INTO link_check_labels (sample_id, label, labelled_by, sure, basis)
               VALUES (%s, 'wrong', 'claude', false, ARRAY['file_tags'])""",
            (sample_id,),
        )
