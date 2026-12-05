"""What the DJ may say about a song from the station's own log."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from log_facts import Coverage, Spins, describe, summarise

NOW = datetime(2004, 12, 5, 10, 29)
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
