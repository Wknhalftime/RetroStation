"""The world of Unlink and Replace's tests (artist model phase 5 PR 2; SPEC S5 to S7a, E1 to E7).

``LinkWorld`` is the click world of phase 4.4 (``ClickWorld``: the real routes, the real tasks and
the matching queue in memory, on PostgreSQL) with the clicks this PR adds and songs on air. A song
is on air by its match to a file, and ``on_air`` says what may keep it there: whose spelling the
file is under, and who the file's own performance credits. Every file's work also has a performance
by everybody, with no file, unless a test says otherwise: it must never keep a song, since only the
file's own performance counts.

``queue_in_memory`` and ``link_world`` are the fixtures' bodies, for the two files that use them.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from huey.storage import MemoryStorage  # type: ignore[import-untyped]
from psycopg.rows import dict_row

from backend.config import get_settings
from backend.domain.catalog import Artist
from backend.domain.enums import LogNameLinkOrigin, LogNameLinkState, MatchStatus
from backend.tasks import identity_matching_tasks
from backend.tasks.huey_app import huey
from tests.integration import credit_picks_seed as picks
from tests.integration.recheck_click_seed import NAMES, ClickWorld
from tests.lifespan_client import lifespan_client

# psycopg's async pool needs the selector event loop on Windows (as tests/routers does).
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

AUTO = MatchStatus.AUTO_MATCHED
ELSEWHERE = "Some Compilation"
IN_REVIEW = {"match_status": "needs_review", "reason_code": "USER_UNMATCHED"}


@contextmanager
def queue_in_memory(db_url: str) -> Iterator[TestClient]:
    """The app and the tasks on the test database, the queue in memory; the token bypassed."""
    patch = pytest.MonkeyPatch()
    patch.setattr(huey, "storage", MemoryStorage(huey.name))
    patch.setenv("DATABASE_URL", db_url)
    patch.setenv("RETROSTATION_SKIP_BOOT_MIGRATIONS", "1")
    get_settings.cache_clear()
    from backend.dependencies import get_current_token
    from backend.main import app

    async def _token() -> str:
        return "test-token"

    app.dependency_overrides[get_current_token] = _token
    try:
        with lifespan_client(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()
        patch.undo()


@contextmanager
def link_world(client: TestClient, db_url: str) -> Iterator[LinkWorld]:
    huey.flush()
    with (
        psycopg.connect(db_url, row_factory=dict_row, autocommit=True) as conn,
        pytest.MonkeyPatch.context() as patch,
    ):
        built = LinkWorld(conn, client)
        patch.setattr(
            identity_matching_tasks,
            "MusicBrainzApiClient",
            lambda *_a, **_k: nullcontext(built.mb),
        )
        yield built


class LinkWorld(ClickWorld):
    # --- the clicks ----------------------------------------------------------------------------

    def unlink(self, name_id: UUID, artist_id: str) -> httpx.Response:
        return self.client.delete(f"{NAMES}/{name_id}/links/{artist_id}")

    def replace(
        self, name_id: UUID, artist_id: str, target: str, *, target_name: str | None = None
    ) -> httpx.Response:
        body = {"target_artist_id": target}
        if target_name is not None:
            body["target_name"] = target_name
        return self.client.post(f"{NAMES}/{name_id}/links/{artist_id}/replace", json=body)

    def add(self, name_id: UUID, target: str, *, target_name: str | None = None) -> httpx.Response:
        """Add a performer: the name's Resolve."""
        body = {"match_status": "manual_matched", "target_artist_id": target}
        if target_name is not None:
            body["target_name"] = target_name
        return self.client.post(f"{NAMES}/{name_id}/resolve", json=body)

    def preview(self, name_id: UUID, artist_id: str, target: str | None = None) -> httpx.Response:
        params = {} if target is None else {"target": target}
        return self.client.get(
            f"{NAMES}/{name_id}/links/{artist_id}/off-air-preview", params=params
        )

    # --- seeding -------------------------------------------------------------------------------

    def on_air(
        self,
        name_id: UUID,
        title: str,
        *,
        status: MatchStatus = AUTO,
        under: str = ELSEWHERE,
        credit: Sequence[Artist] = (),
        by_mbid: Sequence[str] = (),
        plays: int = 1,
        others: bool = True,
    ) -> UUID:
        """The name's song *title*, matched to a file under the spelling *under* whose own
        performance credits *credit* and *by_mbid* (none of either: it has no performance).
        Without *others* its work has no other performance, so a matching run reaches the file
        only through its own credit."""
        song_id = self.line(name_id, title, status)
        for _ in range(plays - 1):
            self.play(song_id, self.playlist_id)
        file_id = self.file(under, title)
        row = self.conn.execute(
            "SELECT work_id FROM library_files WHERE id = %s", (file_id,)
        ).fetchone()
        assert row is not None
        if others:
            everybody = self.conn.execute("SELECT id FROM artists").fetchall()
            picks.performance(self.conn, row["work_id"], [], credit=[r["id"] for r in everybody])
        if credit or by_mbid:
            picks.performance(
                self.conn,
                row["work_id"],
                [file_id],
                credit=[artist.id for artist in credit],
                by_mbid=by_mbid,
            )
        self.show(song_id, file_id)
        return song_id

    # --- reading -------------------------------------------------------------------------------

    def links(self, name_id: UUID) -> dict[str, tuple[str, str]]:
        """Each of the name's links by artist id: its state and its origin."""
        rows = self.conn.execute(
            "SELECT artist_id, state, origin FROM log_name_links WHERE broadcast_artist_id = %s",
            (name_id,),
        ).fetchall()
        return {str(r["artist_id"]): (r["state"], r["origin"]) for r in rows}

    def name_row(self, name_id: UUID) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT match_status, reason_code FROM broadcast_artists WHERE id = %s", (name_id,)
        ).fetchone()
        assert row is not None
        return dict(row)

    def song_row(self, song_id: UUID) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT match_status, reason_code FROM track_identities WHERE id = %s", (song_id,)
        ).fetchone()
        assert row is not None
        return dict(row)

    def everything(self) -> dict[str, list[str]]:
        """Every row an Unlink or a Replace may write, as text: to show that nothing was."""
        tables = (
            "broadcast_artists",
            "log_name_links",
            "track_identities",
            "matches",
            "artists",
            "credit_pick_proposals",
            "library_suggestions",
        )
        return {
            table: sorted(
                json.dumps(row["held"], sort_keys=True)
                for row in self.conn.execute(
                    f"SELECT to_jsonb(t) AS held FROM {table} t"  # noqa: S608 - fixed names
                ).fetchall()
            )
            for table in tables
        }


def counts_of(body: dict[str, Any]) -> tuple[int, int, int, int, int]:
    """Songs and plays going off air, then songs staying: by hand, own spelling, credit."""
    off, kept = body["off_air"], body["kept"]
    return off["lines"], off["plays"], kept["manual"], kept["same_name"], kept["credited"]


@dataclass(frozen=True)
class Pair:
    """A log name with two performers, and a song of every kind under it."""

    name: UUID
    nelly: Artist
    edge: Artist
    stays: dict[str, UUID]
    goes: dict[str, UUID]

    # What unlinking Edge takes off air and keeps on air (``counts_of``).
    COUNTS = (3, 3 + 5 + 7, 1, 1, 2)


def seed_pair(world: LinkWorld, *, nellys: LogNameLinkOrigin = LogNameLinkOrigin.MANUAL) -> Pair:
    """JAGGED EDGE/NELLY. Edge is unlinked in the tests; *nellys* is the origin of the link that
    is left. Each kind of song has its own number of plays."""
    nelly = world.artist("Nelly", "0f000000-0000-4000-8000-0000000000a1")
    edge = world.artist("Jagged Edge", "0f000000-0000-4000-8000-0000000000a2")
    name = world.name("JAGGED EDGE/NELLY", MatchStatus.MANUAL_MATCHED)
    world.link(name, nelly, origin=nellys)
    world.link(name, edge, origin=LogNameLinkOrigin.MANUAL)
    stays = {
        "nellys": world.on_air(name, "Hot in Herre", credit=[nelly], plays=11),
        "both": world.on_air(name, "Where the Party At", credit=[edge, nelly], plays=13),
        "own spelling": world.on_air(name, "Grillz", under="Jagged Edge/Nelly", plays=17),
        "by hand": world.on_air(
            name, "Promise", status=MatchStatus.MANUAL_MATCHED, credit=[edge], plays=19
        ),
        "rejected by hand": world.line(name, "Gotta Be", MatchStatus.MANUAL_REJECTED),
    }
    goes = {
        "edges": world.on_air(name, "Let's Get Married", credit=[edge], plays=3),
        "edges, own spelling": world.on_air(name, "He Can't Love U", under="Jagged Edge", plays=5),
        "nobody's": world.on_air(name, "Goodbye", plays=7),
        "in review": world.on_air(
            name, "Walked Outta Heaven", status=MatchStatus.NEEDS_REVIEW, credit=[nelly], plays=23
        ),
        "rejected by the matcher": world.on_air(
            name, "I Gotta", status=MatchStatus.AUTO_REJECTED, credit=[nelly], plays=29
        ),
        "pending": world.line(name, "Girl Is Mine", MatchStatus.PENDING),
    }
    return Pair(name=name, nelly=nelly, edge=edge, stays=stays, goes=goes)


SUGGESTED = LogNameLinkState.SUGGESTED
REJECTED = LogNameLinkState.REJECTED
