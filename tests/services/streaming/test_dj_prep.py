"""EXPERIMENTAL DJ prep: what the stream hands over at tune-in, and the process it starts."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from uuid import UUID

from backend.domain.streaming import ScheduleItem
from backend.services.streaming.dj_prep import SubprocessShowPrep
from tests.services.streaming.liner_rig import make_liner_rig, songs
from tests.services.streaming.schedule import STATION


class _Heard:
    def __init__(self) -> None:
        self.calls: list[tuple[UUID, list[UUID]]] = []

    def coming(self, station_id: UUID, songs: Sequence[ScheduleItem]) -> None:
        self.calls.append((station_id, [item.event_id for item in songs]))


async def test_tuning_in_hands_over_the_songs_from_the_second_one_ahead(tmp_path: Path) -> None:
    rig = make_liner_rig(tmp_path, cadence=None)
    prep = _Heard()
    rig.service._ports = replace(rig.service._ports, show_prep=prep)
    sid = await rig.open()

    await rig.item(sid, 0)
    await rig.item(sid, 0)  # asked again: nothing new to prepare
    await asyncio.gather(*rig.service._look_aheads)

    assert prep.calls == [(STATION, [item.event_id for item in rig.day[2:10]])]


def test_the_prep_program_gets_the_request_and_only_one_runs_at_a_time(tmp_path: Path) -> None:
    program = tmp_path / "program.py"
    program.write_text(
        "import sys, time\nprint(open(sys.argv[1]).read(), flush=True)\ntime.sleep(60)\n"
    )
    prep = SubprocessShowPrep([sys.executable, str(program)], tmp_path / "dj", tmp_path)
    item = songs(1)[0]

    prep.coming(STATION, [item])
    started = prep._running
    prep.coming(STATION, [item])
    try:
        assert started is not None and prep._running is started
        asked = json.loads((tmp_path / "dj" / "prep_request.json").read_text("utf-8"))
        assert asked["station_id"] == str(STATION)
        assert asked["songs"][0]["event_id"] == str(item.event_id)
        assert item.file is not None and item.file.duration_ms
        assert asked["songs"][0]["duration_ms"] == item.file.duration_ms
        assert Path(asked["voice_root"]).is_absolute()
    finally:
        assert started is not None
        started.kill()
        started.wait()


def test_a_program_that_cannot_start_is_only_a_warning(tmp_path: Path) -> None:
    prep = SubprocessShowPrep([str(tmp_path / "missing.exe")], tmp_path / "dj", tmp_path)

    prep.coming(STATION, songs(1))

    assert prep._running is None
