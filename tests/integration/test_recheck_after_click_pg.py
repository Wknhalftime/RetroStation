"""The re-check job, and what a hand link queues (artist model phase 4.4 PR 1; SPEC S0, E5, E7;
AUD-R123).

A matching run reads a name's links once, decides the name's songs from them, and commits at the
end. Its guarded write sees a change of the name's status, so a second hand link on a name that is
already ``manual_matched``, which leaves that status as it is, goes unseen: the run then stores
results scored on the old links, and the matching the link queued skips those songs, no longer
pending. So a hand link also queues ``recheck_linked_songs_task``, after its commit and ahead of
the matching it queues today. The job reads the names again, puts back to pending the needs_review
and auto_rejected songs of those still matched, commits, and queues song matching for every
playlist with a pending song of them. It rests on one task running at a time (AUD-R017), not on
the queue's order. The merge and unmerge cases are in test_artist_merge_recheck_pg.py.

The clicks go through the real routes and the tasks run for real on the test database, one at a
time, from a queue in memory. MusicBrainz is the world's fake.

Three of these pass before the job exists: ``test_without_the_job_...`` shows the gap is real and
stays as the control, and ``test_a_reject_...`` and ``test_the_queue_has_one_worker`` are guards.
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from huey.storage import MemoryStorage  # type: ignore[import-untyped]
from psycopg.rows import dict_row
from structlog.testing import capture_logs

from backend.config import get_settings
from backend.db.repositories.broadcast_track_identities import PgBroadcastTrackIdentityRepository
from backend.domain.enums import LogNameLinkOrigin, MatchStatus
from backend.tasks import identity_matching_tasks
from backend.tasks.huey_app import huey
from tests.candidate_seed import AUTO
from tests.integration.recheck_click_seed import (
    JOB,
    MATCHING,
    ClickWorld,
    click_during_the_next_run,
    drain,
    names_of,
    queue_refusing,
    queued,
    queued_jobs,
    seen_at_enqueue,
    the_job,
)
from tests.lifespan_client import lifespan_client

pytestmark = pytest.mark.integration

PROCFILE = Path(__file__).resolve().parents[2] / "Procfile"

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


def _run_matching(world: ClickWorld) -> None:
    identity_matching_tasks.identity_matching_task.call_local(str(world.playlist_id))


# --- Row 1: a second hand link while a run is going -----------------------------------------------


class _SecondLink:
    """ALICE, matched by hand to the band. On that link "Poison" goes to review with the band's
    "Poison Ivy" and "Elected" is auto_rejected; the singer has the right file of each."""

    def __init__(self, world: ClickWorld) -> None:
        self.world = world
        self.name = world.name("ALICE", MatchStatus.MANUAL_MATCHED)
        world.link(self.name, world.band, origin=LogNameLinkOrigin.MANUAL)
        self.band_file = world.file_of(world.band, "Poison Ivy")
        self.right = {
            world.song(self.name, title): world.file_of(world.singer, title)
            for title in ("Poison", "Elected")
        }

    def link_the_singer_during_a_run(self) -> None:
        def click() -> None:
            self.world.click_link(self.name, self.world.singer)

        # Before any of the name's songs is written: after one is, the link waits for the run.
        with click_during_the_next_run(click, after_a_write=False):
            _run_matching(self.world)

    def results(self) -> dict[UUID, tuple[object, UUID | None]]:
        return {song: (self.world.outcome(song), self.world.shown(song)) for song in self.right}


def test_a_second_hand_link_made_during_a_run_leaves_no_song_on_the_old_links(
    world: ClickWorld,
) -> None:
    case = _SecondLink(world)

    case.link_the_singer_during_a_run()
    drain()

    assert case.results() == {song: (AUTO, file) for song, file in case.right.items()}


def test_without_the_job_the_old_links_results_stay(world: ClickWorld) -> None:
    """The control: the same clicks with the job lost. The matching the link queued runs, and
    skips the songs the run had just decided."""
    case = _SecondLink(world)

    case.link_the_singer_during_a_run()
    ran = drain(leaving_out={JOB})

    assert ran == [MATCHING]
    poison, elected = case.right
    assert (world.status(poison), world.shown(poison)) == (
        MatchStatus.NEEDS_REVIEW,
        case.band_file,
    )
    assert world.status(elected) == MatchStatus.AUTO_REJECTED


# --- What a hand link queues ----------------------------------------------------------------------


def test_a_hand_link_queues_the_job_after_its_commit_and_ahead_of_matching(
    world: ClickWorld,
) -> None:
    """One job for the name, however many playlists play its songs."""
    name = world.name("ALICE", MatchStatus.PENDING)
    another = world.another_playlist(world.song(name))

    with seen_at_enqueue(JOB, lambda: world.name_status(name)) as committed:
        world.click_link(name, world.singer)

    first, *rest = queued()
    assert first == (JOB, ([str(name)],))
    assert len(rest) == 2
    assert set(rest) == {(MATCHING, (str(p),)) for p in (world.playlist_id, another)}
    assert committed == [MatchStatus.MANUAL_MATCHED]


@pytest.mark.parametrize(
    "error",
    [sqlite3.OperationalError("database is locked"), RuntimeError("no queue")],
    ids=["storage", "any-other"],
)
def test_a_refused_job_warns_and_the_playlists_are_still_queued(
    world: ClickWorld, error: Exception
) -> None:
    """Row 6, E5: the link succeeds, and song matching is queued as it is today, whatever the
    queue raised."""
    name = world.name("ALICE", MatchStatus.PENDING)
    world.song(name)

    with capture_logs() as logs, queue_refusing(JOB, error) as sent:
        world.click_link(name, world.singer)

    assert sent == [JOB, MATCHING]
    assert queued() == [(MATCHING, (str(world.playlist_id),))]
    assert [entry for entry in logs if entry["log_level"] == "warning"], logs
    assert world.name_status(name) == MatchStatus.MANUAL_MATCHED


def test_a_hand_link_on_a_name_with_no_plays_queues_nothing(world: ClickWorld) -> None:
    """Row 7. The second half is the control: the same link once a playlist plays the song."""
    name = world.name("ALICE", MatchStatus.PENDING)
    song = world.song(name)
    world.unplay(song)

    world.click_link(name, world.singer)
    assert queued() == []

    world.play(song, world.playlist_id)
    world.click_link(name, world.singer)
    assert [names_of(job) for job in queued_jobs()] == [{name}]


def test_a_reject_of_the_name_queues_nothing(world: ClickWorld) -> None:
    """A guard: it holds today too."""
    name = world.name("ALICE", MatchStatus.AUTO_MATCHED)
    world.link(name, world.band)
    world.line(name, "Poison", MatchStatus.NEEDS_REVIEW)

    world.click_reject(name)

    assert queued() == []


# --- Row 3: what the job touches ------------------------------------------------------------------


@pytest.mark.parametrize("name_status", [MatchStatus.AUTO_MATCHED, MatchStatus.MANUAL_MATCHED])
def test_the_job_reopens_undecided_songs_only(world: ClickWorld, name_status: MatchStatus) -> None:
    """auto_matched, manual_matched and manual_rejected songs keep every field and their match
    row; so do a listed name's songs, whatever their status, and those of a name that is not
    matched. Each name is judged by itself: one that is left out stops no other."""
    job = the_job()
    refused = world.name("REFUSED ACT", MatchStatus.MANUAL_REJECTED)
    refused_song = world.line(refused, "Poison", MatchStatus.NEEDS_REVIEW)
    name = world.name("ALICE", name_status)
    world.link(name, world.band)
    listed = world.name("NOT AN ACT", MatchStatus.AUTO_MATCHED)
    world.link(listed, world.band)
    songs = {status: world.line(name, f"Song {status.value}", status) for status in MatchStatus}
    listed_songs = [
        world.line(listed, f"Song {status.value}", status)
        for status in (MatchStatus.NEEDS_REVIEW, MatchStatus.AUTO_REJECTED)
    ]
    file_id = world.file_of(world.band, "Poison")
    kept = [
        songs[status]
        for status in (
            MatchStatus.AUTO_MATCHED,
            MatchStatus.MANUAL_MATCHED,
            MatchStatus.MANUAL_REJECTED,
        )
    ] + [*listed_songs, refused_song]
    for song in (*kept, songs[MatchStatus.NEEDS_REVIEW]):
        world.show(song, file_id)
    before = world.snapshot(*kept)

    with world.listed("NOT AN ACT"):
        job.call_local([str(refused), str(name), str(listed)])

    assert world.snapshot(*kept) == before
    for status in (MatchStatus.PENDING, MatchStatus.NEEDS_REVIEW, MatchStatus.AUTO_REJECTED):
        assert world.status(songs[status]) == MatchStatus.PENDING, status


def test_the_job_queues_matching_for_each_playlist_with_a_pending_song(world: ClickWorld) -> None:
    """Queued by "has a pending song", not by songs reopened: a playlist whose song of the name
    was pending already is queued too. A playlist that plays only matched songs is not, nor one
    whose pending song is another name's. Each is queued once, however many of the names it
    plays. The songs are committed as pending before the first is queued.

    Nor does the job end as a completed ``matching_recheck``: that row's start is the watermark
    of the next targeted re-check, which would then skip the files changed before it."""
    job = the_job()
    name = world.name("ALICE")
    pending = world.line(name, "Poison", MatchStatus.PENDING)
    world.unplay(pending)
    reopened = world.line(name, "Elected", MatchStatus.NEEDS_REVIEW)
    matched = world.line(name, "Teenage", MatchStatus.AUTO_MATCHED)
    world.unplay(matched)
    another = world.another_playlist(pending)
    world.another_playlist(matched)
    fellow = world.name("BETTY")
    world.line(fellow, "Poison", MatchStatus.PENDING)
    not_asked = world.line(world.name("CAROL"), "Poison", MatchStatus.PENDING)
    world.unplay(not_asked)
    world.another_playlist(not_asked)

    with seen_at_enqueue(MATCHING, lambda: world.status(reopened)) as committed:
        job.call_local([str(name), str(fellow)])

    assert set(queued()) == {(MATCHING, (str(world.playlist_id),)), (MATCHING, (str(another),))}
    assert len(queued()) == 2
    assert committed == [MatchStatus.PENDING, MatchStatus.PENDING]
    completed = world.conn.execute(
        "SELECT task_type FROM progress_tracking WHERE status = 'completed'"
    ).fetchall()
    assert "matching_recheck" not in {row["task_type"] for row in completed}


def test_a_playlist_the_queue_refuses_is_logged_and_the_job_ends(world: ClickWorld) -> None:
    """The hand-off goes through ``enqueue_or_log`` (AUD-R014): each refusal is a system log and
    stops no other playlist, and the reopened songs stay pending for the next re-check."""
    job = the_job()
    name = world.name("ALICE")
    song = world.line(name, "Poison", MatchStatus.NEEDS_REVIEW)
    world.another_playlist(song)

    with queue_refusing(MATCHING) as sent:
        job.call_local([str(name)])

    assert sent == [MATCHING, MATCHING]
    assert world.status(song) == MatchStatus.PENDING
    assert _system_logs(world).count(f"{MATCHING}_enqueue_failed") == 2


def test_a_job_that_fails_leaves_a_failed_row_and_changes_nothing(
    world: ClickWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D13's envelope (``task_failure_telemetry``): the error is on record and still raised. It
    comes at the second name, once the first name's songs are rewound, and the job commits all
    its names or none."""
    job = the_job()
    names = [world.name("ALICE"), world.name("BETTY")]
    songs = [world.line(name, "Poison", MatchStatus.NEEDS_REVIEW) for name in names]
    rewind = PgBroadcastTrackIdentityRepository.rewind_on_link
    rewound: list[UUID] = []

    def failing_at_the_second(repo: PgBroadcastTrackIdentityRepository, name_id: UUID) -> None:
        if rewound:
            raise RuntimeError("the second name")
        rewind(repo, name_id)
        rewound.append(name_id)

    monkeypatch.setattr(PgBroadcastTrackIdentityRepository, "rewind_on_link", failing_at_the_second)
    with pytest.raises(RuntimeError, match="the second name"):
        job.call_local([str(name) for name in names])

    rows = world.conn.execute("SELECT status FROM progress_tracking").fetchall()
    assert [row["status"] for row in rows] == ["failed"]
    assert [world.status(song) for song in songs] == [MatchStatus.NEEDS_REVIEW] * 2
    assert queued() == []


def _system_logs(world: ClickWorld) -> list[str]:
    rows = world.conn.execute("SELECT message FROM system_logs WHERE level = 'ERROR'").fetchall()
    return [str(row["message"]) for row in rows]


# --- Row 4, E7: a decision between the click and its job ------------------------------------------


@pytest.mark.parametrize("decision", ["reject", "unmatch"])
def test_a_reject_or_unmatch_made_before_the_job_runs_stays(
    world: ClickWorld, decision: str
) -> None:
    """The name is no longer matched when the job reads it, so the job leaves its songs as the
    decision left them. Each song is then needs_review or auto_rejected, which the job would
    reopen if it did not look."""
    name = world.name("ALICE", MatchStatus.PENDING)
    songs = [world.song(name, title) for title in ("Poison", "Elected")]
    world.file_of(world.band, "Poison Ivy")

    world.click_link(name, world.band)
    assert [names_of(job) for job in queued_jobs()] == [{name}]
    _run_matching(world)
    decide: Callable[[UUID], None] = {
        "reject": world.click_reject,
        "unmatch": world.click_unmatch,
    }[decision]
    decide(name)
    left = world.snapshot(*songs)
    assert {world.status(song) for song in songs} <= {
        MatchStatus.NEEDS_REVIEW,
        MatchStatus.AUTO_REJECTED,
    }

    drain()

    assert world.snapshot(*songs) == left


# --- Row 12: one queue, one worker ----------------------------------------------------------------


def test_the_job_and_matching_share_one_queue_at_one_priority() -> None:
    job = the_job()
    matching = identity_matching_tasks.identity_matching_task

    assert job.huey is matching.huey is huey
    assert job.s([]).priority == matching.s("playlist").priority


def test_the_queue_has_one_worker() -> None:
    """AUD-R017, which the job rests on. A guard: it holds today too."""
    lines = PROCFILE.read_text(encoding="utf-8").splitlines()
    consumers = [
        line for line in lines if "worker_main.huey" in line and not line.lstrip().startswith("#")
    ]

    assert len(consumers) == 1
    words = consumers[0].split()
    assert words[words.index("-w") + 1] == "1"
