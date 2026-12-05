"""Prepare the breaks for the songs coming up on a tuned-in station. The app runs this.

Usage: python prep_now.py REQUEST_JSON   (written by backend/services/streaming/dj_prep.py)
Writes and voices at most one break for the next unprepared songs, and only when fewer than a
stretch of prepared songs lie ahead. A station without a station_<CALL>.json naming its
station_id gets none. Spends on the Claude and ElevenLabs keys.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

import voice
import writer
from prep_store import SavedBreak, day_breaks


def profile_for(station_id: str, day: date) -> dict[str, Any] | None:
    for path in sorted(writer.HERE.glob("station_*.json")):
        if json.loads(path.read_text("utf-8")).get("station_id") == station_id:
            return writer.load_profile(path, day)
    return None


def stretch(
    songs: Sequence[Mapping[str, Any]], saved: Mapping[str, SavedBreak]
) -> tuple[list[dict[str, Any]], int]:
    """The rows to prepare next (empty when enough lie ready), and how many of the first must
    stay quiet because a break was just before them."""
    ready = 0
    while ready < len(songs) and songs[ready]["event_id"] in saved:
        ready += 1
    if ready >= writer.LOOK_AHEAD:
        return [], 0
    quiet = 0
    for back in range(1, writer.QUIET_AFTER_A_BREAK + 1):
        if back <= ready and saved[songs[ready - back]["event_id"]].line:
            quiet = writer.QUIET_AFTER_A_BREAK - back + 1
            break
    rows = [
        {**song, "i": n, "at": f"{datetime.fromisoformat(song['logged_at']):%H:%M}"}
        for n, song in enumerate(writer.with_before(songs)[ready:])
        if song["event_id"] not in saved
    ]
    return rows, quiet


def main() -> None:
    request = json.loads(Path(sys.argv[1]).read_text("utf-8"))
    station_id, songs = request["station_id"], request["songs"]
    if not songs:
        return
    day = date.fromisoformat(songs[0]["logged_at"][:10])
    profile = profile_for(station_id, day)
    if profile is None:
        return
    saved = day_breaks(writer.STORE, station_id, day.isoformat())
    rows, quiet = stretch(songs, saved)
    if rows:
        coming = writer.upcoming(rows, 0)
        coming = [replace(s, window_s=None) if n < quiet else s for n, s in enumerate(coming)]
        if coming:
            writer.prepare(profile, station_id, day, coming, saved)
    cue_in = {s["event_id"]: s["cues"][0] / 1000 for s in songs if s["cues"]}
    voice.voice_day(station_id, day.isoformat(), cue_in, Path(request["voice_root"]))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    main()
