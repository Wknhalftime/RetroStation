"""Reading MusicBrainz's Retry-After, and reporting what was heard (AUD-R105).

Lance, 2026-12-07: "if it says wait a day or 30 seconds or whatever, I want to obey that."

- ``until_of(value, now)`` reads the header as RFC 9110 has it: a delay in whole seconds, counted
  from *now* (when the answer came back), or an HTTP date (IMF-fixdate, RFC 850 or asctime; a
  date with no zone is read as UTC). The time is rounded up to the whole second, with no ceiling.
- **The calendar's end:** a time past it, a huge delay or a date whose offset carries it over,
  is still a time MusicBrainz asked for, so it is held at the calendar's last second,
  ``LAST_SECOND`` (9999-12-31 23:59:59 UTC). The arithmetic is done in whole seconds since
  1970, so no ``OverflowError`` can come out of the parser, and a delay of any length is read
  without ``int()``'s digit limit.
- Anything else (words, a negative or fractional number, a unit, an empty value, an impossible
  date) is unreadable: ``None``, and the caller records no hold.
- ``LOGGED_RETRY_AFTER`` is the observer the client reports to unless given another.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_tz
from typing import Protocol

import structlog

logger = structlog.get_logger()

LAST_SECOND = datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SECOND = timedelta(seconds=1)
_MICROSECOND = timedelta(microseconds=1)
_FIRST_S = (datetime(1, 1, 1, tzinfo=UTC) - _EPOCH) // _SECOND
_LAST_S = (LAST_SECOND - _EPOCH) // _SECOND
_DELAY = re.compile(r"[0-9]+")
# 10**12 s is over 31,000 years, past the calendar's end from any day in it: a delay with more
# digits is held at its end without being converted (int() refuses past 4,300 digits).
_DELAY_DIGITS = 12


def until_of(value: str, now: datetime) -> datetime | None:
    """The time a Retry-After *value* asks us to wait until, in UTC, rounded up to the whole
    second; ``None`` when it can't be read."""
    text = value.strip()
    if _DELAY.fullmatch(text):
        digits = text.lstrip("0") or "0"
        if len(digits) > _DELAY_DIGITS:
            return LAST_SECOND
        return rounded_up(now, after_s=int(digits))
    return _http_date(text)


def rounded_up(moment: datetime, *, after_s: int = 0) -> datetime:
    """*moment* plus *after_s* seconds, in UTC, rounded up to the whole second and held within
    the calendar: past its end, its last second."""
    micros = (moment - _EPOCH) // _MICROSECOND + after_s * 1_000_000
    return _at(-(-micros // 1_000_000))


def calendar_time(
    year: int, month: int, day: int, hour: int, minute: int, second: int
) -> datetime | None:
    """The UTC time the fields name, ``None`` unless each is in its range (a year past the
    calendar's, which only a garbled date names, is held at its last second)."""
    in_range = (
        year >= 1
        and 1 <= month <= 12
        and 1 <= day <= calendar.monthrange(year, month)[1]
        and 0 <= hour <= 23
        and 0 <= minute <= 59
        and 0 <= second <= 59
    )
    if not in_range:
        return None
    if year > LAST_SECOND.year:
        return LAST_SECOND
    return datetime(year, month, day, hour, minute, second, tzinfo=UTC)


def _http_date(text: str) -> datetime | None:
    """An HTTP date's time in UTC: its offset taken off, a leap second read as the next."""
    parts = parsedate_tz(text)
    if parts is None:
        return None
    year, month, day, hour, minute, second = parts[:6]
    leap = 1 if second == 60 else 0
    local = calendar_time(year, month, day, hour, minute, second - leap)
    if local is None:
        return None
    offset = parts[9] or 0  # None: no zone, read as UTC
    return rounded_up(local, after_s=leap - offset)


def _at(seconds: int) -> datetime:
    """The UTC time *seconds* after 1970, held within the calendar."""
    return _EPOCH + timedelta(seconds=min(max(seconds, _FIRST_S), _LAST_S))


@dataclass(frozen=True)
class RetryAfterHeard:
    """One Retry-After heard: the answer's status, the header's value, the time it asks for
    (``None``: unreadable), and the hold in force after it (``None``: none)."""

    status: int
    value: str
    asked: datetime | None
    held_until: datetime | None


class RetryAfterObserver(Protocol):
    """Told of each Retry-After the client hears (AUD-R105)."""

    def heard(self, event: RetryAfterHeard) -> None: ...


class _LoggedRetryAfter:
    """One log line per Retry-After heard."""

    def heard(self, event: RetryAfterHeard) -> None:
        if event.asked is None:
            logger.warning("mb_retry_after_unreadable", status=event.status, value=event.value)
            return
        logger.info(
            "mb_retry_after",
            status=event.status,
            value=event.value,
            asked=event.asked.isoformat(),
            held_until=None if event.held_until is None else event.held_until.isoformat(),
        )


LOGGED_RETRY_AFTER: RetryAfterObserver = _LoggedRetryAfter()
