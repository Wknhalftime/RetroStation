"""EXPERIMENTAL DJ desk: the switch that stops a station's DJ preparing and playing breaks."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

from backend.domain.streaming import ScheduleItem
from backend.services.streaming.dj_switch import DjSwitch, SwitchedShowPrep, SwitchedVoiceTracks
from backend.services.streaming.voice_tracks import VoiceTrack

WZOR = UUID("f9b9082a-7d76-4589-a396-3cdebfc99a63")
OTHER = UUID(int=7)
SONG = object()  # the gates never look inside a play


class Prepped:
    def __init__(self) -> None:
        self.asked: list[UUID] = []

    def coming(self, station_id: UUID, songs: Sequence[ScheduleItem]) -> None:
        self.asked.append(station_id)


class Tracks:
    def for_song(self, station_id: UUID, item: ScheduleItem) -> VoiceTrack | None:
        return VoiceTrack("one.wav")


def test_a_station_is_on_until_it_is_switched_off(tmp_path: Path) -> None:
    switch = DjSwitch(tmp_path / "dj" / "dj_state.json")
    assert switch.is_on(WZOR)
    switch.set_on(WZOR, False)
    assert (switch.is_on(WZOR), switch.is_on(OTHER)) == (False, True)
    switch.set_on(WZOR, True)
    assert switch.is_on(WZOR)


def test_the_switch_is_kept_in_the_file_so_a_new_one_reads_it(tmp_path: Path) -> None:
    DjSwitch(tmp_path / "state.json").set_on(WZOR, False)
    assert DjSwitch(tmp_path / "state.json").is_on(WZOR) is False


def test_a_state_file_that_cannot_be_read_leaves_the_station_on(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    state.write_text("{not json", "utf-8")
    switch = DjSwitch(state)
    assert switch.is_on(WZOR)
    switch.set_on(WZOR, False)  # and a new choice replaces it
    assert DjSwitch(state).is_on(WZOR) is False


def test_prep_is_asked_for_only_while_the_station_is_on(tmp_path: Path) -> None:
    inner, switch = Prepped(), DjSwitch(tmp_path / "state.json")
    prep = SwitchedShowPrep(inner, switch)
    prep.coming(WZOR, [])
    switch.set_on(WZOR, False)
    prep.coming(WZOR, [])
    prep.coming(OTHER, [])
    assert inner.asked == [WZOR, OTHER]


def test_a_voice_track_is_played_only_while_the_station_is_on(tmp_path: Path) -> None:
    switch = DjSwitch(tmp_path / "state.json")
    tracks = SwitchedVoiceTracks(Tracks(), switch)
    play: ScheduleItem = SONG  # type: ignore[assignment]
    assert tracks.for_song(WZOR, play) == VoiceTrack("one.wav")
    switch.set_on(WZOR, False)
    assert tracks.for_song(WZOR, play) is None
    assert tracks.for_song(OTHER, play) == VoiceTrack("one.wav")
