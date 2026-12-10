"""What each caller does when MusicBrainz's hold stops a call (AUD-R105; AUD-R028, AUD-R042,
AUD-R090).

The client raises ``MusicBrainzHoldError`` (``backend.domain.system``) when a hold longer than
``mb_clock.HOLD_LIMIT_S`` stops a call, naming the time MusicBrainz asked us to wait until.
It is not httpx's error, so no caller's net for an outage catches it by accident; each caller
says what a hold means to it:

- **Song matching** (``RecordingSearch``): the song is deferred as in an outage
  (``MusicBrainzUnavailableError``, the time in its message), and the run is cut off at once:
  no later search in the run calls MusicBrainz.
- **The artist stage** (``DeferOnMusicBrainzOutage``): the name is deferred (``needs_review`` /
  DEFERRED_RETRY) and the run is cut off at once. Its pre-pass (``coalesce_artist_searches``)
  stops asking at the hold, keeping what it had.
- **The panel's search** (``search_artists_by_name``): the hold goes up as it is, for the route
  to answer 503 with the time (``tests/routers/test_mb_route_hold.py``).
- **Enrichment**: the task fails, its FAILED row naming the time; no recording is looked up
  after the hold. Its per-item nets catch httpx's errors only, so this needs no change there.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from backend.domain.broadcast import BroadcastArtist
from backend.domain.enums import MatchStatus, ReasonCode, TaskStatus
from backend.domain.matching import MusicBrainzUnavailableError
from backend.domain.system import MusicBrainzHoldError
from backend.services.artist_matching_service import (
    DeferOnMusicBrainzOutage,
    coalesce_artist_searches,
)
from backend.services.musicbrainz_search_service import search_artists_by_name
from backend.services.normalization import normalize_artist
from backend.services.recording_search import RecordingSearch
from tests.tasks.test_mb_enrichment_progress import _fake_connect, _make_entity

UNTIL = datetime(2026, 12, 9, 14, 5, tzinfo=UTC)
TIME = "MusicBrainz asked us to wait until 2026-12-09 14:05:00 UTC"
MBID = "5b11f4ce-a62d-471e-81fc-a69a8278c7da"


class HeldClient:
    """A MusicBrainz client every call of which the hold stops; it counts what it was asked."""

    live_fetches = 0
    cache_hits = 0

    def __init__(self) -> None:
        self.asked: list[str] = []

    def search_recording(self, artist_mbid: str, title: str) -> list[Any]:
        self.asked.append(title)
        raise MusicBrainzHoldError(UNTIL)

    def search_artist(self, name: str) -> list[Any]:
        self.asked.append(name)
        raise MusicBrainzHoldError(UNTIL)


class HeldStrategy:
    """The artist stage's MusicBrainz strategy, stopped by the hold."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def apply(self, broadcast_artist: BroadcastArtist) -> Any:
        self.asked.append(broadcast_artist.original_name)
        raise MusicBrainzHoldError(UNTIL)


def name(original: str) -> BroadcastArtist:
    return BroadcastArtist(
        id=uuid4(), original_name=original, normalized_name=normalize_artist(original)
    )


# --- song matching ------------------------------------------------------------------------------


def test_song_matching_defers_the_song_naming_the_time() -> None:
    client = HeldClient()
    search = RecordingSearch(cast(Any, client))

    with pytest.raises(MusicBrainzUnavailableError, match=TIME) as deferred:
        search.search(MBID, "Song 1")

    assert isinstance(deferred.value.__cause__, MusicBrainzHoldError)


def test_song_matching_is_cut_off_at_once() -> None:
    client = HeldClient()
    search = RecordingSearch(cast(Any, client))
    with pytest.raises(MusicBrainzUnavailableError):
        search.search(MBID, "Song 1")

    assert search.cut_off
    with pytest.raises(MusicBrainzUnavailableError):
        search.search(MBID, "Song 2")
    assert client.asked == ["Song 1"]


# --- the artist stage ---------------------------------------------------------------------------


def test_the_artist_stage_defers_the_name_and_is_cut_off_at_once() -> None:
    inner = HeldStrategy()
    gate = DeferOnMusicBrainzOutage(cast(Any, inner))

    first = gate.apply(name("QUIXOTIC VELVET HARMONY ORCH01"))
    second = gate.apply(name("QUIXOTIC VELVET HARMONY ORCH02"))

    for result in (first, second):
        assert result is not None
        assert (result.status, result.reason_code) == (
            MatchStatus.NEEDS_REVIEW,
            ReasonCode.DEFERRED_RETRY,
        )
    assert inner.asked == ["QUIXOTIC VELVET HARMONY ORCH01"]


def test_the_artist_stages_pre_pass_stops_asking_at_the_hold() -> None:
    client = HeldClient()
    pending = [name("ALPHA"), name("BRAVO"), name("CHARLIE")]

    found, keys = coalesce_artist_searches(pending, cast(Any, client))

    assert (found, keys) == ({}, 3)
    assert client.asked == ["ALPHA"]


# --- the panel's search -------------------------------------------------------------------------


def test_the_panels_search_lets_the_hold_up_as_it_is() -> None:
    with pytest.raises(MusicBrainzHoldError) as held:
        search_artists_by_name(cast(Any, HeldClient()), "Blondie")

    assert held.value.until == UNTIL


# --- enrichment ---------------------------------------------------------------------------------


def _repo_factory(recordings: list[Any]) -> Any:
    def factory(_conn: Any) -> MagicMock:
        repos = MagicMock()
        repos.artists.list_unenhanced.return_value = []
        repos.works.list_needing_enhancement.return_value = []
        repos.works.list_musicbrainz_ids.return_value = set()
        repos.recordings.list_needing_enhancement.return_value = recordings
        return repos

    return factory


@patch("backend.tasks.mb_enrichment_tasks.apply_recording_lookup")
@patch("backend.tasks.mb_enrichment_tasks.MusicBrainzApiClient")
@patch("backend.tasks.mb_enrichment_tasks.PgMusicBrainzCacheRepository")
@patch("backend.tasks.mb_enrichment_tasks.RepositoryFactory")
@patch("backend.tasks._task_run.PgSystemLogRepository")
@patch("backend.tasks._task_run.PgTaskProgressRepository")
@patch("backend.tasks.mb_enrichment_tasks.connect_sync")
@patch("backend.tasks._task_run.connect_sync", return_value=MagicMock())
def test_enrichment_fails_naming_the_time_and_looks_nothing_else_up(
    _task_run_connect: MagicMock,
    mock_connect: MagicMock,
    mock_progress_cls: MagicMock,
    _sys_log_cls: MagicMock,
    mock_factory_cls: MagicMock,
    _cache_cls: MagicMock,
    mock_mb_cls: MagicMock,
    mock_apply: MagicMock,
) -> None:
    recordings = []
    for mbid in ("r1", "r2"):
        recording = _make_entity(mbid, name_field="title")
        recording.duration_ms = None
        recording.work_id = None
        recordings.append(recording)
    mock_connect.side_effect = _fake_connect
    mock_factory_cls.side_effect = _repo_factory(recordings)
    client = mock_mb_cls.return_value
    client.lookup_recordings.side_effect = MusicBrainzHoldError(UNTIL)
    client.live_fetches = 0
    client.cache_hits = 0
    client.__enter__ = lambda self: self
    client.__exit__ = lambda self, *exc: False

    from backend.tasks.mb_enrichment_tasks import mb_enrichment_task

    with pytest.raises(MusicBrainzHoldError):
        mb_enrichment_task.call_local()

    client.lookup_recording.assert_not_called()
    mock_apply.assert_not_called()
    failed = [
        c.args[0]
        for c in mock_progress_cls.return_value.upsert.call_args_list
        if c.args[0].status is TaskStatus.FAILED
    ]
    assert [row.progress_data["error"] for row in failed] == [TIME]
