"""The DJ's writer: ask Claude for breaks over the next few songs, check them, save them.

Usage:
  uv run --with anthropic python experiments/dj/writer.py DAY_JSON FIRST_INDEX [--dry-run]
DAY_JSON comes from pull.py. The standing instructions are rulebook.md and the station's
profile is station_<CALL>.json. The key is read from RETRODJ_ANTHROPIC_API_KEY (environment or
Windows user variable) and from nowhere else. --dry-run prints the request and sends nothing.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from prep_store import SavedBreak, day_breaks, save
from pydantic import BaseModel, ValidationError

HERE = Path(__file__).parent
STORE = HERE / "out" / "prep.db"
KEY_NAME = "RETRODJ_ANTHROPIC_API_KEY"
MODEL = "claude-opus-5-5"
LOOK_AHEAD = 4
QUIET_AFTER_A_BREAK = 1
BREAKS_PER_STRETCH = 2
WORDS_PER_SECOND = 2.3  # measured: a break with pauses ran 2.4
LEAD_S = 1.5
CLEAR_S = 0.3


class Break(BaseModel):
    song_index: int
    line: str
    sources: list[str]
    invented: list[str]
    memory: list[str]


class Breaks(BaseModel):
    breaks: list[Break]


@dataclass(frozen=True)
class Upcoming:
    """A song the DJ may talk before, and how many seconds there are to do it."""

    index: int
    event_id: str
    at: str
    artist: str
    title: str
    window_s: float | None
    cue_in_s: float = 0.0


def load_profile(path: Path) -> dict[str, Any]:
    """A station profile, with its DJ's personality filled in from personas/."""
    profile: dict[str, Any] = json.loads(path.read_text("utf-8"))
    persona = HERE / "personas" / f"{profile['persona']}.json"
    profile["persona"] = json.loads(persona.read_text("utf-8"))
    return profile


def _strings() -> dict[str, Any]:
    return {"type": "array", "items": {"type": "string"}}


SUBMIT = {
    "name": "submit_breaks",
    "description": "Hand in the breaks. Call it once, with an empty list to stay quiet.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["breaks"],
        "properties": {
            "breaks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["song_index", "line", "sources", "invented", "memory"],
                    "properties": {
                        "song_index": {"type": "integer"},
                        "line": {"type": "string"},
                        "sources": _strings(),
                        "invented": _strings(),
                        "memory": _strings(),
                    },
                },
            }
        },
    },
}


def max_words(window_s: float) -> int:
    return int((window_s + LEAD_S - CLEAR_S) * WORDS_PER_SECOND)


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", text.lower().replace("'", "")).split())


def _spoken_title(title: str) -> str:
    """The title as said on air: without "(...)" or a featured-artist tail."""
    return re.split(r"\(| f/", title)[0].strip()


def problems(item: Break, songs: Mapping[int, Upcoming], station: str, used: set[str]) -> list[str]:
    """Why a break must not go on air; empty when it may. Facts themselves are not checked."""
    song = songs.get(item.song_index)
    if song is None or song.window_s is None:
        return ["not a song the DJ may talk before"]
    found = []
    line = _plain(re.sub(r"\[[^\]]*\]", "", item.line))
    if not line.startswith(_plain(station)):
        found.append("does not open with the station name")
    for what in (song.artist, _spoken_title(song.title)):
        if _plain(what).removeprefix("the ") not in line:
            found.append(f"does not say {what!r}")
    if len(line.split()) > max_words(song.window_s):
        found.append(f"too long: {len(line.split())} words in {song.window_s:.0f}s")
    if reused := used.intersection(item.invented):
        found.append(f"reuses {sorted(reused)}")
    return found


def vocal_start_s(artist: str, title: str, length_s: float) -> float | None:
    """When the singing starts, from LRCLIB's timed lyrics (times only); None if unknown."""
    query = urllib.parse.urlencode({"artist_name": artist, "track_name": _spoken_title(title)})
    request = urllib.request.Request(
        "https://lrclib.net/api/search?" + query,
        headers={"User-Agent": "generic-lyrics-timing/0.1"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as reply:
            hits = json.load(reply)
    except (OSError, ValueError):
        return None
    starts = []
    for hit in hits:
        if hit.get("syncedLyrics") and abs((hit.get("duration") or 0) - length_s) <= 4:
            stamp = re.search(r"\[(\d+):(\d+\.\d+)\]\s*[^\s♪]", hit["syncedLyrics"])
            if stamp:
                starts.append(int(stamp[1]) * 60 + float(stamp[2]))
    # The median ignores the odd badly timed upload.
    return sorted(starts)[len(starts) // 2] if starts else None


def upcoming(day: list[dict[str, Any]], first: int) -> list[Upcoming]:
    songs = []
    for row in [r for r in day[first:] if r["path"] and r["cues"]][:LOOK_AHEAD]:
        cue_in_s, cue_out_s = row["cues"][0] / 1000, row["cues"][1] / 1000
        vocals = vocal_start_s(row["artist"], row["title"], cue_out_s)
        window = None if vocals is None else vocals - cue_in_s
        songs.append(
            Upcoming(
                row["i"], row["event_id"], row["at"], row["artist"], row["title"], window, cue_in_s
            )
        )
    return songs


def request_text(
    profile: dict[str, Any], day: date, songs: list[Upcoming], saved: list[SavedBreak]
) -> str:
    said = [{"line": b.line, "invented": b.invented, "memory": b.memory} for b in saved if b.line]
    coming = [
        {
            "song_index": s.index,
            "logged_at": s.at,
            "artist": s.artist,
            "title": s.title,
            "max_words": None if s.window_s is None else max_words(s.window_s),
        }
        for s in songs
    ]
    return (
        f"Station: {json.dumps(profile)}\n"
        f"The day being replayed: {day:%A %d %B %Y}. Search for what was news on or before it.\n"
        f"Said earlier this day: {json.dumps(said)}\n"
        f"Coming up: {json.dumps(coming)}\n"
        "A song with no max_words cannot be talked before. Write up to "
        f"{BREAKS_PER_STRETCH} breaks for these songs, leaving at least "
        f"{QUIET_AFTER_A_BREAK} song quiet between them: at most one story, the rest short "
        "fill-ins. Then call submit_breaks once with all of them."
    )


def api_key() -> str:
    key = os.environ.get(KEY_NAME)
    if not key and sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as env:
                key = winreg.QueryValueEx(env, KEY_NAME)[0]
        except FileNotFoundError:
            key = None
    if not key:
        raise SystemExit(f"{KEY_NAME} is not set (a Windows user variable)")
    return str(key)


def ask(system: str, text: str) -> Breaks:
    """One request, searching the web as it needs, ending in a submit_breaks call."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key())
    messages: list[dict[str, Any]] = [{"role": "user", "content": text}]
    for _ in range(4):  # a long search pauses the turn; send it back to go on
        reply = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=system,
            output_config={"effort": "medium"},
            tools=[
                {"type": "web_search_20260209", "name": "web_search", "max_uses": 5},
                SUBMIT,
            ],
            messages=messages,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        usage = reply.usage
        print(f"tokens in {usage.input_tokens}, out {usage.output_tokens}")
        if reply.stop_reason == "refusal":
            raise SystemExit("the writer declined this request")
        for block in reply.content:
            if block.type == "tool_use" and block.name == "submit_breaks":
                return Breaks.model_validate(block.input)
        if reply.stop_reason != "pause_turn":
            raise SystemExit(f"no breaks handed in (stop: {reply.stop_reason})")
        messages.append({"role": "assistant", "content": reply.content})
    raise SystemExit("the writer did not finish")


def write_checked(
    system: str,
    text: str,
    songs: Mapping[int, Upcoming],
    station: str,
    used: set[str],
) -> tuple[dict[int, Break], bool]:
    """The breaks to keep by song index, and whether the answer settles these songs.

    Rejected breaks go back to the writer once, with the reasons. After that what passed is
    kept; nothing is settled only when breaks were written and none passed.
    """
    asked = text
    kept: dict[int, Break] = {}
    for _ in range(2):
        written = ask(system, asked).breaks
        if not written:
            return kept, True
        rejected = []
        for item in written:
            found = problems(item, songs, station, used)
            if any(abs(item.song_index - other) <= QUIET_AFTER_A_BREAK for other in kept):
                found.append("too close to another break")
            if len(kept) >= BREAKS_PER_STRETCH:
                found.append("one break too many")
            print(f"song {item.song_index}: {item.line}\n  {'; '.join(found) or 'passes'}")
            if found:
                rejected.append(f"({'; '.join(found)}) {item.model_dump_json()}")
            else:
                kept[item.song_index] = item
        if not rejected:
            return kept, True
        asked = (
            f"{text}\n\nThese are already accepted, do not send them again: "
            f"{[item.model_dump_json() for item in kept.values()]}\nThese were rejected: "
            f"{rejected}\nFix them and call submit_breaks. Their sources are already checked, "
            "so search again only for something new."
        )
    return kept, bool(kept)


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--dry-run"]
    day_file, first = Path(args[0]), int(args[1])
    rows = json.loads(day_file.read_text("utf-8"))
    day = date.fromisoformat(re.search(r"\d{4}-\d{2}-\d{2}", day_file.name)[0])  # type: ignore[index]
    profile = load_profile(HERE / "station_WZOR.json")
    station_id = rows[0]["station_id"]
    saved = day_breaks(STORE, station_id, day.isoformat())
    songs = upcoming(rows, first)
    if all(song.event_id in saved for song in songs):
        print("already prepared; nothing sent")
        return
    if "--dry-run" in sys.argv:
        print(request_text(profile, day, songs, list(saved.values())))
        return
    prepare(profile, station_id, day, songs, saved)


def prepare(
    profile: dict[str, Any],
    station_id: str,
    day: date,
    songs: list[Upcoming],
    saved: Mapping[str, SavedBreak],
) -> None:
    """Write the breaks for ``songs`` and save every one of them as prepared."""
    system = (HERE / "rulebook.md").read_text("utf-8")
    text = request_text(profile, day, songs, list(saved.values()))
    by_index = {song.index: song for song in songs}
    used = {bit for b in saved.values() for bit in b.invented}
    try:
        if all(song.window_s is None for song in songs):
            breaks, settled = {}, True  # nothing to talk over: ask nobody
        else:
            breaks, settled = write_checked(system, text, by_index, profile["name"], used)
    except ValidationError as bad:
        raise SystemExit(f"the writer's answer did not fit the form: {bad}") from bad
    if not settled:
        return  # nothing saved, so the next run tries again
    accepted = {by_index[index].event_id: item for index, item in breaks.items()}
    for song in songs:
        if song.event_id in saved:
            continue
        said = accepted.get(song.event_id)
        kept = SavedBreak(station_id, song.event_id, day.isoformat())
        if said:
            kept = SavedBreak(
                station_id,
                song.event_id,
                day.isoformat(),
                line=said.line,
                vocals_at_s=None if song.window_s is None else song.window_s + song.cue_in_s,
                sources=tuple(said.sources),
                invented=tuple(said.invented),
                memory=tuple(said.memory),
            )
        save(STORE, kept)


if __name__ == "__main__":
    main()
