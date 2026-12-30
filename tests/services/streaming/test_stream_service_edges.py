"""The stream service's rarely taken paths (issue #316): requests that overlap, an open that is
closed or refused half way, and what a missing port or a failed read does to a song.

Overlaps are made with held engine starts, held day reads and ``asyncio.gather``, never with
time.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace
from datetime import date
from pathlib import Path
from uuid import UUID

import pytest

from backend.domain.endings import EndingType, Follows, SongEnding, ruled_cues
from backend.domain.streaming import (
    CuePoints,
    EndOfScheduleError,
    InvalidStreamValueError,
    ItemRef,
    Landing,
    NoBroadcastError,
    ScheduleItem,
)
from backend.services.streaming.bookmarks import BookmarkKey, BookmarkStore
from backend.services.streaming.payload import FinalClip
from backend.services.streaming.service import (
    ItemCall,
    ListenRequest,
    StreamService,
    StreamUnavailableError,
    UnknownItemError,
)
from backend.services.streaming.voice_tracks import VoiceTrack
from tests.services.streaming.helpers import Rig, make_rig
from tests.services.streaming.liner_rig import LinerRig, make_liner_rig, songs
from tests.services.streaming.schedule import CALL, DAY, STATION, YEAR, song

KEY = BookmarkKey("car", STATION, YEAR)
HANG_GUARD_S = 2.0
"""Fails a test that would otherwise hang; never used to order anything."""


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    rig = make_rig(tmp_path)
    rig.schedule.set_day(STATION, DAY, songs(3))
    return rig


def hold_engine(rig: Rig) -> asyncio.Event:
    """Every engine start waits for the returned event."""
    ready = asyncio.Event()
    rig.engines.hold = ready.wait
    return ready


# ---- the request --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("year", "key", "field"),
    [(0, "car", "year"), (10_000, "car", "year"), (YEAR, "", "listener_key")],
)
def test_a_listen_request_needs_a_calendar_year_and_no_empty_key(
    year: int, key: str, field: str
) -> None:
    with pytest.raises(InvalidStreamValueError, match=field):
        ListenRequest(call_letters=CALL, year=year, listener_key=key)


# ---- an open that does not finish ---------------------------------------------------------------


async def test_a_stream_closed_while_its_engine_starts_is_refused_and_leaves_nothing(
    rig: Rig,
) -> None:
    ready = hold_engine(rig)
    opening = asyncio.create_task(rig.open("car"))
    await asyncio.wait_for(rig.engines.start_seen.wait(), HANG_GUARD_S)

    rig.service.close_all()  # the app shuts down
    ready.set()

    with pytest.raises(StreamUnavailableError, match="closed while opening"):
        await asyncio.wait_for(opening, HANG_GUARD_S)
    [endpoint] = rig.engines.endpoints
    assert rig.engines.stopped == [endpoint.session_id]
    assert rig.engines.upstreams_closed == [endpoint.session_id]
    assert rig.service.open_sessions == 0
    assert rig.bookmarks.get(KEY) is None, "nothing was heard, so there is no place to keep"


async def test_an_engine_asking_for_an_item_after_placement_failed_gets_none(
    tmp_path: Path,
) -> None:
    rig = make_rig(tmp_path)  # no plays are logged, so placement fails
    ready = hold_engine(rig)
    opening = asyncio.create_task(rig.open())
    await asyncio.wait_for(rig.engines.start_seen.wait(), HANG_GUARD_S)
    [endpoint] = rig.engines.endpoints

    with pytest.raises(UnknownItemError, match="not placed$"):
        await asyncio.wait_for(rig.item(endpoint.session_id, 0), HANG_GUARD_S)

    ready.set()
    with pytest.raises(NoBroadcastError):
        await asyncio.wait_for(opening, HANG_GUARD_S)


async def test_a_bookmark_saved_while_a_finished_one_is_dropped_is_kept(rig: Rig) -> None:
    # Tuning in during a logged gap plays the 06:30 song early, so a place in it stays
    # ahead of the clock, and worth resuming, until 06:30.
    items = [song("06:00:00"), song("06:30:00"), song("06:33:20")]
    rig.schedule.set_day(STATION, DAY, items)
    rig.clock.advance(minutes=4)  # 06:05
    sid = await rig.open("car")
    await rig.item(sid, 0)
    rig.started(sid, 0)
    rig.service.close(sid)
    finished = rig.bookmarks.get(KEY)
    assert finished is not None
    newer = replace(
        finished, bookmark=replace(finished.bookmark, landing=Landing(ItemRef(DAY, 2), 0))
    )

    # Both songs would have ended by now, so resuming finds the station signed off. While
    # the listener's return is still reading the day, a newer place is saved.
    rig.clock.advance(seconds=400)
    loop, reading, release = asyncio.get_running_loop(), asyncio.Event(), threading.Event()
    read_day = rig.schedule.get_day

    def held(station_id: UUID, on: date) -> list[ScheduleItem]:
        loop.call_soon_threadsafe(reading.set)
        assert release.wait(HANG_GUARD_S)
        return read_day(station_id, on)

    rig.schedule.get_day = held  # type: ignore[method-assign]
    returning = asyncio.create_task(rig.open("car"))
    try:
        await asyncio.wait_for(reading.wait(), HANG_GUARD_S)
        rig.bookmarks.put(KEY, newer, rig.clock.now)
    finally:
        release.set()
    with pytest.raises(EndOfScheduleError):
        await asyncio.wait_for(returning, HANG_GUARD_S)

    assert rig.bookmarks.get(KEY) is newer


# ---- leaving and reporting ----------------------------------------------------------------------


async def test_leaving_after_the_first_item_is_sent_but_not_started_keeps_the_landing(
    rig: Rig,
) -> None:
    sid = await rig.open("car")
    await rig.item(sid, 0)

    rig.service.close(sid)

    kept = rig.bookmarks.get(KEY)
    assert kept is not None
    assert kept.bookmark.landing == Landing(ItemRef(DAY, 0), 60_000)
    assert kept.event_id == rig.schedule.get_day(STATION, DAY)[0].event_id


@pytest.mark.parametrize("report", [StreamService.started, StreamService.failed])
async def test_a_report_for_an_item_that_was_never_sent_changes_nothing(
    rig: Rig, report: Callable[[StreamService, ItemCall], None]
) -> None:
    sid = await rig.open("car")
    await rig.item(sid, 0)
    rig.started(sid, 0)

    with pytest.raises(UnknownItemError, match="item 1 was not sent"):
        report(rig.service, rig.call(sid, 1))

    rig.service.close(sid)
    kept = rig.bookmarks.get(KEY)
    assert kept is not None and kept.bookmark.landing.ref == ItemRef(DAY, 0)


# ---- two requests for one item ------------------------------------------------------------------


async def test_two_requests_for_the_end_of_the_schedule_get_the_same_clip(tmp_path: Path) -> None:
    rig = make_rig(tmp_path, final_clip=FinalClip(path=tmp_path / "bye.wav", span_ms=5_000))
    rig.schedule.set_day(STATION, DAY, songs(1))
    sid = await rig.open()
    await rig.item(sid, 0)

    first, second = await asyncio.gather(rig.item(sid, 1), rig.item(sid, 1))

    assert first == second
    assert first.annotations["final"] == "true"
    with pytest.raises(EndOfScheduleError):
        await rig.item(sid, 2)


async def test_two_requests_for_a_liners_turn_get_the_same_liner(tmp_path: Path) -> None:
    rig = make_liner_rig(tmp_path)  # a liner after every 2 songs
    sid = await rig.open()
    await rig.hand_out(sid, 2)

    first, second = await asyncio.gather(rig.item(sid, 2), rig.item(sid, 2))

    assert first == second
    assert rig.label(first) == "b"
    # The rotation moved once: the next liner is the other one.
    assert await rig.hand_out(sid, 3, first=3) == ["s2", "s3", "a"]


# ---- liners that cannot be read -----------------------------------------------------------------


def restart_without(rig: LinerRig, *, reader: bool = True, folder: bool = True) -> None:
    """Rebuild ``rig``'s service without a liner ``reader`` or a liners ``folder``: whichever
    is passed as false."""
    ports, config = rig.service._ports, rig.service._config
    with ports.repos() as repos:
        kept = repos if reader else replace(repos, liners=None)
    rig.service = StreamService(
        replace(ports, repos=lambda: nullcontext(kept)),
        BookmarkStore(),
        config if folder else replace(config, liners_dir=None),
    )


async def test_without_a_liner_reader_the_songs_play_on(tmp_path: Path) -> None:
    rig = make_liner_rig(tmp_path)
    restart_without(rig, reader=False)
    sid = await rig.open()

    assert await rig.hand_out(sid, 5) == ["s0", "s1", "s2", "s3", "s4"]


async def test_an_unexpected_liner_read_failure_fails_the_item_and_a_retry_gets_it(
    tmp_path: Path,
) -> None:
    rig = make_liner_rig(tmp_path)
    sid = await rig.open()
    await rig.hand_out(sid, 2)
    rig.liners.fail_next_read(RuntimeError("a bug in the reader"))

    with pytest.raises(RuntimeError, match="a bug in the reader"):
        await rig.item(sid, 2)

    assert rig.label(await rig.item(sid, 2)) == "b"


# ---- how a long tail ends when a liner is due after it ------------------------------------------

STORED = CuePoints(
    cue_in_ms=0,
    cue_out_ms=200_000,
    fade_in_ms=0,
    fade_out_ms=4_000,
    start_next_ms=5_000,
    gain_db=-6.0,
)
LONG_TAIL = SongEnding(EndingType.LONG_TAIL, 190_500, 200_000)
QUICK, NORMAL = "1.000", "2.000"
"""A long tail's fade before a liner, and before a song (Lance, 2026-11-07)."""


class VoiceOver:
    """A DJ voice track over one play, or over none."""

    def __init__(self, event_id: UUID | None) -> None:
        self._event_id = event_id

    def for_song(self, station_id: UUID, item: ScheduleItem) -> VoiceTrack | None:
        return VoiceTrack("voice.wav") if item.event_id == self._event_id else None


def long_tail_rig(tmp_path: Path, count: int = 10) -> LinerRig:
    """A day where a liner is due after s1, which has a long tail."""
    rig = make_liner_rig(tmp_path)
    day = songs(count)
    file = day[1].file
    assert file is not None
    cues = ruled_cues(STORED, LONG_TAIL, Follows.SONG)
    day[1] = replace(day[1], file=replace(file, cues=cues, ending=LONG_TAIL))
    rig.set_day(day)
    return rig


async def fade_of_s1(rig: LinerRig) -> str:
    sid = await rig.open()
    assert await rig.hand_out(sid, 2) == ["s0", "s1"]
    return (await rig.item(sid, 1)).annotations["liq_fade_out"]


@pytest.mark.parametrize(
    ("voiced", "fade"), [(2, NORMAL), (None, QUICK)], ids=["voice-next", "no-voice-next"]
)
async def test_a_voice_track_that_takes_the_liners_turn_keeps_the_songs_normal_fade(
    tmp_path: Path, voiced: int | None, fade: str
) -> None:
    rig = long_tail_rig(tmp_path)
    voice = VoiceOver(None if voiced is None else rig.day[voiced].event_id)
    rig.service._ports = replace(rig.service._ports, voice_tracks=voice)

    assert await fade_of_s1(rig) == fade


async def test_looking_for_a_voice_track_past_the_last_song_is_not_an_error(
    tmp_path: Path,
) -> None:
    rig = long_tail_rig(tmp_path, count=2)
    rig.service._ports = replace(rig.service._ports, voice_tracks=VoiceOver(None))

    assert await fade_of_s1(rig) == QUICK


async def test_with_no_liners_folder_no_liner_plays_and_a_long_tail_keeps_its_fade(
    tmp_path: Path,
) -> None:
    rig = long_tail_rig(tmp_path)
    restart_without(rig, folder=False)

    assert await fade_of_s1(rig) == NORMAL
    sid = await rig.open()
    assert await rig.hand_out(sid, 4) == ["s0", "s1", "s2", "s3"]
