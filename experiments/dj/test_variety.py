"""The program's choice of songs, kind of break, sign-off and what to rest."""

from __future__ import annotations

import pytest
from variety import LATE_S, Said, Slot, heard, off_brief, pick_songs, plan

PROFILE = {
    "name": "Razor",
    "full_name": "Razor ninety-four seven",
    "slogan": "The Cutting Edge of Rock",
    "persona": {
        "name": "Jason Mills",
        "own_life": "A dog named Brisket",
        "details": ["Brisket", "Packers", "Bears"],
        "tics": ["man"],
    },
}
BEFORE = ("Jet", "Cold Hard Bitch")


def slot(index: int, room: int | None = 60, **extra: object) -> Slot:
    return Slot(index, room, **extra)  # type: ignore[arg-type]


def kinds_over(history: list[Said], count: int, **extra: object) -> list[str]:
    """The kinds chosen for ``count`` breaks, one request at a time."""
    chosen = []
    for _ in range(count):
        brief = plan([slot(0, **extra)], history, PROFILE)[0]
        chosen.append(brief.kind)
        history = [*history, Said(kind=brief.kind)]
    return chosen


def test_every_other_song_gets_a_break_up_to_the_limit() -> None:
    slots = [slot(n) for n in range(6)]
    assert [s.index for s in pick_songs(slots, gap=1, count=2)] == [0, 2]


def test_a_song_with_no_room_is_passed_over() -> None:
    slots = [slot(0, None), slot(1, 8), slot(2), slot(3), slot(4)]
    assert [s.index for s in pick_songs(slots, gap=1, count=2)] == [2, 4]


def test_a_day_starts_with_a_story_when_there_is_room() -> None:
    assert plan([slot(0)], [], PROFILE)[0].kind == "story"


def test_a_personality_with_only_a_name_still_gets_every_break_planned() -> None:
    """A new personality made on the DJ tab starts as a name and nothing else."""
    bare = {**PROFILE, "persona": {"name": "Ada Vance"}}
    briefs = plan([slot(n) for n in range(10)], [], bare)
    assert len(briefs) == 10
    assert all(brief.never_says == () for brief in briefs.values())
    assert heard("Razor. Here's Jet.", "bring_in", bare).gave_name is False


def test_a_short_intro_never_gets_a_story_or_a_caller() -> None:
    assert not {"story", "listener"} & set(kinds_over([], 8, room=30))


def test_news_is_every_other_break_a_story_then_something_odd() -> None:
    chosen = kinds_over([], 6)
    news = {n: kind for n, kind in enumerate(chosen) if kind in ("story", "odd_news")}
    assert news == {0: "story", 2: "odd_news", 4: "story"}


def test_the_other_kinds_take_turns() -> None:
    chosen = kinds_over([Said(kind="story")], 6, before=BEFORE, notes=("worn out",))
    others = [kind for kind in chosen if kind not in ("story", "odd_news")]
    assert others == ["back_sell", "spins", "bring_in"]
    assert len(set(kinds_over([], 12, before=BEFORE, notes=("worn out",)))) == 8


SHOWS = ("Local Edge, tonight at seven", "Over The Edge, tonight at eight")


def test_a_station_show_is_only_plugged_when_one_is_coming() -> None:
    assert "promo" not in kinds_over([], 16)
    assert "promo" in kinds_over([], 16, shows=SHOWS)


def test_promos_take_the_coming_shows_in_turn() -> None:
    history = [Said(kind="story"), Said(kind="back_sell"), Said(kind="story")]
    first = plan([slot(0, shows=SHOWS)], history, PROFILE)[0]
    history += [Said(kind="promo"), Said(kind="story")]
    history += [Said(kind=kind) for kind in ("bring_in", "listener", "time_check", "own_life")]
    history += [Said(kind="story")]
    second = plan([slot(0, shows=SHOWS)], history, PROFILE)[0]
    assert (first.kind, first.show) == ("promo", SHOWS[0])
    assert (second.kind, second.show) == ("promo", SHOWS[1])
    assert first.as_request()["the_show"] == SHOWS[0]


def test_a_back_sell_needs_the_song_before_and_spins_need_notes() -> None:
    assert not {"back_sell", "spins"} & set(kinds_over([], 8))


def test_the_brief_carries_what_its_kind_needs() -> None:
    history = [Said(kind="story")]
    brief = plan([slot(0, before=BEFORE, notes=("worn out",))], history, PROFILE)[0]
    assert (brief.kind, brief.that_was, brief.log_notes) == ("back_sell", BEFORE, ())
    history += [Said(kind="back_sell"), Said(kind="story")]
    brief = plan([slot(0, before=BEFORE, notes=("worn out",))], history, PROFILE)[0]
    assert (brief.kind, brief.that_was, brief.log_notes) == ("spins", None, ("worn out",))


def test_a_short_kind_has_a_short_limit_and_a_story_gets_the_room() -> None:
    assert plan([slot(0, 90)], [], PROFILE)[0].max_words == 90
    assert plan([slot(0, 90)], [Said(kind="story")], PROFILE)[0].max_words == 30


def test_two_breaks_asked_for_together_still_differ() -> None:
    first, second = plan([slot(0), slot(2)], [], PROFILE).values()
    assert first.kind != second.kind
    assert (first.end_with, second.end_with) == ("Razor ninety-four seven", "Razor")
    assert (first.say_name, second.say_name) == (True, False)
    assert (first.say_slogan, second.say_slogan) == (False, True)


def test_the_frequency_comes_round_every_third_break() -> None:
    history: list[Said] = []
    ends = []
    for _ in range(7):
        brief = plan([slot(0)], history, PROFILE)[0]
        full = brief.end_with == PROFILE["full_name"]
        ends.append(full)
        history.append(Said(kind=brief.kind, full_name_at_end=full))
    assert ends == [True, False, False, True, False, False, True]


def test_what_was_just_said_is_rested() -> None:
    history = [Said(kind="story", used=frozenset({"man", "sunday morning"}))]
    brief = plan([slot(0)], history, PROFILE)[0]
    assert {"man", "sunday morning", "Brisket", "Packers", "Bears"} <= set(brief.leave_out)


def test_a_rest_ends_after_three_breaks() -> None:
    history = [Said(used=frozenset({"man"})), Said(), Said(), Said()]
    assert "man" not in plan([slot(0)], history, PROFILE)[0].leave_out


def test_own_life_is_only_ever_about_his_own_life() -> None:
    history = [Said(kind=kind) for kind in ("story", "bring_in", "listener", "time_check")]
    brief = plan([slot(0, 45)], history, PROFILE)[0]
    assert (brief.kind, brief.own_life) == ("own_life", "Brisket")
    assert "Brisket" not in brief.leave_out
    assert {"Packers", "Bears"} <= set(brief.leave_out)


def test_no_own_life_break_while_that_detail_rests() -> None:
    history = [Said(kind=kind) for kind in ("story", "bring_in", "listener")]
    history.append(Said(kind="time_check", used=frozenset({"Brisket"})))
    assert plan([slot(0, 45)], history, PROFILE)[0].kind != "own_life"


def test_what_a_line_used_is_read_back() -> None:
    line = (
        "[relaxed] Razor, The Cutting Edge of Rock... Jason Mills with ya on a Sunday morning, "
        "man. Brisket's up. Here's Jet, Cold Hard Bitch... on Razor ninety-four seven."
    )
    assert heard(line, "story", PROFILE) == Said(
        kind="story",
        full_name_at_end=True,
        gave_name=True,
        gave_slogan=True,
        used=frozenset({"Brisket", "man", "sunday morning"}),
        delivery="[relaxed]",
        start="the",
    )


def deliveries_over(count: int, **extra: object) -> list[tuple[str, str]]:
    """The kind and delivery tag of ``count`` breaks, one request at a time."""
    history: list[Said] = []
    chosen = []
    for _ in range(count):
        brief = plan([slot(0, **extra)], history, PROFILE)[0]
        assert brief.delivery
        chosen.append((brief.kind, brief.delivery.tag))
        history.append(Said(kind=brief.kind, delivery=brief.delivery.tag))
    return chosen


USUAL = "[relaxed, conversational]"


def test_the_usual_delivery_is_every_other_break_and_never_twice_running() -> None:
    tags = [tag for _, tag in deliveries_over(24, before=BEFORE)]
    assert tags[::2] == [USUAL] * 12
    assert all(a != b for a, b in zip(tags, tags[1:], strict=False))
    assert {"[excited]", "[warm]", "[amused]"} <= set(tags)


def test_excitement_is_rare() -> None:
    tags = [tag for _, tag in deliveries_over(60, before=BEFORE)]
    assert 0 < tags.count("[excited]") <= 10


def test_a_news_story_is_never_shouted_or_grinned_at() -> None:
    after_the_usual = [Said(kind="bring_in", delivery=USUAL)]
    brief = plan([slot(0)], after_the_usual, PROFILE)[0]
    assert (brief.kind, brief.delivery.tag if brief.delivery else None) == ("story", "[warm]")


def test_a_break_after_a_change_up_goes_back_to_the_usual() -> None:
    brief = plan([slot(0)], [Said(kind="story", delivery="[excited]")], PROFILE)[0]
    assert brief.delivery
    assert brief.delivery.tag == USUAL


def test_the_writer_is_told_how_to_hit_the_top_of_the_break() -> None:
    brief = plan([slot(0)], [], PROFILE)[0]
    assert brief.delivery
    assert brief.as_request()["delivery"] == {
        "tag": brief.delivery.tag,
        "how": brief.delivery.how,
    }


def test_two_breaks_asked_for_together_are_hit_differently() -> None:
    first, second = plan([slot(0), slot(2)], [], PROFILE).values()
    assert first.delivery != second.delivery


@pytest.mark.parametrize(
    ("line", "start"),
    [
        ("[excited] Razor! Here's Jet.", "heres"),
        ("Razor... [warm] you awake? Here's Jet.", "you"),
        ("Razor.", None),
    ],
)
def test_the_first_word_after_the_station_name_is_remembered(line: str, start: str | None) -> None:
    assert heard(line, "bring_in", PROFILE).start == start


def test_a_break_may_not_start_like_one_of_the_last_two() -> None:
    history = [Said(start="man"), Said(start="heres"), Said(start="you", full_name_at_end=True)]
    brief = plan([slot(0)], history, PROFILE)[0]
    assert brief.as_request()["do_not_start_with"] == ["heres", "you"]
    assert off_brief("Razor... here's Jet. On Razor.", brief)
    assert off_brief("Razor... man, it's cold. Jet. On Razor.", brief) == []


def late_slot(room: int = 90, late: int | None = 60) -> Slot:
    """A song with room for a break to lead in, and ``late`` words if it waited for the song."""
    return Slot(0, room, late_words=late)


def late_after(history: list[Said], **slot_args: int | None) -> float:
    return plan([late_slot(**slot_args)], history, PROFILE)[0].late_s


def test_the_second_break_waits_for_its_song_and_is_budgeted_for_the_room_left() -> None:
    brief = plan([late_slot(room=90, late=25)], [Said(kind="story")], PROFILE)[0]
    assert brief.late_s == LATE_S
    assert brief.max_words == 25  # leading in, the same break would have had 30


def test_the_music_rolls_first_on_every_break_but_the_first_of_the_day() -> None:
    slots = [Slot(n, 90, late_words=60) for n in range(6)]
    briefs = plan(slots, [], PROFILE)
    assert [brief.late_s for brief in briefs.values()] == [0.0, *[LATE_S] * 5]


def test_a_song_without_room_to_wait_leads_in_as_usual() -> None:
    assert late_after([Said()], late=None) == 0.0
    assert late_after([Said()], late=10) == 0.0
    assert plan([late_slot(room=90, late=10)], [Said(kind="story")], PROFILE)[0].max_words > 10


def test_a_due_story_is_not_traded_for_a_late_start() -> None:
    brief = plan([late_slot(room=90, late=30)], [Said(kind="bring_in")], PROFILE)[0]
    assert (brief.kind, brief.late_s) == ("story", 0.0)
    assert brief.max_words > 30


def test_leading_with_the_song_itself_is_not_a_rut() -> None:
    brief = plan([slot(0)], [Said(start="sevendust", full_name_at_end=True)], PROFILE)[0]
    line = "Razor... Sevendust, Enemy. On Razor."
    assert off_brief(line, brief, ("SEVENDUST", "Enemy")) == []
    assert off_brief(line, brief, ("JET", "Cold Hard Bitch"))


def test_a_line_must_end_the_way_the_brief_says() -> None:
    brief = plan([slot(0)], [Said(full_name_at_end=True)], PROFILE)[0]
    assert brief.end_with == "Razor"
    assert off_brief("Razor... here's Jet. On Razor.", brief) == []
    assert off_brief("Razor... here's Jet. Razor ninety-four seven.", brief)


def test_a_line_much_longer_than_the_brief_is_off_it() -> None:
    brief = plan([slot(0, 90)], [Said(kind="story", full_name_at_end=True)], PROFILE)[0]
    assert off_brief("um " * 33 + "Razor.", brief) == []
    assert off_brief("um " * 40 + "Razor.", brief)


ZERO = ("SMASHING PUMPKINS", "Zero")


@pytest.mark.parametrize(
    "middle",
    [
        "Smashing Pumpkins next... Zero.",
        "Up next, Smashing Pumpkins, Zero.",
        "Next up is the Smashing Pumpkins, Zero.",
        "Coming up, Smashing Pumpkins, Zero.",
        "Here is Smashing Pumpkins... Zero, up next.",
    ],
)
def test_the_song_being_talked_over_is_never_next(middle: str) -> None:
    brief = plan([slot(0)], [Said(full_name_at_end=True)], PROFILE)[0]
    assert off_brief(f"Razor... {middle} On Razor.", brief, ZERO)


@pytest.mark.parametrize(
    "middle",
    [
        "All Request is up next. Now, Smashing Pumpkins, Zero.",
        "The All Request Show's next. Smashing Pumpkins, Zero.",
        "Guess what's up next? Smashing Pumpkins... Zero.",
    ],
)
def test_next_may_still_be_about_something_else(middle: str) -> None:
    brief = plan([slot(0)], [Said(full_name_at_end=True)], PROFILE)[0]
    assert off_brief(f"Razor... {middle} On Razor.", brief, ZERO) == []


PICKY = {**PROFILE, "persona": {**PROFILE["persona"], "never_says": ["epic", "awesome"]}}  # type: ignore[dict-item]


@pytest.mark.parametrize("middle", ["Man, that was epic.", "AWESOME... here it is."])
def test_a_word_he_never_says_is_off_the_brief(middle: str) -> None:
    brief = plan([slot(0)], [Said(full_name_at_end=True)], PICKY)[0]
    [found] = off_brief(f"Razor... {middle} On Razor.", brief)
    assert "epic" in found or "awesome" in found


def test_only_the_whole_word_counts() -> None:
    brief = plan([slot(0)], [Said(full_name_at_end=True)], PICKY)[0]
    assert off_brief("Razor... right at the epicenter. On Razor.", brief) == []


def test_a_name_may_hold_a_word_he_never_says() -> None:
    history = [Said(kind="story", full_name_at_end=True)]
    brief = plan([slot(0, before=("Faith No More", "Epic"))], history, PICKY)[0]
    line = "Razor... That was Faith No More, Epic. Now the Awesome Snakes, Epic Fail. On Razor."
    assert brief.that_was
    assert off_brief(line, brief, ("THE AWESOME SNAKES", "Epic Fail")) == []


def test_a_show_name_may_hold_a_word_he_never_says() -> None:
    history = [Said(kind=kind, full_name_at_end=True) for kind in ("story", "back_sell", "story")]
    brief = plan([slot(0, shows=("Awesome Hour, tonight at nine",))], history, PICKY)[0]
    assert brief.show
    assert off_brief("Razor... Awesome Hour, tonight at nine. On Razor.", brief) == []


def test_a_title_that_comes_out_empty_is_not_looked_for() -> None:
    brief = plan([slot(0)], [Said(full_name_at_end=True)], PROFILE)[0]
    line = "Razor... Packers next week. Here's Three Days Grace. On Razor."
    assert off_brief(line, brief, ("THREE DAYS GRACE", "")) == []
