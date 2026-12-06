"""Where a voiced break starts: ahead of its song, or a moment after the song hits."""

from __future__ import annotations

import json
import math
import struct
import wave
from pathlib import Path

import pytest
import voice
from prep_store import SavedBreak, day_breaks, save


def spoken(folder: Path, seconds: float) -> Path:
    """A tone ``seconds`` long, standing in for the spoken break."""
    path = folder / f"spoken_{seconds}.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(44100)
        values = (int(8000 * math.sin(n / 20)) for n in range(int(44100 * seconds)))
        out.writeframes(b"".join(struct.pack("<h", v) for v in values))
    return path


def start_of(folder: Path, event_id: str) -> float:
    return float(json.loads((folder / f"{event_id}.json").read_text("utf-8"))["after_s"])


@pytest.mark.parametrize(
    ("vocals_at_s", "late_s", "starts_after_s"),
    [
        (20.0, 2.5, 2.5),  # room: it waits for the song
        (6.0, 2.5, 0.0),  # no room to wait: it leads in as usual
        (20.0, 0.0, 0.0),  # not asked to wait
    ],
)
def test_a_break_waits_for_the_song_only_when_there_is_room(
    tmp_path: Path, vocals_at_s: float, late_s: float, starts_after_s: float
) -> None:
    item = SavedBreak("s", "e", "2004-12-05", line="Razor.", vocals_at_s=vocals_at_s, late_s=late_s)
    folder = tmp_path / "out"

    placed = voice.place(item, 0.0, folder, lambda line: spoken(tmp_path, 4.0))

    assert placed is not None
    assert start_of(folder, "e") == starts_after_s


def test_a_break_that_had_to_lead_in_is_saved_as_leading_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "prep.db"
    monkeypatch.setattr(voice, "STORE", store)
    monkeypatch.setattr(voice, "speak", lambda line: spoken(tmp_path, 4.0))
    day = "2004-12-05"
    save(store, SavedBreak("s", "waits", day, line="Razor.", vocals_at_s=20.0, late_s=2.5))
    save(store, SavedBreak("s", "tight", day, line="Razor.", vocals_at_s=6.0, late_s=2.5))

    voice.voice_day("s", day, {"waits": 0.0, "tight": 0.0}, tmp_path / "dj")

    saved = day_breaks(store, "s", day)
    assert (saved["waits"].late_s, saved["tight"].late_s) == (2.5, 0.0)


def test_each_break_starts_as_it_was_planned_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "prep.db"
    monkeypatch.setattr(voice, "STORE", store)
    monkeypatch.setattr(voice, "speak", lambda line: spoken(tmp_path, 1.0))
    save(store, SavedBreak("s", "quiet", "2004-12-05"))  # left quiet: nothing to voice
    for n, late_s in enumerate([0.0, 2.5, 0.0, 2.5]):
        day = "2004-12-05"
        save(store, SavedBreak("s", f"e{n}", day, line="Razor.", vocals_at_s=30.0, late_s=late_s))
    cue_in = {f"e{n}": 0.0 for n in range(4)}

    voice.voice_day("s", "2004-12-05", cue_in, tmp_path / "dj")

    starts = [start_of(tmp_path / "dj" / "s", f"e{n}") for n in range(4)]
    assert starts == [0.0, 2.5, 0.0, 2.5]
