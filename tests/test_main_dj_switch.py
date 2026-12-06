"""EXPERIMENTAL DJ: the composition root puts the DJ switch in front of prep and voice tracks."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

import pytest

from backend.config import Settings
from backend.domain.streaming import ScheduleItem
from backend.main import build_stream_ports
from backend.playout.liquidsoap_process import RunningEngine, SessionEndpoint
from backend.services.streaming.dj_prep import SubprocessShowPrep
from backend.services.streaming.dj_switch import DjSwitch
from tests.services.streaming.liner_rig import songs
from tests.services.streaming.schedule import STATION
from tests.services.streaming.test_voice_tracks import _write_voice


async def no_engine(endpoint: SessionEndpoint) -> RunningEngine:
    raise AssertionError("no engine is started here")


def test_a_station_switched_off_plays_no_voice_track_until_it_is_switched_on(
    tmp_path: Path,
) -> None:
    item = songs(1)[0]
    _write_voice(tmp_path / "dj", item, 3.0, vocals_at_s=10.0)
    settings = Settings(stream_work_dir=tmp_path, dj_voice_tracks=True)
    tracks = build_stream_ports(settings, no_engine).voice_tracks
    switch = DjSwitch(tmp_path / "dj" / "dj_state.json")
    assert tracks is not None

    assert tracks.for_song(STATION, item) is not None
    switch.set_on(STATION, False)
    assert tracks.for_song(STATION, item) is None
    switch.set_on(STATION, True)
    assert tracks.for_song(STATION, item) is not None


def test_prep_is_asked_for_only_while_the_station_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[UUID] = []

    def record(self: SubprocessShowPrep, station_id: UUID, coming: Sequence[ScheduleItem]) -> None:
        asked.append(station_id)

    monkeypatch.setattr(SubprocessShowPrep, "coming", record)
    settings = Settings(stream_work_dir=tmp_path, dj_voice_tracks=True, dj_prep=True)
    prep = build_stream_ports(settings, no_engine).show_prep
    assert prep is not None

    prep.coming(STATION, songs(2))
    DjSwitch(tmp_path / "dj" / "dj_state.json").set_on(STATION, False)
    prep.coming(STATION, songs(2))

    assert asked == [STATION]
