"""A DJ's own life by date: what is true on the day being replayed, and nothing after it.

Usage: python life.py YYYY-MM-DD [PERSONA]   shows the DJ's life as it stands that morning.

The life is personas/<persona>_life.md. Only what had happened before the day is ever given out;
ages and "how long ago" are worked out here, never written into the file.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

LATELY_DAYS = 21
FRESH_DAYS = 2  # this recent, it is what is on his mind first

_BORN = re.compile(r"Born(?: (?P<name>\w+))?: (?P<on>\d{4}-\d{2}-\d{2})")
_CHAPTER = re.compile(
    r"- (?P<start>\d{4}-\d{2}-\d{2}) (?:on|to (?P<until>\d{4}-\d{2}-\d{2}))"
    r"(?: \[(?P<name>\w+)\])?: (?P<text>.+)"
)
_DAY = re.compile(r"- (?P<on>\d{4}-\d{2}-\d{2})(?P<big> big)?: (?P<text>.+)")


@dataclass(frozen=True)
class Chapter:
    """Something true over a stretch; ``name`` when it is about somebody in his life."""

    start: date
    until: date | None
    name: str | None
    text: str


@dataclass(frozen=True)
class Day:
    """Something that happened; a ``big`` one is still remembered years on."""

    on: date
    big: bool
    text: str


@dataclass(frozen=True)
class Life:
    born: date
    births: Mapping[str, date]
    chapters: tuple[Chapter, ...]
    days: tuple[Day, ...]


def read_life(path: Path) -> Life:
    """Read a life file; a line that looks like an entry and cannot be read is an error."""
    born: date | None = None
    births: dict[str, date] = {}
    chapters: list[Chapter] = []
    days: list[Day] = []
    for number, line in enumerate(path.read_text("utf-8").splitlines(), start=1):
        if not line.startswith(("-", "Born")):
            continue  # headings and notes
        try:
            if found := _BORN.fullmatch(line):
                if found["name"]:
                    births[found["name"]] = date.fromisoformat(found["on"])
                else:
                    born = date.fromisoformat(found["on"])
            elif found := _CHAPTER.fullmatch(line):
                until = date.fromisoformat(found["until"]) if found["until"] else None
                start = date.fromisoformat(found["start"])
                chapters.append(Chapter(start, until, found["name"], found["text"]))
            elif found := _DAY.fullmatch(line):
                on = date.fromisoformat(found["on"])
                days.append(Day(on, bool(found["big"]), found["text"]))
            else:
                raise ValueError("not a birthday, a chapter or a day")
        except ValueError as bad:
            raise ValueError(f"{path.name} line {number}: {bad}: {line!r}") from bad
    if born is None:
        raise ValueError(f"{path.name}: no 'Born: YYYY-MM-DD' line")
    return Life(born, births, tuple(chapters), tuple(sorted(days, key=lambda d: d.on)))


def age_on(born: date, day: date) -> int:
    return day.year - born.year - ((day.month, day.day) < (born.month, born.day))


def _current(life: Life, day: date) -> list[Chapter]:
    """Chapters begun before ``day`` and not yet over: the day itself has not happened."""
    return [c for c in life.chapters if c.start < day and (c.until is None or day <= c.until)]


def now(life: Life, day: date) -> list[str]:
    """How things stand for him that morning."""
    stands = []
    for chapter in _current(life, day):
        born = life.births.get(chapter.name or "")
        aged = f" (age {age_on(born, day)})" if born else ""
        stands.append(chapter.text + aged)
    return stands


def names_now(life: Life, day: date) -> list[str]:
    return list(dict.fromkeys(c.name for c in _current(life, day) if c.name))


def big_days(life: Life, day: date) -> list[str]:
    return [f"{d.on:%B %Y}: {d.text}" for d in life.days if d.big and d.on < day]


def past(life: Life, day: date) -> list[str]:
    """Every day behind him, with its date."""
    return [f"{d.on.isoformat()}: {d.text}" for d in life.days if d.on < day]


def _how_long_ago(days: int) -> str:
    if days == 1:
        return "yesterday"
    if days < 7:
        return "a few days ago"
    return "last week" if days < 14 else "a couple of weeks ago"


def lately(life: Life, day: date) -> list[str]:
    """What happened in the last few weeks, each saying how long ago: fresh ones first.

    Every replayed day starts its breaks afresh, so the older ones are turned round by
    the date; otherwise one of them would be told first for three weeks running.
    """
    recent = [d for d in reversed(life.days) if 0 < (day - d.on).days <= LATELY_DAYS]
    fresh = [d for d in recent if (day - d.on).days <= FRESH_DAYS]
    older = recent[len(fresh) :]
    turn = day.toordinal() % len(older) if older else 0
    told = [*fresh, *older[turn:], *older[:turn]]
    return [f"{_how_long_ago((day - d.on).days)}: {d.text}" for d in told]


def living(persona: Mapping[str, Any], life: Life, day: date) -> dict[str, Any]:
    """The persona as that day finds him, for the writer to read."""
    names = names_now(life, day)
    others: Sequence[str] = persona.get("details", [])
    return {
        **persona,
        "age": age_on(life.born, day),
        "your_life_now": now(life, day),
        "big_days_behind_you": big_days(life, day),
        "details": [*names, *(detail for detail in others if detail not in names)],
    }


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    day = date.fromisoformat(sys.argv[1])
    persona = sys.argv[2] if len(sys.argv) > 2 else "jason_mills"
    life = read_life(Path(__file__).parent / "personas" / f"{persona}_life.md")
    print(f"{persona} on the morning of {day:%A %d %B %Y}, age {age_on(life.born, day)}")
    for title, lines in (
        ("Behind him", past(life, day)),
        ("Where things stand", now(life, day)),
        (f"Lately (what he can hint at, last {LATELY_DAYS} days)", lately(life, day)),
    ):
        print(f"\n{title}:")
        print("\n".join(f"  {line}" for line in lines) or "  nothing written")


if __name__ == "__main__":
    main()
