"""A matched file whose work comes only through its recording (artist model phase 4.4 PR 1, carried
over from 4.3 PR 2b; SPEC 4.3 D19; AUD-R122).

Before it stores a new match's performance, song matching works out the main copy the run will
leave the work, and takes that copy's performance as the work's default. It does so only for the
file's own work: for a file with no work of its own, whose recording has one, the run stores no
main copy, so the work keeps its stored default. This characterises code that shipped with 4.3 and
had no test; it passes today, and fails if ``settle`` drops its ``work.work_id ==
result.work_id`` condition.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import nullcontext

import psycopg
import pytest
from huey.storage import MemoryStorage  # type: ignore[import-untyped]
from psycopg.rows import dict_row

from backend.config import get_settings
from backend.tasks import identity_matching_tasks
from backend.tasks.huey_app import huey
from tests.candidate_seed import AUTO
from tests.integration.keep_master_seed import ALICE, CAROL, MasterWorld

pytestmark = pytest.mark.integration


@pytest.fixture
def world(migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[MasterWorld]:
    monkeypatch.setattr(huey, "storage", MemoryStorage(huey.name))
    monkeypatch.setenv("DATABASE_URL", migrated_db)
    get_settings.cache_clear()
    with psycopg.connect(migrated_db, row_factory=dict_row, autocommit=True) as conn:
        built = MasterWorld(conn)
        built.mark_built()
        monkeypatch.setattr(
            identity_matching_tasks,
            "MusicBrainzApiClient",
            lambda *_a, **_k: nullcontext(built.mb),
        )
        yield built
    get_settings.cache_clear()


def test_a_work_reached_only_through_the_recording_keeps_its_stored_default(
    world: MasterWorld,
) -> None:
    """The work has no main copy stored. Its own file is Carol's, on her performance. Alice's line
    matches Alice's file, which has only a recording of the work. The work's stored default is
    none, so the line matches and stores no performance. Working out a main copy here would pick
    Carol's file, make her performance the default, and send Alice's line to review."""
    carols = world.copy(CAROL)
    world.perform(world.carol, files=[carols])
    alices = world.copy(ALICE, through_recording=True)
    world.conn.execute("UPDATE library_files SET work_id = NULL WHERE id = %s", (alices,))
    song = world.song(world.linked_name(world.alice))

    identity_matching_tasks.identity_matching_task.call_local(str(world.playlist_id))

    assert (world.outcome(song), world.shown(song)) == (AUTO, alices)
    assert world.stored(song) == {None}
    assert world.master() is None
