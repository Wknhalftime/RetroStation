"""The MusicBrainz cache fill's work and its run's state (phase 4.1 PR 2; SPEC S3, S4, S7; M1,
M2 as the coordinator read them with notes 1 and 2; D8; AUD-R091).

The work lists come from the database, one kind of row per tier; the fill turns each row into
one MusicBrainz call. A run is a chain of batches, and what the chain must remember from batch
to batch rides on it as a ``FillRun``: calls, failures and skips per tier, the keys tried and not
answered (asked once a run), the transient failures in a row, the names each tier has filled
and not yet handed to a re-check, and (PR 2b, D9) the requests the run has made, in all and
(4.1 D23) by tier, with what each tier's calls count against its cap: 1 a call, or 3 for a call
that took 3 tries. The cache can't hold that: a skipped call writes no row, and song matching
writes C18's keys too. A run also carries the end of a wait a batch handed on (4.1 D26,
AUD-R106): ``not_before``, on the wall clock, before which the next batch makes no request.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from backend.domain.enums import FillTier

THREE_TRIES = 3
"""A call that made this many requests counts them all against its tier's cap (4.1 D23)."""


class CacheFillError(Exception):
    """Base class for the cache fill's errors."""


class MusicBrainzRefusingError(CacheFillError):
    """MusicBrainz refused too many of the run's calls in a row (a 4xx other than 429), with no
    answer between them: a block or a query bug, not one bad item. The batch ends FAILED, so the
    bar shows it until dismissed, instead of the run spending its caps on refusals."""


@dataclass(frozen=True)
class NamePair:
    """A searched log name with one of its titles (payoff, tail): a (name, normalized title)
    pair, its plays over all its lines, and the original title of its most-played line."""

    normalized_name: str
    original_name: str
    normalized_title: str
    title: str
    plays: int
    in_library: bool  # a present library file holds the title
    common: bool  # 3 or more distinct acts hold the title (C8)


@dataclass(frozen=True)
class UntaggedFile:
    """Present untagged files with one artist text and title, and how many there are (C68)."""

    artist_name: str
    title: str
    files: int


@dataclass(frozen=True)
class ManualTitle:
    """A title of a log name whose one active link is manual (C18), with that link's MBID."""

    normalized_name: str
    original_name: str
    artist_mbid: str
    title: str
    plays: int


@dataclass(frozen=True)
class QueuedPair:
    """A (log name, title) pair queued in ``mb_cache_fill_confirmations``."""

    normalized_name: str
    original_name: str
    title: str


@dataclass(frozen=True)
class UnlinkedRecording:
    """A recording with no known work link, on one release a present file of it names (PR 3,
    S5, R3-b): one row per (recording, release)."""

    recording_mbid: str
    release_mbid: str


def _counts(raw: Mapping[str, int] | None) -> dict[FillTier, int]:
    return {FillTier(tier): int(n) for tier, n in (raw or {}).items()}


def _plain(counts: Mapping[FillTier, int]) -> dict[str, int]:
    return {tier.value: counts.get(tier, 0) for tier in FillTier}


@dataclass(frozen=True)
class FillRun:
    """What a fill run carries from batch to batch (frozen: a batch returns a new one)."""

    started_at: str
    calls: Mapping[FillTier, int] = field(default_factory=dict)
    failed: Mapping[FillTier, int] = field(default_factory=dict)
    skipped: Mapping[FillTier, int] = field(default_factory=dict)
    missed: frozenset[str] = frozenset()
    in_a_row: int = 0  # transient failures in a row (the cut-off, E1)
    refused_in_a_row: int = 0  # permanent errors since the last answer
    filled: Mapping[FillTier, frozenset[str]] = field(default_factory=dict)
    requests: int = 0  # every HTTP attempt the run has made (PR 2b, D9)
    requested: Mapping[FillTier, int] = field(default_factory=dict)  # by tier (4.1 D23)
    counted: Mapping[FillTier, int] = field(default_factory=dict)  # against the caps (4.1 D23)
    not_before: datetime | None = None  # the end of a wait handed on (4.1 D26, AUD-R106)

    @classmethod
    def start(cls, at: datetime) -> FillRun:
        return cls(started_at=at.isoformat())

    def used(self, tier: FillTier) -> int:
        """What *tier*'s cap counts: each call the run has made in it, failed and skipped ones
        included, as ``cap_count`` counts it (4.1 D23: "Count 3-try songs")."""
        return self.counted.get(tier, 0)

    def totals(self) -> dict[str, dict[str, int]]:
        """Calls, failures, skips, requests and what the caps count, per tier, for a progress
        row."""
        return {
            "calls": _plain(self.calls),
            "failed": _plain(self.failed),
            "skipped": _plain(self.skipped),
            "requested": _plain(self.requested),
            "counted": _plain(self.counted),
        }

    def handed_off(self, tiers: Iterable[FillTier]) -> FillRun:
        """The run with *tiers*' filled names dropped: their re-check is queued."""
        gone = set(tiers)
        return replace(
            self, filled={tier: names for tier, names in self.filled.items() if tier not in gone}
        )

    def to_json(self) -> str:
        payload: dict[str, Any] = {
            "started_at": self.started_at,
            **self.totals(),
            "missed": sorted(self.missed),
            "in_a_row": self.in_a_row,
            "refused_in_a_row": self.refused_in_a_row,
            "filled": {tier.value: sorted(names) for tier, names in self.filled.items()},
            "requests": self.requests,
            "not_before": None if self.not_before is None else self.not_before.isoformat(),
        }
        return json.dumps(payload, separators=(",", ":"))

    @classmethod
    def from_json(cls, text: str) -> FillRun:
        payload = json.loads(text)
        return cls(
            started_at=str(payload["started_at"]),
            calls=_counts(payload.get("calls")),
            failed=_counts(payload.get("failed")),
            skipped=_counts(payload.get("skipped")),
            missed=frozenset(payload.get("missed", ())),
            in_a_row=int(payload.get("in_a_row", 0)),
            refused_in_a_row=int(payload.get("refused_in_a_row", 0)),
            filled={
                FillTier(tier): frozenset(names)
                for tier, names in (payload.get("filled") or {}).items()
            },
            requests=int(payload.get("requests", 0)),
            # A run's state from before 4.1 D23 has neither: one try made a call one request,
            # counted 1, so its calls are both.
            requested=_counts(payload.get("requested", payload.get("calls"))),
            counted=_counts(payload.get("counted", payload.get("calls"))),
            # A run's state from before AUD-R106 has none: it waits for nothing.
            not_before=_moment(payload.get("not_before")),
        )


def _moment(raw: object) -> datetime | None:
    """A moment the queue's JSON holds as an ISO time, or None for null or none."""
    return None if raw is None else datetime.fromisoformat(str(raw))


def cap_count(requests: int) -> int:
    """What a call of *requests* counts against its tier's cap (4.1 D23, Lance: "Retries don't
    count", then "Count 3-try songs"): 1, or 3 for a call that made its 3 tries, answered on the
    third or refused all three times. A call makes 3 requests at most, so 3 is the most it
    counts."""
    return THREE_TRIES if requests >= THREE_TRIES else 1
