"""A DJ's life by date: what is true on the day being replayed, and nothing after it."""

from __future__ import annotations

import json
from datetime import date
from itertools import pairwise
from pathlib import Path

import pytest
import writer
from life import Life, big_days, lately, living, now, past, read_life
from variety import Brief, Said, Slot, plan

SAMPLE = """# Someone: a life

Born: 1975-03-18
Born Rex: 2000-03-01

## Chapters

- 2001-07-29 on: On air.
- 2000-05-20 to 2013-10-18 [Rex]: Rex, your dog.
- 2006-06-17 on [Kit]: Kit, your wife.

## Days

- 2004-11-01: Too long ago to be lately.
- 2004-11-25: Rex got the pie.
- 2004-12-04: Bought a bandana.
- 2004-12-05: This happens today.
- 2006-06-17 big: Married Kit.
"""
DAY = date(2004, 12, 5)
PERSONA = {"name": "Someone", "details": ["Packers"], "tics": ["man"]}


def sample(tmp_path: Path, text: str = SAMPLE) -> Life:
    path = tmp_path / "life.md"
    path.write_text(text, "utf-8")
    return read_life(path)


@pytest.mark.parametrize(
    "bad",
    ["- 2004-13-01: No such month.", "- someday: Maybe.", "-2004-01-01: No space.", "Born: soon"],
)
def test_a_line_that_cannot_be_read_is_an_error_not_a_gap(tmp_path: Path, bad: str) -> None:
    with pytest.raises(ValueError, match="line 3"):
        sample(tmp_path, f"Born: 1975-03-18\n\n{bad}\n")


def test_a_life_needs_a_birthday(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Born"):
        sample(tmp_path, "- 2004-01-01: Something.\n")


def test_a_chapter_holds_from_the_day_after_it_starts_to_its_last_day(tmp_path: Path) -> None:
    life = sample(tmp_path)
    assert now(life, date(2000, 5, 20)) == []
    assert now(life, date(2000, 5, 21)) == ["Rex, your dog. (age 0)"]
    assert "Rex, your dog. (age 13)" in now(life, date(2013, 10, 18))
    assert now(life, date(2013, 10, 19)) == ["On air.", "Kit, your wife."]


def test_what_happened_lately_is_the_last_three_weeks_newest_first(tmp_path: Path) -> None:
    assert lately(sample(tmp_path), DAY) == [
        "yesterday: Bought a bandana.",
        "last week: Rex got the pie.",
    ]


def test_big_days_are_remembered_and_only_once_they_have_happened(tmp_path: Path) -> None:
    life = sample(tmp_path)
    assert big_days(life, date(2006, 6, 17)) == []
    assert big_days(life, date(2023, 1, 1)) == ["June 2006: Married Kit."]


def test_the_past_can_be_read_with_its_dates_and_never_the_future(tmp_path: Path) -> None:
    dated = past(sample(tmp_path), DAY)
    assert dated == [
        "2004-11-01: Too long ago to be lately.",
        "2004-11-25: Rex got the pie.",
        "2004-12-04: Bought a bandana.",
    ]


def test_living_adds_the_days_facts_to_the_persona(tmp_path: Path) -> None:
    persona = living(PERSONA, sample(tmp_path), DAY)
    assert persona["age"] == 29
    assert persona["your_life_now"] == ["On air.", "Rex, your dog. (age 4)"]
    assert persona["details"] == ["Rex", "Packers"]
    assert persona["big_days_behind_you"] == []
    assert persona["tics"] == ["man"]
    assert PERSONA["details"] == ["Packers"], "the file's persona is left as read"


def profile_of(persona: dict[str, object]) -> dict[str, object]:
    return {"name": "Razor", "full_name": "Razor ninety-four seven", "persona": persona}


BEFORE_OWN_LIFE = [Said(kind=kind) for kind in ("story", "bring_in", "listener", "time_check")]
LIVED = profile_of(
    {"name": "Someone", "your_life_now": ["Rex, your dog."], "details": ["Rex", "Packers"]}
)
MOMENTS = ("yesterday: Rex got the pie.", "last week: Burned the chili.")


def test_a_moment_from_lately_is_what_an_own_life_break_hints_at() -> None:
    brief = plan([Slot(0, 45, moments=MOMENTS)], BEFORE_OWN_LIFE, LIVED)[0]
    assert (brief.kind, brief.own_life) == ("own_life", MOMENTS[0])
    assert "Rex" not in brief.leave_out, "someone in the moment may be named"
    assert "Packers" in brief.leave_out


def test_each_own_life_break_in_a_day_takes_the_next_moment_then_a_name() -> None:
    history = [Said(kind="own_life"), *[Said() for _ in range(3)], *BEFORE_OWN_LIFE]
    brief = plan([Slot(0, 45, moments=MOMENTS)], history, LIVED)[0]
    assert brief.own_life == MOMENTS[1]
    brief = plan([Slot(0, 45, moments=MOMENTS[:1])], history, LIVED)[0]
    assert brief.own_life == "Rex"


def test_only_other_breaks_are_told_to_leave_his_people_out() -> None:
    brief = plan([Slot(0, 45, moments=MOMENTS)], [Said(kind="story")], LIVED)[0]
    assert brief.own_life is None
    assert {"Rex", "Packers"} <= set(brief.leave_out)


def station_in(folder: Path, persona: str) -> Path:
    (folder / "personas").mkdir()
    (folder / "personas" / "p.json").write_text(persona, "utf-8")
    station = folder / "station_TEST.json"
    station.write_text(json.dumps({"name": "Razor", "persona": "p"}), "utf-8")
    return station


def test_a_dj_without_a_life_file_is_as_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    station = station_in(tmp_path, json.dumps(PERSONA))
    monkeypatch.setattr(writer, "HERE", tmp_path)
    assert writer.load_profile(station, DAY) == {"name": "Razor", "persona": PERSONA}


REAL_STATION = writer.HERE / "station_WZOR.json"
REAL_LIFE = writer.HERE / "personas" / "jason_mills_life.md"


def request_for(day: date) -> tuple[str, dict[str, object]]:
    """The whole request the writer would get on ``day``, with an own-life break in it."""
    profile = writer.load_profile(REAL_STATION, day)
    song = writer.Upcoming(0, "e0", "16:14", "Sevendust", "Enemy", 30.0)
    moments = tuple(profile.get("lately", ()))
    # 45 words is too few for news, so the break due here is the own-life one.
    briefs = plan([Slot(0, 45, moments=moments)], BEFORE_OWN_LIFE, profile)
    return writer.request_text(profile, day, [song], [], briefs), profile


@pytest.mark.parametrize(
    "day",
    [date(2001, 8, 1), date(2004, 12, 5), date(2013, 10, 18), date(2015, 6, 1), date(2024, 1, 15)],
)
def test_nothing_from_after_the_day_reaches_the_writer(day: date) -> None:
    life = read_life(REAL_LIFE)
    text, profile = request_for(day)
    given = text + json.dumps(profile.get("lately", []))
    later = [d.text for d in life.days if d.on >= day]
    later += [c.text for c in life.chapters if c.start >= day]
    assert later, "there is a future to leak"
    assert [t for t in later if json.dumps(t)[1:-1] in given] == []


def test_only_the_brief_carries_what_happened_lately() -> None:
    text, profile = request_for(date(2004, 12, 5))
    lines = profile["lately"]
    assert isinstance(lines, list) and len(lines) > 1
    assert json.dumps(lines[0])[1:-1] in text.split("Coming up: ")[1]
    assert json.dumps(lines[1])[1:-1] not in text
    assert "lately" not in json.loads(text.split("Station: ")[1].splitlines()[0])


def names_on(day: date) -> list[str]:
    persona = writer.load_profile(REAL_STATION, day)["persona"]
    return list(persona["details"])


def test_the_dog_already_on_air_is_alive_then_and_not_years_on() -> None:
    assert "Brisket" in names_on(date(2004, 12, 5))
    assert "Brisket" not in names_on(date(2023, 12, 4))
    assert "Kringle" in names_on(date(2023, 12, 4))
    assert "Kringle" not in names_on(date(2004, 12, 5))


def test_every_name_is_in_its_own_chapter_and_has_one_at_a_time() -> None:
    life = read_life(REAL_LIFE)
    named = [c for c in life.chapters if c.name]
    assert [c.text for c in named if str(c.name) not in c.text] == []
    for name in {c.name for c in named}:
        spans = sorted((c.start, c.until or date.max) for c in named if c.name == name)
        assert all(a[1] <= b[0] for a, b in pairwise(spans)), name


def test_the_life_is_written_so_it_cannot_give_itself_away() -> None:
    """No later year, no hindsight, no word he never says, no team he follows."""
    life = read_life(REAL_LIFE)
    persona = json.loads((writer.HERE / "personas" / "jason_mills.json").read_text("utf-8"))
    banned = [*persona["never_says"], "later", "eventually", "someday", "one day", "years on"]
    banned += ["first dog", "first wife", "first marriage", "packers", "bears"]
    entries = [(c.start, c.text) for c in life.chapters] + [(d.on, d.text) for d in life.days]
    for start, text in entries:
        words = f" {' '.join(writer.plain(text).split())} "
        assert [w for w in banned if f" {w} " in words] == [], text
        years = [int(w) for w in words.split() if w.isdigit() and len(w) == 4]
        assert all(year <= start.year for year in years), text


def thanksgiving(day: date) -> bool:
    return day.month == 11 and day.weekday() == 3 and 22 <= day.day <= 28


def test_a_day_that_names_its_weekday_or_holiday_is_dated_on_it() -> None:
    weekdays = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    for entry in read_life(REAL_LIFE).days:
        words = writer.plain(entry.text).split()
        for number, name in enumerate(weekdays):
            assert name not in words or entry.on.weekday() == number, entry.text
        assert "thanksgiving" not in words or thanksgiving(entry.on), entry.text
        assert "halloween" not in words or (entry.on.month, entry.on.day) == (10, 31), entry.text


def test_what_he_remembers_is_rotated_day_by_day_but_yesterday_leads(tmp_path: Path) -> None:
    text = "Born: 1975-03-18\n\n- 2004-11-20: A.\n- 2004-11-22: B.\n- 2004-12-04: Fresh.\n"
    life = sample(tmp_path, text)
    mornings = [lately(life, date(2004, 12, d)) for d in (5, 8, 9)]
    assert mornings[0][0].endswith("Fresh.")
    assert mornings[1][0] != mornings[2][0], "not the same old thing two days running"
    assert all(len(lines) == 3 for lines in mornings)


def test_an_own_life_break_with_nothing_new_makes_up_no_event() -> None:
    brief = plan([Slot(0, 45)], BEFORE_OWN_LIFE, LIVED)[0]
    assert (brief.kind, brief.own_life) == ("own_life", "Rex")
    assert "nothing new has happened" in brief.what
    told = plan([Slot(0, 45, moments=MOMENTS)], BEFORE_OWN_LIFE, LIVED)[0]
    assert "nothing new" not in told.what
    plain_dj = profile_of({"name": "Someone", "own_life": "A dog, Rex", "details": ["Rex"]})
    assert "nothing new" not in plan([Slot(0, 45)], BEFORE_OWN_LIFE, plain_dj)[0].what


@pytest.mark.parametrize(
    ("kind", "life_now", "memories"),
    [("bring_in", False, False), ("story", True, False), ("own_life", True, True)],
)
def test_his_life_only_travels_with_a_break_that_may_use_it(
    kind: str, life_now: bool, memories: bool
) -> None:
    profile = writer.load_profile(REAL_STATION, date(2004, 12, 5))
    song = writer.Upcoming(0, "e0", "16:14", "Sevendust", "Enemy", 30.0)
    brief = Brief(0, kind, "what", 30, "Razor", say_name=False, say_slogan=False)
    text = writer.request_text(profile, date(2004, 12, 5), [song], [], {0: brief})
    persona = json.loads(text.split("Station: ")[1].splitlines()[0])["persona"]
    assert ("your_life_now" in persona) is life_now
    assert ("big_days_behind_you" in persona) is memories
    assert "your_life_now" in profile["persona"], "the profile itself is not cut down"
