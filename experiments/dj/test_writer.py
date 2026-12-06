"""The writer's checks and its one retry, with a stand-in for Claude."""

from __future__ import annotations

import io
import json
import re
import urllib.request
from datetime import date
from typing import Any

import pytest
import variety
import writer
from prep_store import SavedBreak
from variety import KINDS, Brief, Slot, plain, plan

SONGS = {n: writer.Upcoming(n, f"e{n}", "16:14", "Sevendust", "Enemy", 18.0) for n in range(4)}
GOOD = "Razor. Here's Sevendust, Enemy, on Razor."
TOO_LONG = GOOD + " um" * 60  # runs into the singing
OFF_BRIEF = "Razor. Here's Sevendust, Enemy, on Razor ninety-four seven."


def brief(index: int, kind: str = "bring_in") -> Brief:
    return Brief(index, kind, "what", 30, "Razor", say_name=False, say_slogan=False)


BRIEFS = {0: brief(0), 2: brief(2)}


def a_break(index: int, line: str = GOOD) -> writer.Break:
    return writer.Break(song_index=index, line=line, sources=[], invented=[], memory=[])


def run(
    monkeypatch: pytest.MonkeyPatch,
    *answers: list[writer.Break],
    briefs: dict[int, Brief] = BRIEFS,
) -> tuple[Any, list[tuple[str, bool]]]:
    asked: list[tuple[str, bool]] = []
    queue = list(answers)

    def fake(system: str, text: str, search: bool) -> writer.Breaks:
        asked.append((text, search))
        return writer.Breaks(breaks=queue.pop(0))

    monkeypatch.setattr(writer, "ask", fake)
    return writer.write_checked("s", "REQUEST", SONGS, briefs, "Razor", set()), asked


def test_good_breaks_are_kept_after_one_request(monkeypatch: pytest.MonkeyPatch) -> None:
    (kept, settled), asked = run(monkeypatch, [a_break(0), a_break(2)])
    assert list(kept) == [0, 2]
    assert settled
    assert len(asked) == 1


def test_a_break_for_a_song_without_a_brief_is_dropped_without_asking_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (kept, settled), asked = run(monkeypatch, [a_break(0), a_break(1)])
    assert list(kept) == [0]
    assert settled
    assert len(asked) == 1


def test_an_answer_with_only_unbriefed_songs_goes_back(monkeypatch: pytest.MonkeyPatch) -> None:
    (kept, settled), asked = run(monkeypatch, [a_break(1)], [a_break(0)])
    assert list(kept) == [0]
    assert settled
    assert "no brief" in asked[1][0]


def test_a_rejected_break_can_be_fixed(monkeypatch: pytest.MonkeyPatch) -> None:
    (kept, settled), _ = run(monkeypatch, [a_break(0, TOO_LONG)], [a_break(0)])
    assert list(kept) == [0]
    assert settled


def test_what_passed_is_kept_when_another_fails_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = ([a_break(0), a_break(2, TOO_LONG)], [a_break(2, TOO_LONG)])
    (kept, settled), _ = run(monkeypatch, *answers)
    assert list(kept) == [0]
    assert settled


def test_nothing_is_settled_when_none_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    (kept, settled), _ = run(monkeypatch, [a_break(0, TOO_LONG)], [a_break(0, TOO_LONG)])
    assert not kept
    assert not settled


def test_saying_nothing_settles_the_songs(monkeypatch: pytest.MonkeyPatch) -> None:
    (kept, settled), _ = run(monkeypatch, [])
    assert not kept
    assert settled


def test_a_break_off_its_brief_is_asked_for_again(monkeypatch: pytest.MonkeyPatch) -> None:
    (kept, settled), asked = run(monkeypatch, [a_break(0, OFF_BRIEF)], [a_break(0)])
    assert kept[0].line == GOOD
    assert settled
    assert "does not end with" in asked[1][0]


@pytest.mark.parametrize("second", [[a_break(0, OFF_BRIEF)], [], [a_break(0, TOO_LONG)]])
def test_being_off_the_brief_never_costs_the_break(
    monkeypatch: pytest.MonkeyPatch, second: list[writer.Break]
) -> None:
    (kept, settled), asked = run(monkeypatch, [a_break(0, OFF_BRIEF)], second)
    assert kept[0].line == OFF_BRIEF
    assert settled
    assert len(asked) == 2


def test_a_search_is_allowed_only_for_a_story(monkeypatch: pytest.MonkeyPatch) -> None:
    _, asked = run(monkeypatch, [a_break(0)])
    assert asked[0][1] is False
    _, asked = run(monkeypatch, [a_break(0)], briefs={0: brief(0, "story")})
    assert asked[0][1] is True
    _, asked = run(monkeypatch, [a_break(0)], briefs={0: brief(0, "odd_news")})
    assert asked[0][1] is True
    assert [tool["name"] for tool in writer.tools_for(False)] == ["submit_breaks"]
    assert [tool["name"] for tool in writer.tools_for(True)] == ["web_search", "submit_breaks"]


def test_calling_the_song_next_is_sent_back(monkeypatch: pytest.MonkeyPatch) -> None:
    later = "Razor. Sevendust next, Enemy, on Razor."
    (kept, _), asked = run(monkeypatch, [a_break(0, later)], [a_break(0)])
    assert kept[0].line == GOOD
    assert "already playing" in asked[1][0]


def test_lyric_timings_are_matched_to_the_files_real_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[float] = []
    monkeypatch.setattr(writer, "vocal_start_s", lambda artist, title, length: asked.append(length))
    row = {"i": 0, "event_id": "e", "at": "11:51", "artist": "A", "title": "T", "path": "p"}
    row |= {"cues": [0, 244700], "duration_ms": 250160}
    writer.upcoming([row, {**row, "duration_ms": None}], 0)
    assert asked == [250.16, 244.7]


def test_when_two_timings_disagree_the_earlier_one_is_trusted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hits = [{"duration": 200, "syncedLyrics": f"[00:{at}.00] la"} for at in ("18", "08")]
    reply = json.dumps(hits).encode()
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: io.BytesIO(reply))
    assert writer.vocal_start_s("A", "T", 200) == 8.0


def test_jason_is_never_asked_for_a_word_he_never_says() -> None:
    profile = writer.load_profile(writer.HERE / "station_WZOR.json", date(2004, 12, 5))
    never = plan([Slot(0, 60)], [], profile)[0].never_says
    rulebook = (writer.HERE / "rulebook.md").read_text("utf-8")
    asked_of_him = plain(" ".join([rulebook, *(kind.what for kind in KINDS)]))
    assert never
    assert [word for word in never if re.search(f" {word} ", f" {asked_of_him} ")] == []


def test_a_break_that_waits_for_its_song_is_budgeted_for_less_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(writer, "log_notes", lambda station, songs: {})
    monkeypatch.setattr(writer, "log_shows", lambda station, songs: {})
    day = date(2004, 12, 5)
    profile = writer.load_profile(writer.HERE / "station_WZOR.json", day)
    saved = {"x": SavedBreak("s", "x", day.isoformat(), line="Razor. Jet.", kind="bring_in")}
    songs = [writer.Upcoming(n, f"e{n}", "16:14", "Sevendust", "Enemy", 30.0) for n in range(4)]

    briefs = writer.brief_songs(profile, "s", day, songs, saved)

    assert [brief.late_s for brief in briefs.values()] == [variety.LATE_S, variety.LATE_S]
    assert briefs[0].max_words == writer.max_words_late(30.0) < writer.max_words(30.0)


def test_the_room_left_after_waiting_for_the_song() -> None:
    assert writer.max_words_late(18.0) == 33  # 3 s of music first, 0.3 s clear of the singing
    assert writer.max_words_late(2.0) < 0
