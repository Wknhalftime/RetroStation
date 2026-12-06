"""What the DJ may say about a song from the station's own log."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from log_facts import Coverage, Spins, describe, shows_ahead, summarise

NOW = datetime(2004, 12, 5, 10, 29)  # a Sunday
FULL = Coverage(first_day=date(2001, 8, 1), days_logged_of_last_60=60)


def ago(**delta: int) -> datetime:
    return NOW - timedelta(**delta)


def every(hours: int, count: int) -> list[datetime]:
    return [ago(hours=hours * n) for n in range(1, count + 1)]


def notes(played: list[datetime], log: Coverage = FULL) -> str:
    return " | ".join(describe(summarise(played, NOW), NOW, log))


def test_nothing_at_or_after_the_moment_on_air_counts() -> None:
    later = [NOW, NOW + timedelta(minutes=1), NOW + timedelta(days=1)]
    assert summarise(later, NOW) == Spins(week=0, today=0, first=None, last=None)


def test_plays_are_counted_for_the_week_and_since_midnight() -> None:
    played = [ago(hours=2), ago(hours=12), ago(days=6), ago(days=8)]
    assert summarise(played, NOW) == Spins(week=3, today=1, first=ago(days=8), last=ago(hours=2))


def test_the_same_play_logged_twice_counts_once() -> None:
    assert summarise([ago(hours=2), ago(hours=2)], NOW).week == 1


def test_a_song_played_all_week_long_is_described_as_worn_out() -> None:
    assert "several times a day" in notes(every(hours=3, count=47))


def test_a_song_in_heavy_rotation() -> None:
    assert "heavy rotation" in notes(every(hours=7, count=22))


def test_several_plays_since_midnight() -> None:
    assert "since midnight" in notes(every(hours=3, count=3))


def test_a_new_song() -> None:
    assert "new here" in notes([ago(days=12), ago(days=2)])


def test_no_song_is_called_new_near_the_start_of_the_log() -> None:
    young = Coverage(first_day=ago(days=30).date(), days_logged_of_last_60=30)
    assert "new here" not in notes([ago(days=12)], young)


def test_back_after_more_than_a_month() -> None:
    assert "over a month" in notes([ago(days=400), ago(days=45)])


def test_a_gappy_log_claims_no_absence_and_no_newness() -> None:
    gappy = Coverage(first_day=date(2001, 8, 1), days_logged_of_last_60=20)
    assert notes([ago(days=400), ago(days=45)], gappy) == ""
    assert notes([ago(days=12)], gappy) == ""


def test_a_long_running_song_in_light_rotation_is_not_news() -> None:
    # most of a rock playlist is that, so saying it would be filler
    assert notes([ago(days=1000), ago(days=3)]) == ""


def test_a_song_never_played_here_claims_nothing() -> None:
    assert notes([]) == ""


def test_notes_never_carry_a_figure() -> None:
    for played in (every(hours=3, count=47), every(hours=7, count=22), [ago(days=12)]):
        assert not re.search(r"\d", notes(played))


def aired(title: str, *days: str, at: str = "19:02") -> list[tuple[str, datetime]]:
    return [(title, datetime.fromisoformat(f"{day} {at}")) for day in days]


def test_a_weekly_show_is_named_with_when_it_is_next_on() -> None:
    log = aired("Local Edge", "2004-11-21", "2004-11-28")
    assert shows_ahead(log, NOW) == ("Local Edge, tonight at seven",)


def test_one_airing_is_not_a_show_to_promise() -> None:
    twice_that_night = aired("Metal Show", "2004-11-28") + aired("Metal Show", "2004-11-28")
    assert shows_ahead(twice_that_night, NOW) == ()


def test_a_show_that_has_stopped_is_not_promised() -> None:
    assert shows_ahead(aired("Metal Show", "2004-10-17", "2004-10-24"), NOW) == ()


def test_nothing_logged_after_this_moment_is_known() -> None:
    assert shows_ahead(aired("Local Edge", "2004-12-05", "2004-12-12"), NOW) == ()


def test_the_soonest_comes_first_and_half_past_is_said() -> None:
    log = aired("Rockline", "2004-11-22", "2004-11-29", at="22:30")
    log += aired("Over The Edge", "2004-11-21", "2004-11-28", at="19:56")
    assert shows_ahead(log, NOW) == (
        "Over The Edge, tonight at eight",
        "Rockline, tomorrow night at half past ten",
    )


def test_a_show_days_away_is_left_for_later() -> None:
    assert shows_ahead(aired("Local Edge", "2004-11-24", "2004-12-01"), NOW) == ()


def test_the_public_affairs_slot_is_not_plugged() -> None:
    log = aired("Public Affairs Program", "2004-11-21", "2004-11-28", at="17:00")
    assert shows_ahead(log, NOW) == ()
