"""What each break should be, chosen by the program: songs, kind, sign-off and what to rest.

Everything is worked out from the breaks already saved, so the same day picks the same way.
The writer gets the result as a brief for each song and only has to say it well.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

MIN_ROOM = 15
"""Fewer words than this before the singing and a song gets no break."""
SLACK = 5
"""Words over a brief's limit that are let through."""
STORY_AFTER = 1  # other breaks between two bits of news: at most every other break
NEWS = ("story", "odd_news")  # these take turns, and are the only ones that search
FULL_AFTER = 2  # breaks ending on the bare station name before the frequency comes round
NAME_AFTER = 4  # breaks before he says who he is again
SLOGAN_AFTER = 3
REST_FOR = 3  # breaks a persona detail, tic or time of day stays out after use
START_REST = 2  # breaks before the same word may follow the station name again
LATE_S = 2.5
"""How far into its song a break starts when it waits for the song to hit."""
LATE_AFTER = 2  # breaks that lead in between two that wait for their song

# An own-life break about somebody, when the life by date has nothing recent to hand it.
STANDING = (
    "As for this one, nothing new has happened. If how things stand is a real way into the "
    "listener's day or this song, use it that way; if not, leave your life out and just bring "
    "the song in."
)

_DAY_PART = re.compile(
    r"\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|this)"
    r" (?:morning|afternoon|evening)\b"
)
# A full stop, "?" or "!" ends a sentence; "..." is only a pause.
_SENTENCE_END = re.compile(r"(?<!\.)[.!?](?=\s|$)")


@dataclass(frozen=True)
class Delivery:
    """How the top of a break is hit: the voice's delivery tag and what he means by it."""

    tag: str
    how: str


DELIVERIES = (
    Delivery("[relaxed, conversational]", "Easy and unhurried, your usual."),
    Delivery("[amused]", "A grin in it, as if something just struck you funny."),
    Delivery("[warm]", "Close and friendly, to the one person listening."),
    Delivery("[excited]", "Hit the station name hard, like the song got you out of your chair."),
)
# The usual comes every other break, the others take the breaks between. A story's news may be
# heavy, so it is never grinned at or shouted.
NOT_FOR_NEWS = ("[amused]", "[excited]")


@dataclass(frozen=True)
class Kind:
    name: str
    what: str
    words: int | None  # None: as many as fit
    needs_room: int


KINDS = (
    Kind(
        "story",
        "News or talk that was new that day: one detail, how it felt, then a segue into the song.",
        None,
        50,
    ),
    Kind(
        "odd_news",
        "Something small and strange that really happened that day or just before: tell it "
        "like you can hardly believe it, then bring in the song.",
        None,
        50,
    ),
    Kind("back_sell", "Say what that was, one feeling about it, then bring in this one.", 35, 15),
    Kind(
        "promo",
        "Plug the station show you are given: when it is on and why to stick around, then "
        "the song.",
        40,
        25,
    ),
    Kind(
        "spins",
        "React to what the station log says about this song, as your own memory of the week.",
        35,
        15,
    ),
    Kind("bring_in", "Just bring the song in with one feeling. No back-sell, no news.", 30, 15),
    Kind("listener", "A made-up caller from a nearby town, with some wit, then the song.", 55, 40),
    Kind(
        "own_life",
        "Something from your own life, only as a way to get at the listener's day or this song: "
        "that is the point, so say the connection. Then the song.",
        45,
        25,
    ),
    Kind("time_check", "The time, loosely, how this part of the day feels, then the song.", 30, 15),
)


@dataclass(frozen=True)
class Slot:
    """A song a break could go before."""

    index: int
    room_words: int | None  # words that fit before the singing; None: cannot be talked before
    before: tuple[str, str] | None = None  # artist and title heard just before it
    notes: tuple[str, ...] = ()  # what the station log says about it
    shows: tuple[str, ...] = ()  # the station's shows due soon, as said on air
    moments: tuple[str, ...] = ()  # what happened in the DJ's life lately, newest first
    late_words: int | None = None  # words that fit if the break waits ``LATE_S`` for the song


@dataclass(frozen=True)
class Said:
    """What one break already used."""

    kind: str | None = None
    full_name_at_end: bool = False
    gave_name: bool = False
    gave_slogan: bool = False
    used: frozenset[str] = frozenset()
    delivery: str | None = None  # the tag the line opened with
    start: str | None = None  # the first word after the station name
    late: bool = False  # it waited for its song to start


@dataclass(frozen=True)
class Brief:
    index: int
    kind: str
    what: str
    max_words: int
    end_with: str
    say_name: bool
    say_slogan: bool
    that_was: tuple[str, str] | None = None
    own_life: str | None = None
    log_notes: tuple[str, ...] = ()
    show: str | None = None
    leave_out: tuple[str, ...] = ()
    never_says: tuple[str, ...] = ()  # the writer reads these in the persona; here to check
    delivery: Delivery | None = None
    taken_starts: tuple[str, ...] = ()  # words that followed the station name just lately
    station: str = ""
    late_s: float = 0.0  # how far into its song it starts; 0 leads the song in

    def as_request(self) -> dict[str, Any]:
        """The brief as the writer reads it."""
        asked: dict[str, Any] = {
            "kind": self.kind,
            "what": self.what,
            "max_words": self.max_words,
            "end_with": self.end_with,
            "say_your_name": self.say_name,
            "say_the_slogan": self.say_slogan,
        }
        if self.delivery:
            asked["delivery"] = {"tag": self.delivery.tag, "how": self.delivery.how}
        if self.taken_starts:
            asked["do_not_start_with"] = list(self.taken_starts)
        if self.that_was:
            asked["that_was"] = {"artist": self.that_was[0], "title": self.that_was[1]}
        if self.own_life:
            asked["your_own_life"] = self.own_life
        if self.show:
            asked["the_show"] = self.show
        if self.log_notes:
            asked["from_the_station_log"] = list(self.log_notes)
        if self.leave_out:
            asked["leave_out"] = list(self.leave_out)
        return asked


def plain(text: str) -> str:
    """Words only, lower case, without delivery tags."""
    text = re.sub(r"\[[^\]]*\]", "", text).lower().replace("'", "")
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", text).split())


def pick_songs(slots: Sequence[Slot], gap: int, count: int) -> list[Slot]:
    """Up to ``count`` songs with room to talk, at least ``gap`` songs apart."""
    picked: list[Slot] = []
    last: int | None = None
    for position, slot in enumerate(slots):
        if len(picked) == count:
            break
        if slot.room_words is None or slot.room_words < MIN_ROOM:
            continue
        if last is not None and position - last <= gap:
            continue
        picked.append(slot)
        last = position
    return picked


def heard(line: str, kind: str | None, profile: Mapping[str, Any], late: bool = False) -> Said:
    """What a saved line used, read back from its words; ``late`` is how it was placed."""
    text = plain(line)
    words = set(text.split())
    persona = profile["persona"]
    used = {
        item
        for item in [*persona.get("details", []), *persona.get("tics", [])]
        if words & {item.lower(), f"{item.lower()}s"}
    }
    used.update(_DAY_PART.findall(text))
    slogan = plain(profile.get("slogan") or "")
    tag = re.match(r"\s*(\[[^\]]*\])", line)
    return Said(
        kind=kind,
        full_name_at_end=text.endswith(plain(profile["full_name"])),
        gave_name=persona["name"].split()[0].lower() in words,
        gave_slogan=bool(slogan) and slogan in text,
        used=frozenset(used),
        delivery=tag[1] if tag else None,
        start=_start(line, profile["name"]),
        late=late,
    )


def _start(line: str, station: str) -> str | None:
    """The first word he says after the station name."""
    words = plain(line).removeprefix(plain(station)).split()
    return words[0] if words else None


def plan(
    slots: Sequence[Slot], history: Sequence[Said], profile: Mapping[str, Any]
) -> dict[int, Brief]:
    """A brief for each slot, each one chosen as if the ones before it had aired."""
    so_far = list(history)
    briefs = {}
    for slot in slots:
        brief = _brief(slot, so_far, profile)
        briefs[slot.index] = brief
        so_far.append(
            Said(
                kind=brief.kind,
                full_name_at_end=brief.end_with == profile["full_name"],
                gave_name=brief.say_name,
                gave_slogan=brief.say_slogan,
                used=_named(brief.own_life, profile["persona"].get("details", [])),
                delivery=brief.delivery.tag if brief.delivery else None,
                late=brief.late_s > 0,
            )
        )
    return briefs


def off_brief(line: str, brief: Brief, names: Sequence[str] = ()) -> list[str]:
    """Where a line misses what code can judge exactly: its ending, length, words and "next".

    ``names`` are the artist and title of the song being talked over.
    """
    text = plain(line)
    found = []
    if said := _never_said(text, brief, names):
        found.append(f"uses words he never says: {', '.join(said)}")
    if _said_as_later(line, names):
        found.append("calls this song next: it is already playing, so it is now")
    start = _start(line, brief.station)
    leading_with_the_song = start in {word for name in names for word in plain(name).split()[:1]}
    if start in brief.taken_starts and not leading_with_the_song:
        found.append(f"starts like a recent break: {start!r} right after the station name")
    if not text.endswith(plain(brief.end_with)):
        found.append(f"does not end with {brief.end_with!r}")
    if (count := len(text.split())) > brief.max_words + SLACK:
        found.append(f"longer than the brief: {count} words for {brief.max_words}")
    return found


def _never_said(text: str, brief: Brief, names: Sequence[str]) -> list[str]:
    """The brief's ``never_says`` words used outside an artist, title or show name."""
    given = [plain(name).removeprefix("the ") for name in [*names, *(brief.that_was or ())]]
    given.append(plain(brief.show or ""))
    for name in sorted(filter(None, given), key=len, reverse=True):  # longest first
        text = re.sub(rf"\b{name}\b", " ", text)
    return [word for word in brief.never_says if re.search(rf"\b{plain(word)}\b", text)]


def _said_as_later(line: str, names: Sequence[str]) -> bool:
    """Whether a sentence of ``line`` speaks of one of ``names`` as still to come."""
    sentences = [plain(part) for part in _SENTENCE_END.split(line.replace("…", "..."))]
    for name in names:
        bare = plain(name).removeprefix("the ")
        if not bare:
            continue
        said = f"(?:the )?{re.escape(bare)}"
        before = rf"\b(?:next up|next|coming up)(?: is| its| heres)? {said}\b"
        after = rf"\b{said}(?: is| its)?(?: coming up| up)? next\b|\b{said} coming up\b"
        if any(re.search(f"{before}|{after}", sentence) for sentence in sentences):
            return True
    return False


def _waits_for_song(slot: Slot, kind: Kind, history: Sequence[Said]) -> bool:
    """Whether this break starts after its song has hit: when its kind still fits the room left
    and none waited just now. A turn that does not suit passes on to the next break."""
    return (
        bool(history)
        and (slot.late_words or 0) >= max(MIN_ROOM, kind.needs_room)
        and not any(said.late for said in history[-LATE_AFTER:])
    )


def _brief(slot: Slot, history: Sequence[Said], profile: Mapping[str, Any]) -> Brief:
    assert slot.room_words is not None
    persona = profile["persona"]
    details = list(persona.get("details", []))
    # Only what is part of his own life can be a moment from it; a team he follows is not.
    own = " ".join([persona.get("own_life", ""), *persona.get("your_life_now", [])]).lower()
    mine = [d for d in details if d.lower() in own]
    recent = frozenset[str]().union(*(said.used for said in history[-REST_FOR:]))
    # Something that just happened comes first, a new one each time; then somebody in his life.
    told = sum(said.kind == "own_life" for said in history)
    moment = slot.moments[told] if told < len(slot.moments) else None
    life = moment or _own_life(mine, recent, history)
    kind = _kind(slot, history, life)
    late = _waits_for_song(slot, kind, history)
    if late:  # the room it has is what is left once it has waited
        slot = replace(slot, room_words=slot.late_words)
    full = not any(said.full_name_at_end for said in history[-FULL_AFTER:])
    say_name = not any(said.gave_name for said in history[-NAME_AFTER:])
    say_slogan = (
        bool(profile.get("slogan"))
        and not say_name
        and not any(said.gave_slogan for said in history[-SLOGAN_AFTER:])
    )
    # Most breaks use no persona detail; a story may, if it has not just been used.
    rested = set(recent)
    if kind.name != "story":
        rested.update(details)
    own_life = life if kind.name == "own_life" else None
    rested -= _named(own_life, details)
    promos = sum(said.kind == "promo" for said in history)
    standing = kind.name == "own_life" and not moment and persona.get("your_life_now")
    return Brief(
        index=slot.index,
        kind=kind.name,
        what=STANDING if standing else kind.what,
        max_words=min(kind.words or slot.room_words, slot.room_words),
        show=slot.shows[promos % len(slot.shows)] if kind.name == "promo" else None,
        end_with=profile["full_name"] if full else profile["name"],
        say_name=say_name,
        say_slogan=say_slogan,
        that_was=slot.before if kind.name == "back_sell" else None,
        own_life=own_life,
        log_notes=slot.notes if kind.name == "spins" else (),
        leave_out=tuple(sorted(rested)),
        never_says=tuple(persona.get("never_says", [])),
        delivery=_delivery(kind, history),
        taken_starts=tuple(said.start for said in history[-START_REST:] if said.start),
        station=profile["name"],
        late_s=LATE_S if late else 0.0,
    )


def _delivery(kind: Kind, history: Sequence[Said]) -> Delivery:
    """The usual after any other, otherwise the one unused longest that suits this break."""
    usual, *others = DELIVERIES
    if not history or history[-1].delivery != usual.tag:
        return usual
    able = [d for d in others if not (kind.name == "story" and d.tag in NOT_FOR_NEWS)]
    return min(able, key=lambda d: _last(history, lambda said: said.delivery == d.tag))


def _named(text: str | None, details: Sequence[str]) -> frozenset[str]:
    """The details spoken of in ``text``."""
    return frozenset(d for d in details if text and re.search(rf"\b{re.escape(d)}\b", text))


def _own_life(
    details: Sequence[str], recent: frozenset[str], history: Sequence[Said]
) -> str | None:
    """The detail unused longest, or ``None`` if all were used lately."""
    free = [item for item in details if item not in recent]
    return min(free, key=lambda item: _last(history, lambda said: item in said.used), default=None)


def _kind(slot: Slot, history: Sequence[Said], life: str | None) -> Kind:
    """News when it is due, otherwise anything else; of those, the kind unused longest."""
    assert slot.room_words is not None
    missing = {
        "back_sell": slot.before is None,
        "spins": not slot.notes,
        "own_life": life is None,
        "promo": not slot.shows,
    }
    able = [
        kind
        for kind in KINDS
        if slot.room_words >= kind.needs_room and not missing.get(kind.name, False)
    ]
    news = [kind for kind in able if kind.name in NEWS]
    due = not any(said.kind in NEWS for said in history[-STORY_AFTER:])
    pool = news if news and due else [kind for kind in able if kind.name not in NEWS]
    return min(pool, key=lambda kind: _last(history, lambda said: said.kind == kind.name))


def _last(history: Sequence[Said], matches: Callable[[Said], bool]) -> int:
    """Where in ``history`` the last match is; -1 if there is none."""
    return next((n for n in range(len(history) - 1, -1, -1) if matches(history[n])), -1)
