"""EXPERIMENTAL DJ voice tracks: which plays get one, and the liner stepping aside."""

from __future__ import annotations

import json
import wave
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest

from backend.domain.streaming import ScheduleItem
from backend.services.streaming.voice_tracks import FolderVoiceTracks, VoiceTrack
from tests.services.streaming.liner_rig import LinerRig, make_liner_rig, songs
from tests.services.streaming.schedule import STATION


def _write_voice(
    root: Path,
    item: ScheduleItem,
    seconds: float,
    vocals_at_s: float,
    after_s: float | None = None,
) -> None:
    folder = root / str(STATION)
    folder.mkdir(parents=True, exist_ok=True)
    with wave.open(str(folder / f"{item.event_id}.wav"), "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(8000)
        clip.writeframes(bytes(2 * int(8000 * seconds)))
    about = {"vocals_at_s": vocals_at_s}
    if after_s is not None:
        about["after_s"] = after_s
    (folder / f"{item.event_id}.json").write_text(json.dumps(about), "utf-8")


@pytest.mark.parametrize(("after_s", "used"), [(2.0, True), (3.0, False)])
def test_a_voice_that_waits_for_the_song_must_still_end_before_the_vocals(
    tmp_path: Path, after_s: float, used: bool
) -> None:
    item = songs(1)[0]
    _write_voice(tmp_path, item, 7.0, vocals_at_s=10.0, after_s=after_s)

    found = FolderVoiceTracks(tmp_path).for_song(STATION, item)

    assert (found is not None) is used
    assert found is None or found.after_s == after_s


def test_a_voice_with_no_start_given_leads_the_song_in(tmp_path: Path) -> None:
    item = songs(1)[0]
    _write_voice(tmp_path, item, 3.0, vocals_at_s=10.0)

    found = FolderVoiceTracks(tmp_path).for_song(STATION, item)

    assert found is not None
    assert (found.after_s, found.path.endswith(f"{item.event_id}.wav")) == (0.0, True)


@pytest.mark.parametrize(("seconds", "used"), [(11.0, True), (12.0, False)])
def test_a_voice_track_is_used_only_when_it_ends_before_the_vocals(
    tmp_path: Path, seconds: float, used: bool
) -> None:
    item = songs(1)[0]
    _write_voice(tmp_path, item, seconds, vocals_at_s=10.0)

    found = FolderVoiceTracks(tmp_path).for_song(STATION, item)

    assert (found is not None) is used


def test_a_play_with_no_voice_files_has_none(tmp_path: Path) -> None:
    assert FolderVoiceTracks(tmp_path).for_song(STATION, songs(1)[0]) is None


def test_a_voice_file_without_its_vocal_time_is_not_used(tmp_path: Path) -> None:
    item = songs(1)[0]
    _write_voice(tmp_path, item, 3.0, vocals_at_s=10.0)
    (tmp_path / str(STATION) / f"{item.event_id}.json").unlink()

    assert FolderVoiceTracks(tmp_path).for_song(STATION, item) is None


class _VoiceFor:
    def __init__(self, *event_ids: UUID, after_s: float = 0.0) -> None:
        self._event_ids = set(event_ids)
        self._after_s = after_s

    def for_song(self, station_id: UUID, item: ScheduleItem) -> VoiceTrack | None:
        track = VoiceTrack("voice.wav", self._after_s)
        return track if item.event_id in self._event_ids else None


def _with_voice_on(rig: LinerRig, *numbers: int, after_s: float = 0.0) -> None:
    tracks = _VoiceFor(*(rig.day[n].event_id for n in numbers), after_s=after_s)
    rig.service._ports = replace(rig.service._ports, voice_tracks=tracks)


async def test_the_engine_is_told_to_wait_only_for_a_voice_that_starts_late(
    tmp_path: Path,
) -> None:
    rig = make_liner_rig(tmp_path, cadence=None)
    _with_voice_on(rig, 1, after_s=2.5)
    sid = await rig.open()
    await rig.item(sid, 0)

    late = await rig.item(sid, 1)

    assert late.annotations["dj_voice_after"] == "2.50"


async def test_a_voice_track_takes_the_liners_turn_and_the_liner_plays_next_time(
    tmp_path: Path,
) -> None:
    rig = make_liner_rig(tmp_path, cadence=1)
    _with_voice_on(rig, 1)
    sid = await rig.open()

    first = await rig.item(sid, 0)
    voiced = await rig.item(sid, 1)
    after = await rig.item(sid, 2)

    assert [rig.label(first), rig.label(voiced), rig.label(after)] == ["s0", "s1", "b"]
    assert voiced.annotations["dj_voice"] == "voice.wav"
    assert "dj_voice_after" not in voiced.annotations
    assert "dj_voice" not in first.annotations
    assert await rig.item(sid, 1) == voiced


async def test_without_the_port_nothing_changes(tmp_path: Path) -> None:
    rig = make_liner_rig(tmp_path, cadence=1)
    sid = await rig.open()

    assert await rig.hand_out(sid, 3) == ["s0", "b", "s1"]
