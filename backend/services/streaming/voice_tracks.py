"""EXPERIMENTAL (branch experiment/dj): DJ voice tracks talked over a song's intro.

A station's voice track for one logged play is two files made ahead of time,
``<root>/<station_id>/<event_id>.wav`` and ``<event_id>.json`` (``{"vocals_at_s": 11.7}``,
when the singing starts, measured from the start of the file). The voice leads its song in
unless the ``.json`` also has ``"after_s"``, that many seconds into the song. The track is used
only when it is over before the vocals; otherwise, or when anything cannot be read, there is
none and the stream behaves as it does without a DJ.
"""

from __future__ import annotations

import json
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import UUID

import structlog

from backend.domain.streaming import ScheduleItem
from backend.playout.liquidsoap_process import long_path

logger = structlog.get_logger(__name__)

LEAD_S = 1.5
"""A leading voice starts this long before its song; ``session.liq`` uses the same figure."""
CLEAR_S = 0.3
"""The voice must end at least this long before the vocals."""


@dataclass(frozen=True)
class VoiceTrack:
    """One voice file and when the engine says it."""

    path: str
    """As the engine opens it."""
    after_s: float = 0.0
    """How far into its song it starts; 0 is the usual lead-in, ``LEAD_S`` before the song."""

    def annotations(self) -> dict[str, str]:
        """What the engine is told, alongside the song's own annotations."""
        told = {"dj_voice": self.path}
        if self.after_s > 0:
            told["dj_voice_after"] = f"{self.after_s:.2f}"
        return told


class VoiceTracks(Protocol):
    """The voice tracks the stream may talk over a song."""

    def for_song(self, station_id: UUID, item: ScheduleItem) -> VoiceTrack | None:
        """The voice for this play, or ``None``."""
        ...


class FolderVoiceTracks:
    """Voice tracks read from a folder. Reads files, so call it off the event loop."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def for_song(self, station_id: UUID, item: ScheduleItem) -> VoiceTrack | None:
        folder = self._root / str(station_id)
        voice = folder / f"{item.event_id}.wav"
        if item.file is None or not voice.is_file():
            return None
        cues = item.file.cues
        cue_in_s = 0.0 if cues is None else cues.cue_in_ms / 1000
        try:
            about = json.loads(voice.with_suffix(".json").read_text("utf-8"))
            vocals_at_s = float(about["vocals_at_s"])
            after_s = float(about.get("after_s", 0.0))
            with wave.open(str(voice), "rb") as clip:
                length_s = clip.getnframes() / clip.getframerate()
        except (OSError, EOFError, wave.Error, ValueError, KeyError, TypeError) as failed:
            logger.warning("stream_voice_unreadable", path=str(voice), error=str(failed))
            return None
        ends_s = after_s + length_s if after_s > 0 else length_s - LEAD_S
        spare_s = (vocals_at_s - cue_in_s) - ends_s
        if spare_s < CLEAR_S:
            logger.warning("stream_voice_too_long", path=str(voice), spare_s=round(spare_s, 2))
            return None
        return VoiceTrack(long_path(voice), max(after_s, 0.0))
