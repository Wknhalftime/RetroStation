"""Merging or unmerging two artists re-checks the songs it may change (artist model phase 4.4 PR 1;
SPEC S0, S1b, E5; Lance, 2026-12-31: "Yes"; AUD-R123).

Song matching reads a name's files through its links' merge groups (AUD-R121), so a Merge or an
Unmerge changes what the names linked into either group can match, and changes no log name: the
matcher's guarded write can't see it. After its commit the route reads the matched names with an
active link into either group that have a pending, needs_review or auto_rejected song, and queues
one ``recheck_linked_songs_task`` for them; none, and it queues nothing. The read comes after the
commit, so a run that starts in between is not missed. A failing read or a refused queue can't fail
the click; a connection lost after the commit still answers 503 from the request's teardown, which
is accepted.

The clicks go through the real routes and the tasks run for real on the test database, one at a
time, from a queue in memory. ``..._without_the_job_...`` passes before the job exists: it shows
the gap is real, and stays as the control.
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import nullcontext
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from huey.storage import MemoryStorage  # type: ignore[import-untyped]
from psycopg.rows import dict_row
from structlog.testing import capture_logs

from backend.config import get_settings
from backend.domain.catalog import Artist
from backend.domain.enums import LogNameLinkState, MatchStatus
from backend.domain.system import StorageUnavailableError
from backend.services.repository_factory import RepositoryFactory
from backend.tasks import identity_matching_tasks
from backend.tasks.huey_app import huey
from tests.candidate_seed import AUTO
from tests.integration.recheck_click_seed import (
    JOB,
    UNDECIDED,
    ClickWorld,
    click_during_the_next_run,
    drain,
    names_of,
    queue_refusing,
    queued,
    queued_jobs,
    seen_at_enqueue,
)
from tests.lifespan_client import lifespan_client

pytestmark = pytest.mark.integration

# psycopg's async pool needs the selector event loop on Windows (as tests/routers does).
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@pytest.fixture(scope="module")
def app_client(_migrated_db_url: str) -> Iterator[TestClient]:
    """The app and the tasks on the test database, the queue in memory; the token bypassed."""
    patch = pytest.MonkeyPatch()
    patch.setattr(huey, "storage", MemoryStorage(huey.name))
    patch.setenv("DATABASE_URL", _migrated_db_url)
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


@pytest.fixture
def world(
    app_client: TestClient, migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[ClickWorld]:
    huey.flush()
    with psycopg.connect(migrated_db, row_factory=dict_row, autocommit=True) as conn:
        built = ClickWorld(conn, app_client)
        monkeypatch.setattr(
            identity_matching_tasks,
            "MusicBrainzApiClient",
            lambda *_a, **_k: nullcontext(built.mb),
        )
        yield built


# --- Row 2: a click while a run is going ----------------------------------------------------------


class _Click:
    """ALICE, linked to the band, and one click, a Merge of the band into the singer or its
    Unmerge, with what each song shows on the old links and what it must show on the new ones.

    - Merge: on the band's files alone "Poison" is in review with "Poison Ivy" and "Elected" is
      auto_rejected. The singer has the right file of each, so both match.
    - Unmerge: through the merge "Poison" is in review with the singer's "Poison Ivy" and
      "Elected" with the singer's "Elected One". On the band's files alone "Poison" is in
      review with the band's own, weaker "Poison Arrow", and "Elected" shows nothing."""

    def __init__(self, world: ClickWorld, action: str) -> None:
        self.world = world
        self.action = action
        self.name = world.name("ALICE")
        world.link(self.name, world.band)
        self.old: dict[str, tuple[MatchStatus, UUID | None]]
        self.new: dict[str, tuple[MatchStatus, UUID | None]]
        if action == "merge":
            ivy = world.file_of(world.band, "Poison Ivy")
            self.old = {
                "Poison": (MatchStatus.NEEDS_REVIEW, ivy),
                "Elected": (MatchStatus.AUTO_REJECTED, None),
            }
            self.new = {
                title: (AUTO[0], world.file_of(world.singer, title))
                for title in ("Poison", "Elected")
            }
        else:
            world.merge(world.band, into=world.singer)
            ivy = world.file_of(world.singer, "Poison Ivy")
            officials = world.file_of(world.singer, "Elected One")
            arrow = world.file_of(world.band, "Poison Arrow")
            self.old = {
                "Poison": (MatchStatus.NEEDS_REVIEW, ivy),
                "Elected": (MatchStatus.NEEDS_REVIEW, officials),
            }
            self.new = {
                "Poison": (MatchStatus.NEEDS_REVIEW, arrow),
                "Elected": (MatchStatus.AUTO_REJECTED, None),
            }

    def click(self) -> None:
        if self.action == "merge":
            self.world.click_merge(self.world.band, into=self.world.singer)
        else:
            self.world.click_unmerge(self.world.band)

    def songs_with_a_click_during_their_run(
        self, *, after_a_write: bool, one_decided_before: bool
    ) -> dict[str, UUID]:
        """The two songs, matched by a run that the click interrupts. With *one_decided_before*,
        an earlier run decided "Elected" on the old links; else both are still pending."""
        songs = {"Elected": self.world.song(self.name, "Elected")}
        if one_decided_before:
            self._run()
            assert self._result(songs["Elected"]) == self.old["Elected"]
        songs["Poison"] = self.world.song(self.name, "Poison")
        with click_during_the_next_run(self.click, after_a_write=after_a_write):
            self._run()
        # The gap: the run stored what it had read before the click.
        assert self.results(songs) == self.old
        return songs

    def _run(self) -> None:
        identity_matching_tasks.identity_matching_task.call_local(str(self.world.playlist_id))

    def _result(self, song: UUID) -> tuple[MatchStatus, UUID | None]:
        return self.world.status(song), self.world.shown(song)

    def results(self, songs: dict[str, UUID]) -> dict[str, tuple[MatchStatus, UUID | None]]:
        return {title: self._result(song) for title, song in songs.items()}


CLICKS = pytest.mark.parametrize("action", ["merge", "unmerge"])


@CLICKS
@pytest.mark.parametrize("after_a_write", [False, True], ids=["before-the-write", "after-a-write"])
@pytest.mark.parametrize("one_decided_before", [False, True], ids=["all-pending", "one-decided"])
def test_a_click_during_a_run_leaves_no_song_on_the_old_groups(
    world: ClickWorld, action: str, after_a_write: bool, one_decided_before: bool
) -> None:
    case = _Click(world, action)
    songs = case.songs_with_a_click_during_their_run(
        after_a_write=after_a_write, one_decided_before=one_decided_before
    )

    drain()

    assert case.results(songs) == case.new


@CLICKS
def test_without_the_job_the_old_groups_results_stay(world: ClickWorld, action: str) -> None:
    """The control: the same click with the job lost."""
    case = _Click(world, action)
    songs = case.songs_with_a_click_during_their_run(after_a_write=False, one_decided_before=False)

    drain(leaving_out={JOB})

    assert case.results(songs) == case.old


# --- Row 8: a suggestion reached only through the merge -------------------------------------------


def test_after_an_unmerge_a_suggestion_reached_only_through_it_is_gone(world: ClickWorld) -> None:
    """No run is going here. Read from the stored rows: the queue's page hides such a
    suggestion already."""
    name = world.name("ALICE")
    world.link(name, world.band)
    world.merge(world.band, into=world.singer)
    song = world.line(name, "Poison", MatchStatus.NEEDS_REVIEW)
    world.show(song, world.file_of(world.singer, "Poison Ivy"))

    world.click_unmerge(world.band)
    drain()

    assert (world.status(song), world.shown(song)) == (MatchStatus.AUTO_REJECTED, None)


# --- Row 5: when a job is queued, and for whom ----------------------------------------------------


def _set_up(world: ClickWorld, action: str) -> None:
    """The merge an unmerge takes apart."""
    if action == "unmerge":
        world.merge(world.band, into=world.singer)


def _click(world: ClickWorld, action: str) -> None:
    if action == "merge":
        world.click_merge(world.band, into=world.singer)
    else:
        world.click_unmerge(world.band)


@CLICKS
@pytest.mark.parametrize("song_status", UNDECIDED)
def test_an_open_song_of_a_matched_name_queues_one_job(
    world: ClickWorld, action: str, song_status: MatchStatus
) -> None:
    """And only the job, after the click's commit."""
    _set_up(world, action)
    name = world.name("ALICE")
    world.link(name, world.band)
    world.line(name, "Poison", song_status)

    with seen_at_enqueue(JOB, lambda: world.primary_of(world.band)) as committed:
        _click(world, action)

    assert queued() == [(JOB, ([str(name)],))]
    assert committed == [world.singer.id if action == "merge" else None]


@CLICKS
def test_the_one_job_names_every_matched_name_linked_into_either_group(
    world: ClickWorld, action: str
) -> None:
    """Either side of the click, any member of its groups, matched automatically or by hand: the
    root the singer is merged into, and an act merged into the band itself, included. Not
    a name that isn't matched, one whose link is only suggested or was rejected, one with no
    open song, or one linked elsewhere."""
    fellow = world.artist("the fellow", str(uuid4()))
    stranger = world.artist("the stranger", str(uuid4()))
    root = world.artist("the root", str(uuid4()))
    member = world.artist("the member", str(uuid4()))
    world.merge(fellow, into=world.singer)
    world.merge(world.singer, into=root)
    world.merge(member, into=world.band)
    _set_up(world, action)

    def name(
        spelling: str,
        *acts: Artist,
        status: MatchStatus = MatchStatus.AUTO_MATCHED,
        state: LogNameLinkState = LogNameLinkState.ACTIVE,
        song: MatchStatus = MatchStatus.NEEDS_REVIEW,
    ) -> UUID:
        name_id = world.name(spelling, status)
        for act in acts:
            world.link(name_id, act, state=state)
        world.line(name_id, "Poison", song)
        return name_id

    wanted = {
        name("THE BAND", world.band),
        name("THE SINGER", world.singer, status=MatchStatus.MANUAL_MATCHED),
        name("THE FELLOW", fellow),
        name("THE ROOT", root),
        name("THE MEMBER", member),
        name("BOTH", world.band, world.singer),
    }
    name("PENDING NAME", world.band, status=MatchStatus.PENDING)
    name("NAME IN REVIEW", world.band, status=MatchStatus.NEEDS_REVIEW)
    name("REJECTED NAME", world.band, status=MatchStatus.MANUAL_REJECTED)
    name("SUGGESTED", world.band, state=LogNameLinkState.SUGGESTED)
    name("REFUSED", world.band, state=LogNameLinkState.REJECTED)
    name("ALL MATCHED", world.band, song=MatchStatus.AUTO_MATCHED)
    name("ELSEWHERE", stranger)

    _click(world, action)

    assert [names_of(job) for job in queued()] == [wanted]


@CLICKS
def test_with_no_open_song_nothing_is_queued(world: ClickWorld, action: str) -> None:
    """Matched and hand-rejected songs only. Then, as the control, the opposite click once one
    of the name's songs is in review: that one queues its job."""
    _set_up(world, action)
    name = world.name("ALICE")
    world.link(name, world.band)
    for status in (
        MatchStatus.AUTO_MATCHED,
        MatchStatus.MANUAL_MATCHED,
        MatchStatus.MANUAL_REJECTED,
    ):
        world.line(name, f"Song {status.value}", status)

    _click(world, action)
    assert queued() == []

    world.line(name, "Poison", MatchStatus.NEEDS_REVIEW)
    _click(world, "unmerge" if action == "merge" else "merge")
    assert [names_of(job) for job in queued()] == [{name}]


def test_a_repeat_a_404_and_a_409_queue_nothing(world: ClickWorld) -> None:
    """ALICE has an open song throughout, so each click that does change the groups queues her
    job, and each that changes nothing queues none."""
    name = world.name("ALICE")
    world.link(name, world.band)
    world.link(name, world.singer)
    world.line(name, "Poison", MatchStatus.NEEDS_REVIEW)
    band, singer = world.band.id, world.singer.id

    assert world.delete_merge(band).status_code == 204  # not merged: nothing to undo
    assert world.post_merge(band, "no-such-artist").status_code == 404
    assert world.post_merge("no-such-artist", band).status_code == 404
    assert world.delete_merge("no-such-artist").status_code == 404
    assert world.post_merge(band, band).status_code == 409
    assert queued() == []

    world.click_merge(world.band, into=world.singer)
    assert [names_of(job) for job in queued_jobs()] == [{name}]
    huey.flush()
    assert world.post_merge(band, singer).status_code == 204  # the same merge again
    assert world.post_merge(singer, band).status_code == 409  # a cycle
    assert queued() == []

    world.click_unmerge(world.band)
    assert [names_of(job) for job in queued_jobs()] == [{name}]
    huey.flush()
    assert world.delete_merge(band).status_code == 204  # the same unmerge again
    assert queued() == []


# --- Row 6, E5: a failing read or a refused queue can't fail the click; a failed commit does ------


def _warnings(logs: list[dict[str, object]]) -> list[dict[str, object]]:
    return [entry for entry in logs if entry["log_level"] == "warning"]


@CLICKS
def test_a_failed_commit_answers_503_and_queues_nothing(
    world: ClickWorld, action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The click is not stored, and the curator is told so."""
    _set_up(world, action)
    name = world.name("ALICE")
    world.link(name, world.band)
    world.line(name, "Poison", MatchStatus.NEEDS_REVIEW)
    before = world.primary_of(world.band)

    def lost(_repos: RepositoryFactory) -> None:
        raise StorageUnavailableError("the commit could not reach the database")

    monkeypatch.setattr(RepositoryFactory, "commit_or_unavailable", lost)
    if action == "merge":
        response = world.post_merge(world.band.id, world.singer.id)
    else:
        response = world.delete_merge(world.band.id)

    assert response.status_code == 503, response.text
    assert queued() == []
    assert world.primary_of(world.band) == before


@CLICKS
@pytest.mark.parametrize(
    "error",
    [sqlite3.OperationalError("database is locked"), RuntimeError("no queue")],
    ids=["storage", "any-other"],
)
def test_a_refused_queue_warns_and_the_click_still_succeeds(
    world: ClickWorld, action: str, error: Exception
) -> None:
    """Whatever the queue raised. The songs keep their old result until a later re-check (E5,
    accepted)."""
    _set_up(world, action)
    name = world.name("ALICE")
    world.link(name, world.band)
    song = world.line(name, "Poison", MatchStatus.NEEDS_REVIEW)

    with capture_logs() as logs, queue_refusing(JOB, error) as sent:
        _click(world, action)

    assert sent == [JOB]
    assert _warnings(logs), logs
    assert world.primary_of(world.band) == (world.singer.id if action == "merge" else None)
    assert world.status(song) == MatchStatus.NEEDS_REVIEW


@CLICKS
def test_a_failing_read_after_the_commit_warns_and_the_click_still_succeeds(
    world: ClickWorld, action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The links' table is away from the moment the route has committed, so its read of the names
    fails in PostgreSQL. The click is stored all the same, and answers 204."""
    _set_up(world, action)
    name = world.name("ALICE")
    world.link(name, world.band)
    world.line(name, "Poison", MatchStatus.NEEDS_REVIEW)
    commit = RepositoryFactory.commit_or_unavailable
    committed: list[str | None] = []

    def commit_then_lose_the_links(repos: RepositoryFactory) -> None:
        commit(repos)
        if not committed:
            committed.append(world.primary_of(world.band))
            world.conn.execute("ALTER TABLE log_name_links RENAME TO log_name_links_away")

    monkeypatch.setattr(RepositoryFactory, "commit_or_unavailable", commit_then_lose_the_links)
    try:
        with capture_logs() as logs:
            _click(world, action)
    finally:
        if committed:
            world.conn.execute("ALTER TABLE log_name_links_away RENAME TO log_name_links")

    expected = world.singer.id if action == "merge" else None
    assert committed == [expected], "the route made no commit of its own before reading the names"
    assert _warnings(logs), logs
    assert world.primary_of(world.band) == expected
    assert queued() == []
