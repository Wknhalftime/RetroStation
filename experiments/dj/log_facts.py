r"""What the station's own log says about a song, as of the moment it goes on air.

Read-only. Only plays before that moment are counted, so the DJ never knows what comes later.
Notes are in words, never figures. A lookup that fails means no notes, never no break.
"Same song" means the same broadcast artist and the title without a trailing "(...)".
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import psycopg

from backend.config import Settings

WORN_OUT_A_WEEK = 35
HEAVY_A_WEEK = 20
SEVERAL_TODAY = 3
NEW_FOR_DAYS = 21
AWAY_FOR_DAYS = 30
SOLID_DAYS_OF_60 = 54
"""Fewer logged days than this in the last sixty and the log is too gappy to say "new" or
"not for a while"."""
SHOW_WEEKS = 5
"""A show counts as running if it aired in its slot twice in this many weeks."""
_HOURS = [
    "twelve",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
]

_PLAYS = r"""
with me as (
    select t.broadcast_artist_id as artist,
           lower(regexp_replace(t.original_title, '\s*\([^)]*\)\s*$', '')) as base
    from play_events pe
    join track_identities t on t.id = pe.identity_id
    where pe.id = %(event)s
)
select pe.played_at at time zone 'UTC'
from me
join track_identities t on t.broadcast_artist_id = me.artist
    and lower(regexp_replace(t.original_title, '\s*\([^)]*\)\s*$', '')) = me.base
join play_events pe on pe.identity_id = t.id
join playlists pl on pl.id = pe.playlist_id
where pl.station_id = %(station)s
"""

_SHOWS = """
select t.original_title, pe.played_at at time zone 'UTC'
from play_events pe
join playlists pl on pl.id = pe.playlist_id
join track_identities t on t.id = pe.identity_id
join broadcast_artists a on a.id = t.broadcast_artist_id
where pl.station_id = %(station)s
  and a.original_name = 'SPECIAL PROGRAMMING'
  and (pe.played_at at time zone 'UTC') >= %(since)s
  and (pe.played_at at time zone 'UTC') < %(now)s
"""

_FIRST_DAY = """
select min((pe.played_at at time zone 'UTC')::date)
from play_events pe
join playlists pl on pl.id = pe.playlist_id
where pl.station_id = %(station)s
"""

_DAYS_LOGGED = """
select count(distinct (pe.played_at at time zone 'UTC')::date)
from play_events pe
join playlists pl on pl.id = pe.playlist_id
where pl.station_id = %(station)s
  and (pe.played_at at time zone 'UTC')::date >= %(day)s::date - 60
  and (pe.played_at at time zone 'UTC')::date < %(day)s::date
"""


@dataclass(frozen=True)
class Spins:
    """One song's plays on one station before a moment."""

    week: int
    today: int
    first: datetime | None
    last: datetime | None


@dataclass(frozen=True)
class Coverage:
    """How much of the station's history the log holds."""

    first_day: date
    days_logged_of_last_60: int


def summarise(played: Iterable[datetime], now: datetime) -> Spins:
    before = sorted({at for at in played if at < now})
    if not before:
        return Spins(week=0, today=0, first=None, last=None)
    week_ago = now - timedelta(days=7)
    midnight = datetime.combine(now.date(), time.min)
    return Spins(
        week=sum(at >= week_ago for at in before),
        today=sum(at >= midnight for at in before),
        first=before[0],
        last=before[-1],
    )


def describe(spins: Spins, now: datetime, log: Coverage) -> tuple[str, ...]:
    """What is worth saying about the song, if anything."""
    if spins.first is None or spins.last is None:
        return ()  # could be another spelling, so "never played" is not claimed
    solid = log.days_logged_of_last_60 >= SOLID_DAYS_OF_60
    notes = []
    if spins.week >= WORN_OUT_A_WEEK:
        notes.append("this station has been wearing it out: several times a day all week")
    elif spins.week >= HEAVY_A_WEEK:
        notes.append("in heavy rotation here this week")
    if spins.today >= SEVERAL_TODAY:
        notes.append("already played several times here since midnight")
    after_start = (spins.first.date() - log.first_day).days >= 60  # not where the log begins
    if solid and after_start and (now - spins.first).days <= NEW_FOR_DAYS:
        notes.append("new here: this station only started playing it in the last few weeks")
    if solid and (now - spins.last).days >= AWAY_FOR_DAYS:
        notes.append("back after a while: this station had not played it for over a month")
    return tuple(notes)


def shows_ahead(aired: Iterable[tuple[str, datetime]], now: datetime) -> tuple[str, ...]:
    """The station's shows due today or tomorrow, soonest first, as said on air.

    Worked out only from airings before ``now``: the weekly slots the station already knew.
    """
    slots: dict[tuple[str, int, time], set[date]] = defaultdict(set)
    since = now - timedelta(weeks=SHOW_WEEKS)
    for title, at in aired:
        if since <= at < now and "public affairs" not in title.lower():
            start = _half_hour(at)
            slots[title, start.weekday(), start.time()].add(start.date())
    due: dict[str, datetime] = {}
    for (title, weekday, at_time), dates in slots.items():
        for days in (0, 1):
            start = datetime.combine(now.date() + timedelta(days=days), at_time)
            if len(dates) > 1 and start.weekday() == weekday and start > now:
                due[title] = min(start, due.get(title, start))
    soonest = sorted(due.items(), key=lambda item: item[1])
    return tuple(f"{title}, {_when(start, now)}" for title, start in soonest)


def _half_hour(at: datetime) -> datetime:
    """The nearest half hour: a show logged at 19:56 starts at eight."""
    minutes = round((at.hour * 60 + at.minute) / 30) * 30
    return datetime.combine(at.date(), time.min) + timedelta(minutes=minutes)


def _when(start: datetime, now: datetime) -> str:
    part = "morning" if start.hour < 12 else "afternoon" if start.hour < 18 else "night"
    if start.date() != now.date():
        day = f"tomorrow {part}"
    else:
        day = "tonight" if part == "night" else f"this {part}"
    hour = _HOURS[start.hour % 12]
    return f"{day} at {'half past ' if start.minute else ''}{hour}"


def notes_for(station_id: str, songs: Mapping[str, datetime]) -> dict[str, tuple[str, ...]]:
    """Notes by event id for songs going on air at the given station times."""
    return _from_log(songs, lambda conn, event, now: _notes(conn, station_id, event, now))


def shows_for(station_id: str, songs: Mapping[str, datetime]) -> dict[str, tuple[str, ...]]:
    """The shows worth plugging by event id, at the time each song goes on air."""
    return _from_log(songs, lambda conn, _, now: _shows(conn, station_id, now))


def _shows(conn: psycopg.Connection, station_id: str, now: datetime) -> tuple[str, ...]:
    since = now - timedelta(weeks=SHOW_WEEKS)
    values = {"station": station_id, "since": since, "now": now}
    return shows_ahead([(row[0], row[1]) for row in conn.execute(_SHOWS, values)], now)


def _from_log(
    songs: Mapping[str, datetime],
    look: Callable[[psycopg.Connection, str, datetime], tuple[str, ...]],
) -> dict[str, tuple[str, ...]]:
    if not songs:
        return {}
    url = Settings().database_url.replace("postgresql+psycopg", "postgresql")
    try:
        with psycopg.connect(url, connect_timeout=5, options="-c statement_timeout=15000") as conn:
            conn.read_only = True
            return {event_id: look(conn, event_id, now) for event_id, now in songs.items()}
    except psycopg.Error as failed:
        print(f"nothing from the log: {type(failed).__name__}")
        return {}


def _notes(
    conn: psycopg.Connection, station_id: str, event_id: str, now: datetime
) -> tuple[str, ...]:
    values = {"station": station_id, "event": event_id, "day": now.date()}
    played = [row[0] for row in conn.execute(_PLAYS, values)]
    first_day = conn.execute(_FIRST_DAY, values).fetchone()
    logged = conn.execute(_DAYS_LOGGED, values).fetchone()
    if first_day is None or first_day[0] is None or logged is None:
        return ()
    return describe(summarise(played, now), now, Coverage(first_day[0], logged[0]))
