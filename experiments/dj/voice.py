"""Voice the saved breaks of one day with ElevenLabs, where the player looks for voice tracks.

Usage: uv run python experiments/dj/voice.py DAY_JSON [VOICE_ROOT]
Writes VOICE_ROOT/<station_id>/<event_id>.wav and .json (default out/dj_voice; a running app
looks in <stream_work_dir>/dj). Spends ElevenLabs credits, once per line: the audio received is
kept, so a rerun sends nothing it already has.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date
from pathlib import Path

from prep_store import SavedBreak, day_breaks, save
from render import CLEAR_S, duration, trimmed_voice, voice_ends_s
from say_eleven import setting

OUT = Path(__file__).parent / "out"
STORE = OUT / "prep.db"
TAKES = OUT / "voices" / "prep"
LATE_S = 2.5  # how far into its song a late break begins
LATE_EVERY = 3  # one break in this many waits for its song, the day's second one first


def speak(line: str) -> Path:
    """The audio of ``line``, asked for only if it is not already on disk."""
    voice = setting("ELEVENLABS_VOICE_ID")
    model = os.environ.get("ELEVENLABS_MODEL", "eleven_v4")
    mp3 = TAKES / (hashlib.sha256(f"{voice}|{model}|{line}".encode()).hexdigest()[:16] + ".mp3")
    if mp3.is_file():
        return mp3
    request = urllib.request.Request(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=mp3_44100_128",
        data=json.dumps({"text": line, "model_id": model}).encode(),
        headers={"xi-api-key": setting("ELEVENLABS_API_KEY"), "Content-Type": "application/json"},
    )
    print(f"sending {len(line)} characters to ElevenLabs")
    try:
        with urllib.request.urlopen(request, timeout=120) as reply:
            audio = reply.read()
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")[:400]
        raise SystemExit(f"ElevenLabs said HTTP {error.code}: {detail}") from None
    mp3.parent.mkdir(parents=True, exist_ok=True)
    mp3.write_bytes(audio)
    return mp3


def place(
    item: SavedBreak,
    cue_in_s: float,
    folder: Path,
    say: Callable[[str], Path],
    late_s: float = 0.0,
) -> str | None:
    """Put one break's voice track in ``folder``; ``None`` if it runs into the singing.

    ``late_s`` asks for it that far into the song; without room for that it leads in as usual.
    """
    assert item.line is not None and item.vocals_at_s is not None
    folder.mkdir(parents=True, exist_ok=True)
    wav = folder / f"{item.event_id}.wav"
    # The player takes a track as soon as the .wav is there, so it arrives last and whole.
    draft = folder / f"{item.event_id}.draft.wav"
    trimmed_voice(say(item.line), draft)
    window_s, length_s = item.vocals_at_s - cue_in_s, duration(draft)
    after_s = late_s if window_s - voice_ends_s(length_s, late_s) >= CLEAR_S else 0.0
    spare_s = window_s - voice_ends_s(length_s, after_s)
    starts = f"{after_s:.1f}s into the song" if after_s else "ahead of the song"
    print(f"voice {length_s:.1f}s {starts}, {spare_s:.1f}s to spare before the singing")
    if spare_s < CLEAR_S:
        draft.unlink()
        return None
    about = json.dumps({"vocals_at_s": item.vocals_at_s, "after_s": after_s})
    wav.with_suffix(".json").write_text(about, "utf-8")
    os.replace(draft, wav)
    return str(wav)


def main() -> None:
    day_file = Path(sys.argv[1])
    root = Path(sys.argv[2]) if len(sys.argv) > 2 else OUT / "dj_voice"
    rows = json.loads(day_file.read_text("utf-8"))
    day = date.fromisoformat(re.search(r"\d{4}-\d{2}-\d{2}", day_file.name)[0])  # type: ignore[index]
    station_id = rows[0]["station_id"]
    cue_in = {r["event_id"]: r["cues"][0] / 1000 for r in rows if r["cues"]}
    voice_day(station_id, day.isoformat(), cue_in, root)


def voice_day(station_id: str, day: str, cue_in: Mapping[str, float], root: Path) -> None:
    """Voice what is saved for the plays in ``cue_in`` (event id to seconds)."""
    breaks = [item for item in day_breaks(STORE, station_id, day).values() if item.line]
    for turn, item in enumerate(breaks):
        if item.event_id not in cue_in:
            continue
        if (root / station_id / f"{item.event_id}.wav").is_file():
            print(f"{item.event_id}: already voiced")
            continue
        late_s = LATE_S if turn % LATE_EVERY == 1 else 0.0
        placed = place(item, cue_in[item.event_id], root / station_id, speak, late_s)
        if placed is None:
            print(f"{item.event_id}: TOO LONG as spoken, left out")
            continue
        save(STORE, replace(item, voice_file=placed))
        print(f"{item.event_id}: {placed}")


if __name__ == "__main__":
    main()
