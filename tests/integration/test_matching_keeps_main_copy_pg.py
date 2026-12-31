"""Song matching keeps a song's main copy (artist model phase 4.3 PR 2b follow-up; SPEC D19;
AUD-R122; Lance, 2026-12-30: "Keep the main copy").

Lance was asked "Should matching keep a song's main copy while its file is still there?" and
picked "Keep the main copy": matching never replaces a main copy whose file is still there; it
picks one only when there is none, and does that before 2b (S3) decides.

So, for a new match, automatic (the identity task) or by hand (the resolve route):

1. A work's master whose file is present and still the work's is never changed, auto or manual,
   even when the post-run recalculation (``recalculate_song_masters``) cannot reach it through
   ``recordings`` or a better-scoring file exists (the Gilmour case on the 2a copy).
2. A work with no master, or whose automatic master's file is missing, gets one picked from the
   work's own files (``library_files.work_id``) by today's master rules: for an automatic match,
   before S3 asks, so S3 answers from the default the line will really have.
3. The matching dry run works out the same pick without storing it, so it gives the task's
   answer.
4. When S3 is skipped because ``library.performances_built`` is not set, the run says so once,
   at INFO (D18 ask 9(c)), like ``credit_picks_waiting``.

Every case runs through the identity task itself (``identity_matching_task``), the resolve route
or the dry run's ``run``, never a service alone: the defect sits in the task's post-commit step.
MusicBrainz is the world's fake; no file carries a recording MBID, so no Step B search is made.
A manual master whose file is missing stays as matching leaves it today (characterisation).
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from typing import Any
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from huey.storage import MemoryStorage  # type: ignore[import-untyped]
from psycopg.rows import dict_row
from structlog.testing import capture_logs

from backend.config import get_settings
from backend.domain.enums import MatchStatus, ReasonCode
from backend.domain.library import PERFORMANCES_BUILT_SETTING
from backend.tasks import identity_matching_tasks
from backend.tasks.huey_app import huey
from tests.candidate_seed import AUTO, Outcome
from tests.integration.keep_master_seed import ALICE, CAROL, DAVE, MasterWorld, dry_run_entry
from tests.lifespan_client import lifespan_client
from tests.scripts.gate_world import load_tool

pytestmark = pytest.mark.integration

REVIEW: Outcome = (MatchStatus.NEEDS_REVIEW, ReasonCode.NO_PERFORMANCE_BY_PERFORMER)
WAITING = "match_performances_waiting"

# psycopg's async pool needs the selector event loop on Windows (as tests/routers/conftest.py).
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@pytest.fixture(scope="module", autouse=True)
def queue_in_memory() -> Iterator[None]:
    """Any hand-off lands in memory, never in a worker's queue file."""
    patch = pytest.MonkeyPatch()
    patch.setattr(huey, "storage", MemoryStorage(huey.name))
    yield
    patch.undo()


@pytest.fixture(scope="module")
def on_test_db(_migrated_db_url: str) -> Iterator[None]:
    """DATABASE_URL names the test database for the module, so the task and the route use it."""
    patch = pytest.MonkeyPatch()
    patch.setenv("DATABASE_URL", _migrated_db_url)
    patch.setenv("RETROSTATION_SKIP_BOOT_MIGRATIONS", "1")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
    patch.undo()


@pytest.fixture(scope="module")
def app_client(on_test_db: None) -> Iterator[TestClient]:
    """The app on the test database, its lifespan run once per module; only the token is
    bypassed."""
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


@pytest.fixture
def world(migrated_db: str, on_test_db: None) -> Iterator[MasterWorld]:
    with psycopg.connect(migrated_db, row_factory=dict_row, autocommit=True) as conn:
        built = MasterWorld(conn)
        built.mark_built()
        yield built


@pytest.fixture
def run_task(world: MasterWorld, monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """The identity task on the world's playlist, as Huey runs it, with the world's MusicBrainz."""
    monkeypatch.setattr(
        identity_matching_tasks,
        "MusicBrainzApiClient",
        lambda *_a, **_k: nullcontext(world.mb),
    )

    def run() -> None:
        identity_matching_tasks.identity_matching_task.call_local(str(world.playlist_id))

    return run


def _match_by_hand(client: TestClient, song: UUID, file_id: UUID) -> None:
    response = client.post(
        f"/api/v1/matching/identities/{song}/resolve",
        json={"match_status": "manual_matched", "library_file_id": str(file_id)},
    )
    assert response.status_code == 200, response.text


def _dry_run(dsn: str) -> dict[str, Any]:
    sections: dict[str, Any] = load_tool("dry_run_matching").run(dsn, "identity")["sections"]
    return sections


# --- 1. A present master of the work is never changed ---------------------------------------------


@pytest.mark.parametrize("master_on_recording", [False, True], ids=["off-recordings", "on-one"])
def test_the_task_keeps_a_present_master(
    world: MasterWorld, run_task: Callable[[], None], master_on_recording: bool
) -> None:
    """The Gilmour case: the work's automatic master is Alice's MP3, present and the work's own.
    Carol's FLAC of the same work scores higher and sits on a recording of the work. Alice's
    line auto-matches the master's file and S3 answers ``default`` (Alice's own). After the run
    the master is still Alice's and the line plays it; today's post-run recalculation moves it to
    Carol's file, through ``recordings``, so the line would play another act."""
    own = world.copy(ALICE, fmt="mp3", through_recording=master_on_recording)
    world.perform(world.alice, files=[own])
    other = world.copy(CAROL, fmt="flac", through_recording=True)
    world.perform(world.carol, files=[other])
    world.set_master(own)
    song = world.song(world.linked_name(world.alice))

    run_task()

    assert world.outcome(song) == AUTO
    assert world.stored(song) == {None}
    assert world.master() == (own, "auto")
    assert world.plays(song) == {(own, "master")}


def test_an_already_matched_line_of_the_work_plays_as_before(
    world: MasterWorld, run_task: Callable[[], None]
) -> None:
    """D2: a new match on the work changes nothing a line matched before the run plays. Dave's
    line already plays the work's master (Alice's MP3); a new Alice line matches the work, and
    Dave's line still plays the same file afterwards."""
    own = world.copy(ALICE, fmt="mp3")
    world.perform(world.alice, files=[own])
    other = world.copy(CAROL, fmt="flac", through_recording=True)
    world.perform(world.carol, files=[other])
    world.set_master(own)
    before = world.matched_line(DAVE, own)
    assert world.plays(before) == {(own, "master")}
    world.song(world.linked_name(world.alice))

    run_task()

    assert world.plays(before) == {(own, "master")}


def test_a_match_by_hand_keeps_a_present_master(world: MasterWorld, app_client: TestClient) -> None:
    """The same rule for a match by hand: the route's post-commit recalculation never moves a
    present master of the work to another act's better file."""
    own = world.copy(ALICE, fmt="mp3")
    world.perform(world.alice, files=[own])
    other = world.copy(CAROL, fmt="flac", through_recording=True)
    world.perform(world.carol, files=[other])
    world.set_master(own)
    song = world.song(world.name(ALICE, MatchStatus.PENDING))

    _match_by_hand(app_client, song, own)

    assert world.master() == (own, "auto")
    assert world.plays(song) == {(own, "master")}


# --- 2. No master, or a missing one: picked from the work's own files, before S3 asks -------------


def test_no_master_and_another_acts_best_file_stores_the_acts_own_performance(
    world: MasterWorld, run_task: Callable[[], None]
) -> None:
    """The work has no master. Its best file is Carol's FLAC; Alice's own MP3 is the line's
    match. The pick comes first, so the default S3 answers from is Carol's: a cover, and the line
    stores Alice's own performance and plays it. Today S3 sees no default, stores nothing, and the
    run picks no master (no file is on a recording), so the line plays nothing."""
    own = world.copy(ALICE, fmt="mp3")
    alice = world.perform(world.alice, files=[own])
    other = world.copy(CAROL, fmt="flac")
    world.perform(world.carol, files=[other])
    song = world.song(world.linked_name(world.alice))

    run_task()

    assert world.outcome(song) == AUTO
    assert world.stored(song) == {alice}
    assert world.master() == (other, "auto")
    assert world.plays(song) == {(own, "performance")}


def test_no_master_and_no_own_performance_goes_to_review(
    world: MasterWorld, run_task: Callable[[], None]
) -> None:
    """As above, but the work has no performance by Alice: the picked default is Carol's and
    no performance shares an artist with the line, so the line goes to review with its file
    shown (D18 ask 8), never playing Carol by itself. Today it auto-matches on no default."""
    own = world.copy(ALICE, fmt="mp3")
    other = world.copy(CAROL, fmt="flac")
    world.perform(world.carol, files=[other])
    song = world.song(world.linked_name(world.alice))

    run_task()

    assert world.outcome(song) == REVIEW
    assert world.shown(song) == own
    assert world.stored(song) == {None}


def test_a_missing_master_is_replaced_before_s3_answers(
    world: MasterWorld, run_task: Callable[[], None]
) -> None:
    """The work's automatic master is Alice's FLAC, now missing from disk. A new master is
    picked from the work's present files first (Carol's FLAC, above Alice's present MP3), so S3
    answers from Carol's default: the line stores Alice's own performance and plays its present
    copy. Today S3 answers from the missing master (Alice's own, ``default``), stores nothing,
    and the master stays missing, so the line plays a missing file."""
    gone = world.copy(ALICE, fmt="flac", missing=True)
    own = world.copy(ALICE, fmt="mp3")
    alice = world.perform(world.alice, files=[gone, own])
    other = world.copy(CAROL, fmt="flac")
    world.perform(world.carol, files=[other])
    world.set_master(gone)
    song = world.song(world.linked_name(world.alice))

    run_task()

    assert world.outcome(song) == AUTO
    assert world.master() == (other, "auto")
    assert world.stored(song) == {alice}
    assert world.plays(song) == {(own, "performance")}


def test_an_automatic_master_outside_the_work_is_replaced_from_the_works_own_files(
    world: MasterWorld, run_task: Callable[[], None]
) -> None:
    """The work's automatic master points at a present file of another work. It is not this
    work's main copy, so a new one is picked from the work's own files (Alice's FLAC): the line
    plays its own work. Today the master is left pointing at the other work's file, which the
    line then plays."""
    own = world.copy(ALICE, fmt="flac")
    world.perform(world.alice, files=[own])
    elsewhere = world.elsewhere(CAROL)
    world.set_master(elsewhere)
    song = world.song(world.linked_name(world.alice))

    run_task()

    assert world.outcome(song) == AUTO
    assert world.master() == (own, "auto")
    assert world.plays(song) == {(own, "master")}


@pytest.mark.parametrize("why", ["unlinked", "not-built"])
def test_a_new_match_not_asked_by_s3_still_gets_a_master(
    world: MasterWorld, run_task: Callable[[], None], why: str
) -> None:
    """The pick does not depend on S3 being asked: a line of a name with no active link (E5),
    or any line before ``library.performances_built`` is set, auto-matches a work with no master,
    and the work gets one from its own files (Alice's FLAC above Carol's MP3). Today no master is
    picked (no file is on a recording), so the line plays nothing."""
    own = world.copy(ALICE, fmt="flac")
    world.perform(world.alice, files=[own])
    other = world.copy(CAROL, fmt="mp3")
    world.perform(world.carol, files=[other])
    if why == "unlinked":
        song = world.song(world.name(ALICE, MatchStatus.PENDING))
    else:
        world.conn.execute("DELETE FROM user_settings")
        song = world.song(world.linked_name(world.alice))

    run_task()

    assert world.outcome(song) == AUTO
    assert world.master() == (own, "auto")
    assert world.plays(song) == {(own, "master")}


def test_a_match_by_hand_on_a_work_with_no_master_picks_from_the_works_own_files(
    world: MasterWorld, app_client: TestClient
) -> None:
    """A match by hand on a work with no master: the work's master is picked from its own files
    (Alice's FLAC, above Carol's MP3), so the line plays. Today the route's recalculation reads
    only files on a recording of the work, finds none, and the line plays nothing."""
    own = world.copy(ALICE, fmt="flac")
    other = world.copy(CAROL, fmt="mp3")
    world.perform(world.alice, files=[own])
    world.perform(world.carol, files=[other])
    song = world.song(world.name(ALICE, MatchStatus.PENDING))

    _match_by_hand(app_client, song, own)

    assert world.master() == (own, "auto")
    assert world.plays(song) == {(own, "master")}


def test_matching_keeps_a_manual_master_whose_file_is_missing(
    world: MasterWorld, run_task: Callable[[], None]
) -> None:
    """Characterisation (passes today; the brief keeps today's behaviour): matching never
    touches a manual master, even when its file is missing. The missing-file reconciliation
    (``reselect_master_from_files``), not matching, replaces such a master."""
    gone = world.copy(ALICE, fmt="flac", missing=True)
    own = world.copy(ALICE, fmt="mp3")
    world.perform(world.alice, files=[gone, own])
    world.set_master(gone, manual=True)
    world.song(world.linked_name(world.alice))

    run_task()

    assert world.master() == (gone, "manual")


# --- 3. The dry run gives the task's answer and writes nothing ------------------------------------


@pytest.mark.parametrize("own_performance", [True, False], ids=["stores", "review"])
def test_the_dry_run_gives_the_tasks_answer_for_a_work_with_no_master(
    world: MasterWorld,
    run_task: Callable[[], None],
    migrated_db: str,
    own_performance: bool,
) -> None:
    """The dry run works out the same pick as the task without storing it: with no master and
    Carol's FLAC the best file, it shows Alice's line storing Alice's own performance (or, with
    none, in review), and the work still has no master afterwards. The task then gives the same
    answer. Today the dry run sees no default and shows a plain match with nothing stored."""
    own = world.copy(ALICE, fmt="mp3")
    alice = world.perform(world.alice, files=[own]) if own_performance else None
    other = world.copy(CAROL, fmt="flac")
    world.perform(world.carol, files=[other])
    song = world.song(world.linked_name(world.alice))

    expected = AUTO if own_performance else REVIEW
    entry = dry_run_entry(_dry_run(migrated_db), song)

    assert world.master() is None
    assert (entry["status"], entry["reason"]) == (
        expected[0].value,
        None if expected[1] is None else expected[1].value,
    )
    assert entry.get("performance") == (str(alice) if own_performance else None)

    run_task()

    assert world.outcome(song) == expected
    assert world.stored(song) == ({alice} if own_performance else {None})


# --- 4. The run says once that S3 waits for the performances build --------------------------------


@pytest.mark.parametrize("built", [False, True], ids=["waiting", "built"])
def test_the_run_logs_once_that_performances_are_not_built(
    world: MasterWorld, run_task: Callable[[], None], built: bool
) -> None:
    """D18 ask 9(c): before ``library.performances_built`` is set, S3 is skipped and the run logs
    it once, at INFO, however many lines it skips (as ``credit_picks_waiting``). Once it is set,
    nothing is logged. Today nothing is logged either way."""
    own = world.copy(ALICE, fmt="flac")
    world.perform(world.alice, files=[own])
    world.set_master(own)
    first = world.song(world.linked_name(world.alice))
    second = world.song(world.linked_name(world.alice, spelling="ALICE AGAIN"))
    world.file("ALICE AGAIN", work=world.work)
    if not built:
        world.conn.execute("DELETE FROM user_settings")

    with capture_logs() as logs:
        run_task()

    # Both lines reached S3's gate, and the capture sees the task's own events.
    assert (world.outcome(first), world.outcome(second)) == (AUTO, AUTO)
    assert any(entry.get("event") == "identity_matching_complete" for entry in logs)
    waiting = [entry for entry in logs if entry.get("event") == WAITING]
    if built:
        assert waiting == []
    else:
        assert len(waiting) == 1
        assert waiting[0]["log_level"] == "info"
        assert waiting[0]["waiting_for"] == PERFORMANCES_BUILT_SETTING
