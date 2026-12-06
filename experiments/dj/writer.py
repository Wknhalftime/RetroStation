"""The DJ's writer: ask Claude for breaks over the next few songs, check them, save them.

Usage:
  uv run --with anthropic python experiments/dj/writer.py DAY_JSON FIRST_INDEX [--dry-run]
DAY_JSON comes from pull.py. The standing instructions are rulebook.md and the station's
profile is station_<CALL>.json. The program picks which songs get a break and what kind
(variety.py) and looks up what the station's log says about them (log_facts.py). A DJ with a
personas/<name>_life.md is given only what had happened by that day (life.py). The key is
read from RETRODJ_ANTHROPIC_API_KEY (environment or Windows user variable) and from nowhere
else. --dry-run prints the request and sends nothing.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

import variety
from life import lately, living, read_life
from log_facts import notes_for, shows_for
from prep_store import SavedBreak, day_breaks, save
from pydantic import BaseModel, ValidationError
from variety import Brief, Slot, plain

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
SAID_LINES = 6  # earlier breaks shown so their wording is not used again

log_notes = notes_for  # the station log; replaced by the tests
log_shows = shows_for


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
    before: tuple[str, str] | None = None
    """Artist and title heard just before it, when known."""


def load_profile(path: Path, day: date) -> dict[str, Any]:
    """A station profile, with its DJ from personas/ as ``day`` finds them.

    ``lately`` (what just happened in their life) is for the program to hand out one at a
    time; the request leaves it out of what the writer reads.
    """
    profile: dict[str, Any] = json.loads(path.read_text("utf-8"))
    name = profile["persona"]
    persona = json.loads((HERE / "personas" / f"{name}.json").read_text("utf-8"))
    life_file = HERE / "personas" / f"{name}_life.md"
    if life_file.exists():
        life = read_life(life_file)
        persona = living(persona, life, day)
        profile["lately"] = lately(life, day)
    profile["persona"] = persona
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


def max_words_late(window_s: float) -> int:
    """What fits if the break starts ``variety.LATE_S`` into the song instead."""
    return int((window_s - variety.LATE_S - CLEAR_S) * WORDS_PER_SECOND)


def _spoken_title(title: str) -> str:
    """The title as said on air: without "(...)" or a featured-artist tail."""
    return re.split(r"\(| f/", title)[0].strip()


def problems(
    item: Break,
    songs: Mapping[int, Upcoming],
    briefs: Mapping[int, Brief],
    station: str,
    used: set[str],
) -> list[str]:
    """Why a break must not go on air; empty when it may. Facts themselves are not checked."""
    song = songs.get(item.song_index)
    if item.song_index not in briefs or song is None or song.window_s is None:
        return ["no brief for this song"]
    found = []
    line = plain(item.line)
    if not line.startswith(plain(station)):
        found.append("does not open with the station name")
    for what in (song.artist, _spoken_title(song.title)):
        if plain(what).removeprefix("the ") not in line:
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
    # The median ignores the odd badly timed upload; between two, trust the earlier one.
    return sorted(starts)[(len(starts) - 1) // 2] if starts else None


def with_before(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Each row with the artist and title heard before it; only rows with a file are heard."""
    marked: list[dict[str, Any]] = []
    last: tuple[str, str] | None = None
    for row in rows:
        marked.append({**row, "before": last})
        if row["path"]:
            last = (row["artist"], row["title"])
    return marked


def upcoming(day: list[dict[str, Any]], first: int) -> list[Upcoming]:
    songs = []
    for row in [r for r in day[first:] if r["path"] and r["cues"]][:LOOK_AHEAD]:
        cue_in_s, cue_out_s = row["cues"][0] / 1000, row["cues"][1] / 1000
        # Uploads are matched by the whole file's length, which the cue-out point is not.
        length_s = row["duration_ms"] / 1000 if row.get("duration_ms") else cue_out_s
        vocals = vocal_start_s(row["artist"], row["title"], length_s)
        window = None if vocals is None else vocals - cue_in_s
        songs.append(
            Upcoming(
                row["i"],
                row["event_id"],
                row["at"],
                row["artist"],
                row["title"],
                window,
                cue_in_s,
                row.get("before"),
            )
        )
    return songs


def _slot(song: Upcoming, has_break: bool) -> Slot:
    """What the program knows of a song's room: leading in, and if the break waits for it."""
    if song.window_s is None or has_break:
        return Slot(song.index, None, song.before)
    return Slot(
        song.index,
        max_words(song.window_s),
        song.before,
        late_words=max_words_late(song.window_s),
    )


def brief_songs(
    profile: dict[str, Any],
    station_id: str,
    day: date,
    songs: list[Upcoming],
    saved: Mapping[str, SavedBreak],
) -> dict[int, Brief]:
    """Which of ``songs`` get a break and what each is to be, by song index."""
    history = [
        variety.heard(b.line, b.kind, profile, late=b.late_s > 0) for b in saved.values() if b.line
    ]
    slots = [_slot(song, song.event_id in saved) for song in songs]
    picked = variety.pick_songs(slots, QUIET_AFTER_A_BREAK, BREAKS_PER_STRETCH)
    by_index = {song.index: song for song in songs}
    on_air = {
        by_index[slot.index].event_id: datetime.combine(
            day, time.fromisoformat(by_index[slot.index].at)
        )
        for slot in picked
    }
    notes = log_notes(station_id, on_air) if on_air else {}
    shows = log_shows(station_id, on_air) if on_air else {}
    picked = [
        replace(
            slot,
            notes=notes.get(by_index[slot.index].event_id, ()),
            shows=shows.get(by_index[slot.index].event_id, ()),
            moments=tuple(profile.get("lately", ())),
        )
        for slot in picked
    ]
    return variety.plan(picked, history, profile)


def _searches(briefs: Mapping[int, Brief]) -> bool:
    """Only a story or an odd bit of news needs looking up."""
    return any(brief.kind in variety.NEWS for brief in briefs.values())


def _persona_for(persona: Mapping[str, Any], briefs: Mapping[int, Brief]) -> dict[str, Any]:
    """The persona as sent: their life goes only with a break that may use it.

    A writer tends to use what it is given, so sent every time it would be all over the air.
    """
    kinds = {brief.kind for brief in briefs.values()}
    hidden = set()
    if not kinds & {"story", "own_life"}:
        hidden.add("your_life_now")
    if "own_life" not in kinds:
        hidden.add("big_days_behind_you")
    return {key: value for key, value in persona.items() if key not in hidden}


def request_text(
    profile: dict[str, Any],
    day: date,
    songs: list[Upcoming],
    saved: list[SavedBreak],
    briefs: Mapping[int, Brief],
) -> str:
    said = [b for b in saved if b.line]
    coming = [
        {
            "song_index": s.index,
            "logged_at": s.at,
            "artist": s.artist,
            "title": s.title,
            "brief": briefs[s.index].as_request() if s.index in briefs else None,
        }
        for s in songs
    ]
    search = (
        f"Search only for the story or odd news, for what was news on or before {day:%d %B %Y}."
        if _searches(briefs)
        else "There is no search this time: state nothing as fact beyond what is written here."
    )
    station = {key: value for key, value in profile.items() if key != "lately"}
    station["persona"] = _persona_for(profile["persona"], briefs)
    return (
        f"Station: {json.dumps(station)}\n"
        f"The day being replayed: {day:%A %d %B %Y}.\n"
        "Already said today, newest last. Say it differently from these, the start included "
        "(only the station name itself and the ending the brief gives are meant to repeat): "
        f"{json.dumps([b.line for b in said[-SAID_LINES:]])}\n"
        "Made up already, never use again: "
        f"{json.dumps(sorted({bit for b in said for bit in b.invented}))}\n"
        f"Promises and picks to keep: {json.dumps([m for b in said for m in b.memory])}\n"
        f"Coming up: {json.dumps(coming)}\n"
        "Write one break for each song that has a brief, as the brief says; leave one out only "
        "if you have nothing true to say. A song with a null brief gets none. "
        f"{search} Then call submit_breaks once."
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


def tools_for(search: bool) -> list[dict[str, Any]]:
    web = {"type": "web_search_20260209", "name": "web_search", "max_uses": 5}
    return [web, SUBMIT] if search else [SUBMIT]


def ask(system: str, text: str, search: bool) -> Breaks:
    """One request, searching the web if allowed, ending in a submit_breaks call."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key())
    messages: list[dict[str, Any]] = [{"role": "user", "content": text}]
    for _ in range(4):  # a long search pauses the turn; send it back to go on
        reply = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=system,
            output_config={"effort": "medium"},
            tools=tools_for(search),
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
    briefs: Mapping[int, Brief],
    station: str,
    used: set[str],
) -> tuple[dict[int, Break], bool]:
    """The breaks to keep by song index, and whether the answer settles these songs.

    Rejected breaks go back to the writer once, with the reasons. A break that may air but is
    off its brief goes back too, and is still used if nothing better comes. Nothing is settled
    only when breaks were written and none may air.
    """
    search = _searches(briefs)
    asked = text
    kept: dict[int, Break] = {}
    off_brief: dict[int, Break] = {}
    for attempt in range(2):
        written = ask(system, asked, search).breaks
        if not written:
            return {**off_brief, **kept}, True
        rejected: list[str] = []
        unasked: list[Break] = []
        for item in written:
            if item.song_index not in briefs:
                print(f"song {item.song_index}: dropped, it has no brief")
                unasked.append(item)
                continue
            found = problems(item, songs, briefs, station, used)
            if item.song_index in kept:
                found.append("already has a break")
            misses = []
            if not found:
                song = songs[item.song_index]
                names = (song.artist, _spoken_title(song.title))
                misses = variety.off_brief(item.line, briefs[item.song_index], names)
            print(f"song {item.song_index}: {item.line}\n  {'; '.join(found + misses) or 'passes'}")
            if misses and attempt == 0:
                off_brief[item.song_index] = item
            if found or (misses and attempt == 0):
                rejected.append(f"({'; '.join(found + misses)}) {item.model_dump_json()}")
            else:
                kept[item.song_index] = item
        # Extra breaks are not worth a paid retry, unless they are all there was.
        if unasked and not (rejected or kept or off_brief):
            rejected = [f"(no brief for this song) {item.model_dump_json()}" for item in unasked]
        if not rejected:
            return {**off_brief, **kept}, True
        asked = (
            f"{text}\n\nThese are already accepted, do not send them again: "
            f"{[item.model_dump_json() for item in kept.values()]}\nThese need fixing: "
            f"{rejected}\nFix them and call submit_breaks."
        )
        if search:
            asked += " Their sources are already checked, so search again only for something new."
    usable = {**off_brief, **kept}
    return usable, bool(usable)


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--dry-run"]
    day_file, first = Path(args[0]), int(args[1])
    rows = with_before(json.loads(day_file.read_text("utf-8")))
    day = date.fromisoformat(re.search(r"\d{4}-\d{2}-\d{2}", day_file.name)[0])  # type: ignore[index]
    profile = load_profile(HERE / "station_WZOR.json", day)
    station_id = rows[0]["station_id"]
    saved = day_breaks(STORE, station_id, day.isoformat())
    songs = upcoming(rows, first)
    if all(song.event_id in saved for song in songs):
        print("already prepared; nothing sent")
        return
    if "--dry-run" in sys.argv:
        briefs = brief_songs(profile, station_id, day, songs, saved)
        print(request_text(profile, day, songs, list(saved.values()), briefs))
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
    briefs = brief_songs(profile, station_id, day, songs, saved)
    by_index = {song.index: song for song in songs}
    used = {bit for b in saved.values() for bit in b.invented}
    breaks: dict[int, Break] = {}
    settled = True  # no brief, nothing to talk over: ask nobody
    if briefs:
        text = request_text(profile, day, songs, list(saved.values()), briefs)
        try:
            breaks, settled = write_checked(system, text, by_index, briefs, profile["name"], used)
        except ValidationError as bad:
            raise SystemExit(f"the writer's answer did not fit the form: {bad}") from bad
    if not settled:
        return  # nothing saved, so the next run tries again
    accepted = {by_index[index].event_id: index for index in breaks}
    for song in songs:
        if song.event_id in saved:
            continue
        kept = SavedBreak(station_id, song.event_id, day.isoformat())
        if song.event_id in accepted:
            index = accepted[song.event_id]
            said = breaks[index]
            kept = replace(
                kept,
                line=said.line,
                vocals_at_s=None if song.window_s is None else song.window_s + song.cue_in_s,
                sources=tuple(said.sources),
                invented=tuple(said.invented),
                memory=tuple(said.memory),
                kind=briefs[index].kind,
                late_s=briefs[index].late_s,
            )
        save(STORE, kept)


if __name__ == "__main__":
    main()
