"""The title-scoring dry run decides the one candidate rule as the task does (artist model phase
4.3 PR 2a, SPEC S1, S2, D5, D15; AUD-R100, AUD-R121).

``scripts/dry_run_title_scoring.py`` reports what trial mode would write. With 2a's rule the tie
rules and D15(b) (a line with a rejected file on record never auto-matches a link-only file)
run inside each chain's strategies, before ``trial_result``, so the dry run's trial result for a
song is the one the identity task writes for it in trial mode. Each case is built twice, once
for the task (``FakeCandidateWorld(trial=True).run()``) and once for ``resolve_all``; titles are
ones both scorers put at 100, so the two chains agree.

``resolve_all`` gets the world's ports with Step B's pre-check replaced by the dry run's own
``SkipStepB`` (over a ``FakeRecordingSearchReach`` of the world's files), as ``main()`` wires
it, so no case reaches the dry run's ``NoMusicBrainz`` (which raises if called): a_tie and
a_rejected_file_on_record fail before 2a on their decision, and copies_of_one_work is a guard.
After 2a every case's link-only Step A best is 100, so it is decided
locally (contract: a link-only Step A best at 80 or more makes no Step B search) on both sides.

The script's own wiring of ``song_candidates`` in ``main()`` is not driven here:
tests/services/test_song_ports_wiring.py's AST check pins that it passes a
``PgSongCandidateRepository``.
"""

from __future__ import annotations

import dataclasses
import importlib
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from uuid import UUID

import pytest

from backend.domain.broadcast import BroadcastArtist, BroadcastTrackIdentity
from backend.services.title_scoring import v11_title_score
from tests.candidate_seed import AUTO, TIE, FakeCandidateWorld, Outcome
from tests.fakes.recording_search_reach import FakeRecordingSearchReach

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
PRINCE_MBID = "0a000000-0000-4000-8000-0000000000b1"


@pytest.fixture(scope="module")
def dry_run() -> ModuleType:
    if str(_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(_SCRIPTS))
    return importlib.import_module("dry_run_title_scoring")


def _tie(world: FakeCandidateWorld) -> UUID:
    name_id = _prince(world)
    world.file("Prince")
    world.file("Prince & The Revolution", mbid=PRINCE_MBID)
    return world.song(name_id)


def _rejected_on_record(world: FakeCandidateWorld) -> UUID:
    name_id = _prince(world)
    rejected = world.file("Prince", "Venom")
    world.file("Prince & The Revolution", mbid=PRINCE_MBID)
    return world.song(name_id, rejected=(rejected,))


def _copies(world: FakeCandidateWorld) -> UUID:
    name_id = _prince(world)
    world.file("Prince", work="work-poison")
    world.file("Prince & The Revolution", mbid=PRINCE_MBID, work="work-poison")
    return world.song(name_id)


def _prince(world: FakeCandidateWorld) -> UUID:
    name_id = world.name("PRINCE")
    world.link(name_id, world.artist("prince", PRINCE_MBID))
    return name_id


# None: rule 5's outcome, needs_review / ReasonCode.REJECTED_FILE_ON_RECORD. That member is new
# in 2a, so the test reads it only once the status has matched (the module still collects).
CASES: dict[str, tuple[Callable[[FakeCandidateWorld], UUID], Outcome | None]] = {
    "a_tie": (_tie, TIE),
    "a_rejected_file_on_record": (_rejected_on_record, None),
    "copies_of_one_work": (_copies, AUTO),
}


def _dry_run_decides(dry_run: ModuleType, build: Callable[[FakeCandidateWorld], UUID]) -> Outcome:
    world = FakeCandidateWorld()
    song_id = build(world)
    song = world.songs.get_by_id(song_id)
    assert isinstance(song, BroadcastTrackIdentity)
    artist = world.names.get_by_id(song.broadcast_artist_id)
    assert isinstance(artist, BroadcastArtist)
    repos = dataclasses.replace(
        world.repos(),
        recording_search_reach=dry_run.SkipStepB(FakeRecordingSearchReach(world.files)),
    )

    results, _ = dry_run.resolve_all([song], {artist.id: artist}, repos, v11_title_score)

    [result] = results
    return result.trial.status, result.trial.reason_code


@pytest.mark.parametrize("case", list(CASES), ids=list(CASES))
def test_the_dry_run_decides_a_song_as_the_task_does(dry_run: ModuleType, case: str) -> None:
    """The dry run's trial outcome is the task's, and the case's.

    Before 2a, a_tie (AUTO on the same-name file) and a_rejected_file_on_record
    (auto_rejected / NO_LOCAL_FILES: the link-only file is dropped by name, the rejected one
    excluded) fail on the expected outcome. copies_of_one_work is a Guard (holds today): the
    same-name copy auto-matches today, and rule 4 keeps it so."""
    from backend.domain.enums import MatchStatus, ReasonCode

    build, expected = CASES[case]
    task = FakeCandidateWorld(trial=True)
    song = build(task)
    task.run()

    decided = _dry_run_decides(dry_run, build)

    assert decided == task.outcome(song)
    if expected is None:
        assert decided[0] == MatchStatus.NEEDS_REVIEW
        assert decided[1] == ReasonCode.REJECTED_FILE_ON_RECORD
    else:
        assert decided == expected
