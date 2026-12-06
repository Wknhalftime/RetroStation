"""prep_now end to end, with stand-ins for the writer, the lyrics lookup and the voice."""

from __future__ import annotations

import json
import math
import struct
import sys
import uuid
import wave
from datetime import datetime
from pathlib import Path
from typing import Any

import prep_now
import pytest
import voice
import writer
from prep_store import day_breaks

PROFILE = writer.HERE / "station_WZOR.json"
STATION = json.loads(PROFILE.read_text("utf-8"))["station_id"]
DAY = "2023-12-04"


def tone(path: Path) -> Path:
    """One second of a quiet tone, standing in for the spoken break."""
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(44100)
        values = (int(8000 * math.sin(n / 20)) for n in range(44100))
        out.writeframes(b"".join(struct.pack("<h", v) for v in values))
    return path


def log_of(count: int) -> list[dict[str, Any]]:
    return [
        {
            "event_id": str(uuid.uuid4()),
            "logged_at": f"{DAY}T16:{n:02}:00",
            "artist": "Sevendust",
            "title": "Enemy",
            "path": "x",
            "cues": [0, 200000],
        }
        for n in range(count)
    ]


class Station:
    """The prep program with its outside services replaced."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.songs = log_of(12)
        self.asked: list[str] = []
        self.looked_up: list[dict[str, datetime]] = []
        self.root = tmp / "dj"
        self._request = tmp / "request.json"
        self._monkeypatch = monkeypatch
        sample = tone(tmp / "sample.wav")
        monkeypatch.setattr(writer, "STORE", tmp / "prep.db")
        monkeypatch.setattr(voice, "STORE", tmp / "prep.db")
        monkeypatch.setattr(writer, "ask", self._ask)
        monkeypatch.setattr(writer, "log_notes", self._log_notes)
        self.shows_looked_up: list[dict[str, datetime]] = []
        monkeypatch.setattr(writer, "log_shows", self._log_shows)
        monkeypatch.setattr(writer, "vocal_start_s", lambda artist, title, length: 40.0)
        monkeypatch.setattr(voice, "speak", lambda line: sample)

    def _log_notes(self, station_id: str, songs: dict[str, datetime]) -> dict[str, tuple[str, ...]]:
        self.looked_up.append(dict(songs))
        return {event_id: ("in heavy rotation here this week",) for event_id in songs}

    def _log_shows(self, station_id: str, songs: dict[str, datetime]) -> dict[str, tuple[str, ...]]:
        self.shows_looked_up.append(dict(songs))
        return {event_id: ("Local Edge, tonight at seven",) for event_id in songs}

    def coming_up(self, request: int) -> list[dict[str, Any]]:
        coming = self.asked[request].split("Coming up: ")[1].splitlines()[0]
        return json.loads(coming)  # type: ignore[no-any-return]

    def _ask(self, system: str, text: str, search: bool) -> writer.Breaks:
        self.asked.append(text)
        song = next(s for s in self.coming_up(-1) if s["brief"])
        line = f"Razor. Sevendust, Enemy, on {song['brief']['end_with']}."
        item = writer.Break(
            song_index=song["song_index"], line=line, sources=[], invented=[], memory=[]
        )
        return writer.Breaks(breaks=[item])

    def tune_in(self, first: int, station: str = STATION) -> None:
        body = {
            "station_id": station,
            "voice_root": str(self.root),
            "songs": self.songs[first : first + 8],
        }
        self._request.write_text(json.dumps(body), "utf-8")
        self._monkeypatch.setattr(sys, "argv", ["prep_now.py", str(self._request)])
        prep_now.main()

    def saved(self) -> dict[str, Any]:
        return day_breaks(writer.STORE, STATION, DAY)


def test_a_stretch_is_prepared_once_and_then_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    station = Station(tmp_path, monkeypatch)
    station.tune_in(0)
    assert len(station.asked) == 1
    assert len(station.saved()) == 4
    spoken = station.songs[0]["event_id"]
    made = sorted(path.name for path in (station.root / STATION).iterdir())
    assert made == sorted([f"{spoken}.json", f"{spoken}.wav"])
    station.tune_in(0)
    assert len(station.asked) == 1, "a full stretch ready: nothing sent"
    station.tune_in(1)
    assert len(station.asked) == 2
    assert len(station.saved()) == 8
    station.tune_in(0)
    assert len(station.asked) == 2


def test_the_song_after_a_break_stays_quiet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    station = Station(tmp_path, monkeypatch)
    station.tune_in(0)
    first = station.songs[0]["event_id"]
    rows, quiet = prep_now.stretch(station.songs[:3], {first: station.saved()[first]})
    assert quiet == 1
    assert len(rows) == 2


def test_a_station_without_a_profile_asks_nobody(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    station = Station(tmp_path, monkeypatch)
    station.tune_in(0, station="nobody")
    assert station.asked == []


def test_each_stretch_is_briefed_from_what_was_already_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    station = Station(tmp_path, monkeypatch)
    station.tune_in(0)
    station.tune_in(1)
    first, later = (next(s["brief"] for s in station.coming_up(n) if s["brief"]) for n in (0, 1))
    assert first["end_with"] == "Razor ninety-four seven"
    assert later["end_with"] == "Razor"
    assert first["kind"] != later["kind"]
    assert station.saved()[station.songs[0]["event_id"]].kind == first["kind"]


def test_the_log_is_asked_about_the_chosen_songs_at_their_air_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    station = Station(tmp_path, monkeypatch)
    station.tune_in(0)
    assert station.shows_looked_up == station.looked_up
    assert station.looked_up == [
        {
            station.songs[n]["event_id"]: datetime.fromisoformat(station.songs[n]["logged_at"])
            for n in (0, 2)
        }
    ]


def test_the_song_heard_before_is_known_except_at_the_very_front(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    station = Station(tmp_path, monkeypatch)
    station.songs[3]["path"] = None  # not playable, so never heard
    for number, song in enumerate(station.songs):
        song["title"] = f"Song {number}"
    rows, _ = prep_now.stretch(station.songs, {})
    assert rows[0]["before"] is None
    assert rows[1]["before"] == ("Sevendust", "Song 0")
    assert rows[4]["before"] == ("Sevendust", "Song 2")
