"""EXPERIMENTAL (branch experiment/dj): prepare the DJ's breaks for the songs coming up.

The stream hands over the songs ahead of the one just assigned; a separate program
(``experiments/dj/prep_now.py``) writes and voices a break for them into the voice-track folder.
It spends money on outside services, so it is wired only when asked for. Nothing here waits for
it or can fail the stream.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol
from uuid import UUID

import structlog

from backend.domain.streaming import ScheduleItem

logger = structlog.get_logger(__name__)


class ShowPrep(Protocol):
    """Told what is coming up, so the DJ can get ready for it."""

    def coming(self, station_id: UUID, songs: Sequence[ScheduleItem]) -> None:
        """Start preparing ``songs`` (in play order) and return without waiting."""
        ...


class SubprocessShowPrep:
    """Runs the prep program, one at a time; a call made while one runs is dropped (the next
    song asks again). Writes files and starts a process, so call it off the event loop."""

    def __init__(self, command: Sequence[str], voice_root: Path, cwd: Path) -> None:
        self._command = list(command)
        self._voice_root = voice_root.resolve()
        self._cwd = cwd
        self._running: subprocess.Popen[bytes] | None = None

    def coming(self, station_id: UUID, songs: Sequence[ScheduleItem]) -> None:
        if not songs or (self._running is not None and self._running.poll() is None):
            return
        request = self._voice_root / "prep_request.json"
        try:
            self._voice_root.mkdir(parents=True, exist_ok=True)
            request.write_text(json.dumps(_request(station_id, self._voice_root, songs)), "utf-8")
            with (self._voice_root / "prep.log").open("ab") as log:
                self._running = subprocess.Popen(
                    [*self._command, str(request)],
                    cwd=self._cwd,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
        except OSError as failed:
            logger.warning("dj_prep_not_started", error=str(failed))


def _request(
    station_id: UUID, voice_root: Path, songs: Sequence[ScheduleItem]
) -> dict[str, object]:
    return {
        "station_id": str(station_id),
        "voice_root": str(voice_root),
        "songs": [_song(item) for item in songs],
    }


def _song(item: ScheduleItem) -> dict[str, object]:
    file = item.file
    cues = None if file is None else file.cues
    return {
        "event_id": str(item.event_id),
        "logged_at": item.logged_at.isoformat(),
        "artist": item.artist,
        "title": item.title,
        "path": None if file is None else file.path,
        "duration_ms": None if file is None else file.duration_ms,
        "cues": None if cues is None else [cues.cue_in_ms, cues.cue_out_ms],
    }
