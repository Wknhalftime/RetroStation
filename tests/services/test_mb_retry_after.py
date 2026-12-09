"""Reading MusicBrainz's Retry-After, and the default report of what was heard (AUD-R105).

Lance, 2026-12-07: "if it says wait a day or 30 seconds or whatever, I want to obey that."

- ``until_of(value, now)`` reads the header as RFC 9110 has it: a delay in whole seconds, or an
  HTTP date. A delay is counted from *now*, the time the answer came back. The time is rounded
  up to the whole second, so the time we show is never before the time MusicBrainz asked for. A
  date with no zone, as the old asctime form has none, is read as UTC (HTTP dates are GMT). There
  is no ceiling: a day, two days or a year is what it says.
- A delay past the calendar's end is still a delay (all digits, as RFC 9110 has it, just a huge
  one): it holds until the calendar's last second, 9999-12-31 23:59:59 UTC, and so does one that
  rounding up would carry past it. However many digits it has, it is read without overflow.
- Anything else (a negative or fractional number, words, a unit, an empty value, an impossible
  date) is unreadable: ``until_of`` answers None and the caller records no hold. We can't obey
  what we can't read.
- ``LOGGED_RETRY_AFTER`` is the observer the client reports to unless given another: one
  ``mb_retry_after`` line per header heard, or ``mb_retry_after_unreadable`` for a value it
  could not read. The client never logs the header itself.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from structlog.testing import capture_logs

from backend.services.mb_retry_after import (
    LOGGED_RETRY_AFTER,
    RetryAfterHeard,
    RetryAfterObserver,
    until_of,
)

NOW = datetime(2026, 12, 8, 14, 0, tzinfo=UTC)
LAST_SECOND = datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)


@pytest.mark.parametrize(
    ("value", "after"),
    [
        ("30", timedelta(seconds=30)),
        (" 30 ", timedelta(seconds=30)),
        ("0", timedelta(0)),
        ("1", timedelta(seconds=1)),
        ("110", timedelta(seconds=110)),
        ("86400", timedelta(days=1)),
        ("172800", timedelta(days=2)),
        ("31536000", timedelta(days=365)),
    ],
    ids=["30-s", "padded", "zero", "one", "the-limit", "a-day", "two-days", "a-year"],
)
def test_a_delay_in_seconds_counts_from_now_with_no_ceiling(value: str, after: timedelta) -> None:
    assert until_of(value, NOW) == NOW + after


def test_a_delay_from_a_time_between_seconds_is_rounded_up() -> None:
    now = NOW + timedelta(milliseconds=250)

    assert until_of("30", now) == NOW + timedelta(seconds=31)


@pytest.mark.parametrize(
    ("value", "now"),
    [
        ("99999999999999999999", NOW),
        ("9" * 5_000, NOW),
        ("2", datetime(9999, 12, 31, 23, 59, 58, tzinfo=UTC)),
        ("1", datetime(9999, 12, 31, 23, 59, 58, 250_000, tzinfo=UTC)),
        ("1", datetime(9999, 12, 31, 23, 59, 58, tzinfo=UTC)),
    ],
    ids=[
        "twenty-digits",
        "five-thousand-digits",
        "one-second-past",
        "rounding-up-past",
        "exactly-the-last-second",
    ],
)
def test_a_delay_past_the_calendars_end_holds_until_its_last_second(
    value: str, now: datetime
) -> None:
    found = until_of(value, now)

    assert found == LAST_SECOND
    assert found is not None and found.utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    ("value", "until"),
    [
        ("Tue, 08 Dec 2026 14:05:00 GMT", datetime(2026, 12, 8, 14, 5, tzinfo=UTC)),
        ("Tuesday, 08-Dec-26 14:05:00 GMT", datetime(2026, 12, 8, 14, 5, tzinfo=UTC)),
        ("Tue Dec  8 14:05:00 2026", datetime(2026, 12, 8, 14, 5, tzinfo=UTC)),
        ("Wed, 09 Dec 2026 14:05:00 GMT", datetime(2026, 12, 9, 14, 5, tzinfo=UTC)),
        ("Tue, 08 Dec 2026 15:05:00 +0100", datetime(2026, 12, 8, 14, 5, tzinfo=UTC)),
    ],
    ids=["imf-fixdate", "rfc-850", "asctime-read-as-utc", "a-day-on", "offset-to-utc"],
)
def test_an_http_date_is_the_time_itself_in_utc(value: str, until: datetime) -> None:
    found = until_of(value, NOW)

    assert found == until
    assert found is not None and found.utcoffset() == timedelta(0)


def test_a_date_already_past_is_read_as_it_is() -> None:
    """The hold it would make is over before it starts; ``mb_clock.hold`` records nothing."""
    assert until_of("Tue, 08 Dec 2026 13:00:00 GMT", NOW) == datetime(
        2026, 12, 8, 13, 0, tzinfo=UTC
    )


@pytest.mark.parametrize(
    "value",
    [
        "-5",
        "1.5",
        "soon",
        "",
        "30s",
        "Tue, 32 Dec 2026 99:00:00 GMT",
    ],
    ids=["negative", "fraction", "words", "empty", "unit", "impossible-date"],
)
def test_anything_else_is_unreadable(value: str) -> None:
    assert until_of(value, NOW) is None


# --- the default observer -----------------------------------------------------------------------


def test_the_default_observer_is_an_observer() -> None:
    observer: RetryAfterObserver = LOGGED_RETRY_AFTER

    assert callable(observer.heard)


def test_a_header_heard_is_one_line() -> None:
    until = NOW + timedelta(seconds=30)
    with capture_logs() as logs:
        LOGGED_RETRY_AFTER.heard(
            RetryAfterHeard(status=503, value="30", asked=until, held_until=until)
        )

    assert [(e["event"], e["status"], e["value"]) for e in logs] == [("mb_retry_after", 503, "30")]
    assert (logs[0]["asked"], logs[0]["held_until"]) == (
        "2026-12-08T14:00:30+00:00",
        "2026-12-08T14:00:30+00:00",
    )


def test_a_hold_already_longer_is_the_one_logged_as_held() -> None:
    asked = NOW + timedelta(seconds=5)
    longer = NOW + timedelta(hours=1)
    with capture_logs() as logs:
        LOGGED_RETRY_AFTER.heard(
            RetryAfterHeard(status=429, value="5", asked=asked, held_until=longer)
        )

    assert (logs[0]["asked"], logs[0]["held_until"]) == (
        "2026-12-08T14:00:05+00:00",
        "2026-12-08T15:00:00+00:00",
    )


def test_an_unreadable_value_is_its_own_line() -> None:
    with capture_logs() as logs:
        LOGGED_RETRY_AFTER.heard(
            RetryAfterHeard(status=503, value="soon", asked=None, held_until=None)
        )

    assert [(e["event"], e["status"], e["value"]) for e in logs] == [
        ("mb_retry_after_unreadable", 503, "soon")
    ]


def test_what_was_heard_is_a_frozen_record() -> None:
    heard = RetryAfterHeard(status=503, value="30", asked=None, held_until=None)

    with pytest.raises(AttributeError):
        heard.status = 200  # type: ignore[misc]
