"""EXPERIMENTAL (branch experiment/dj): the switch that stops a station's DJ.

Switched off, a station's DJ prepares no new breaks (so nothing is spent) and plays none; liners
and songs go on as they would without a DJ. The choice is one small file, so it survives a
restart and is read on each use: a click on the DJ tab takes effect at the next song.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

import structlog

from backend.domain.dj import DjStorageError
from backend.domain.streaming import ScheduleItem
from backend.services.streaming.dj_prep import ShowPrep
from backend.services.streaming.voice_tracks import VoiceTrack, VoiceTracks

logger = structlog.get_logger(__name__)


class DjSwitch:
    """Which stations have their DJ switched off; every other one is on."""

    def __init__(self, state_file: Path) -> None:
        self._file = state_file

    def is_on(self, station_id: UUID) -> bool:
        return str(station_id) not in self._off()

    def set_on(self, station_id: UUID, on: bool) -> None:
        off = self._off() - {str(station_id)}
        if not on:
            off.add(str(station_id))
        scratch = self._file.with_name(self._file.name + ".partial")
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            scratch.write_text(json.dumps({"off": sorted(off)}), "utf-8")
            os.replace(scratch, self._file)
        except OSError as failed:
            raise DjStorageError(f"could not save the DJ switch: {failed}") from failed

    def _off(self) -> set[str]:
        """The stations switched off; a file that is missing or unreadable switches none."""
        try:
            stored = json.loads(self._file.read_text("utf-8"))
            return {str(item) for item in stored["off"]}
        except FileNotFoundError:
            return set()
        except (OSError, ValueError, KeyError, TypeError) as unreadable:
            logger.warning("dj_switch_unreadable", file=str(self._file), error=str(unreadable))
            return set()


class SwitchedShowPrep:
    """Asks the prep for a station only while its DJ is on."""

    def __init__(self, inner: ShowPrep, switch: DjSwitch) -> None:
        self._inner = inner
        self._switch = switch

    def coming(self, station_id: UUID, songs: Sequence[ScheduleItem]) -> None:
        if self._switch.is_on(station_id):
            self._inner.coming(station_id, songs)


class SwitchedVoiceTracks:
    """Hands out a station's voice tracks only while its DJ is on."""

    def __init__(self, inner: VoiceTracks, switch: DjSwitch) -> None:
        self._inner = inner
        self._switch = switch

    def for_song(self, station_id: UUID, item: ScheduleItem) -> VoiceTrack | None:
        return self._inner.for_song(station_id, item) if self._switch.is_on(station_id) else None
