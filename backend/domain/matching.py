from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from backend.domain.enums import (
    CreditRole,
    LogNameLinkOrigin,
    LogNameLinkState,
    MatchStatus,
    MatchTier,
    TargetType,
)
from backend.domain.system import StorageUnavailableError

if TYPE_CHECKING:
    from backend.domain.library import LibraryFile


class MatchingError(Exception):
    """Base class for matching-subdomain errors."""


class MatchingStorageError(MatchingError, StorageUnavailableError):
    """A matching repository lost its database connection mid-operation."""


class RecheckNotQueuedError(MatchingError):
    """The task queue refused a matching re-check (the API answers 503)."""


class InvalidLogNameLinkError(MatchingError):
    """A log-name link the table would refuse: a strength outside 0 to 100, evidence without a
    version, or a negative credit part (C30)."""


class LogNameLinkTargetMissingError(MatchingError):
    """A log-name link to a log name or a catalog artist that does not exist (its foreign
    keys, C30)."""


class LogNameNotFoundError(MatchingError):
    """No log name (broadcast artist) has this id."""


class LogNameNotUnmatchableError(MatchingError):
    """Unmatch asked of a log name that is not matched or rejected: nothing to revert."""

    def __init__(self, status: str) -> None:
        super().__init__(status)
        self.status = status


class PlaceholderArtistError(MatchingError):
    """A link to one of MusicBrainz's special-purpose artists (Various Artists, [unknown] and
    the rest), which is never a performer a log name can be (C7, phase 1c S5)."""


class ListedLogNameError(MatchingError):
    """A link asked for a log name on the not-an-artist list, which is never linked (C7, phase
    1c S6): take it off the list first."""


class MusicBrainzUnavailableError(MatchingError):
    """MusicBrainz could not answer. Song matching raises it for a transient recording-search
    failure (HTTP 429 or 5xx, a timeout, a network error) or this run's cut-off (AUD-R028, D16),
    and the song is deferred, never decided on partial evidence. The matching panel's artist
    search raises it for any MusicBrainz error, which the route answers with 503 (AUD-R090)."""


# Statuses a re-check rewinds to pending (AUD-R022 D1). An artist the curator rejected
# outright stays rejected; a song the curator rejected (manual_rejected) is re-checked on
# every run, without its rejected files (AUD-R029, spec 2026-10-13 R1, R2). A song held for
# review because its name is rejected stays in review while its name is not matched
# (NAME_HOLD_STATUSES and NAME_MATCHED_STATUSES below).
ARTIST_UNDECIDED_STATUSES: tuple[MatchStatus, ...] = (
    MatchStatus.NEEDS_REVIEW,
    MatchStatus.AUTO_REJECTED,
)
SONG_UNDECIDED_STATUSES: tuple[MatchStatus, ...] = (
    MatchStatus.NEEDS_REVIEW,
    MatchStatus.AUTO_REJECTED,
    MatchStatus.MANUAL_REJECTED,
)
# Log-name statuses under which song matching never auto-matches a song: a result it would
# auto-match is held for review instead, as needs_review / NAME_REJECTED (phase 4.3 R-1,
# AUD-R120; Lance 2026-12-24: "Hold for review", then "Do the recommended", which added
# manual_rejected and made the hold sticky). A re-check leaves a held song in review until
# the curator decides it or its name is matched (NAME_MATCHED_STATUSES); Tier 1 then decides
# it. Whole-name Reject still keeps the name's same-name auto-matched lines on air (phase 1b).
NAME_HOLD_STATUSES: tuple[MatchStatus, ...] = (
    MatchStatus.AUTO_REJECTED,
    MatchStatus.MANUAL_REJECTED,
)
NAME_MATCHED_STATUSES: tuple[MatchStatus, ...] = (
    MatchStatus.AUTO_MATCHED,
    MatchStatus.MANUAL_MATCHED,
)
# Song name lookups (Tier 1 Step C, Tier 2, the candidate port's same-name part): a bound, not
# a sample (D13). Dev DB max 177 files. Defined here, below the services and the repositories
# that read it; backend.services.matching_constants re-exports it with the other thresholds.
SONG_NAME_LOOKUP_LIMIT: int = 1000


@dataclass(frozen=True)
class SongThresholds:
    """Song matching's values (AUD-R022 D6, unchanged; phase 4.2 S3, C25, C48): a song
    auto-matches at ``auto_match``, or at ``strong_match`` with a lead of ``lead`` over a real
    competitor; under ``floor`` it is no answer. ``build_thresholds`` alone builds it."""

    auto_match: int
    strong_match: int
    lead: int
    floor: int


@dataclass(frozen=True)
class MatchPin:
    """One match's pin (3b S3, C72): the match, its line, and the file it pins."""

    match_id: UUID
    identity_id: UUID
    file_id: UUID


@dataclass
class Match:
    """A song's match: a broadcast line to a file or a work. Since phase 1c's 0046 every match
    is a song's; a log name's artists are its links (M35, AUD-R035). A line's work is its
    file's work: a match stores none since 3b PR 5b (S7)."""

    id: UUID
    confidence_score: float
    match_tier: MatchTier
    identity_id: UUID
    library_file_id: UUID | None = None
    target_id: str | None = None
    target_type: TargetType | None = None
    trace_id: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class LogNameLink:
    """A log name's link to one catalog artist (C30, AUD-R035).

    One per (name, artist) in every state, so a rejected pair stays remembered (C19).
    ``artist_id`` is the catalog artist's id; ``mbid`` is its MBID copied when the link was
    written, never read for matching (the artist's current MBID is). ``evidence`` is versioned
    JSON (C50: version 0 holds the old score and tier). ``credit_part``, ``role`` and
    ``join_after`` place the artist in the name's parsed credit (C44).
    """

    broadcast_artist_id: UUID
    artist_id: str
    state: LogNameLinkState
    origin: LogNameLinkOrigin
    strength: int
    evidence: Mapping[str, object]
    mbid: str | None = None
    credit_part: int = 0
    role: CreditRole = CreditRole.MAIN
    join_after: str | None = None
    id: UUID = field(default_factory=uuid4)
    created_at: datetime = field(default_factory=_now)
    updated_at: datetime = field(default_factory=_now)

    def __post_init__(self) -> None:
        if not 0 <= self.strength <= 100:
            raise InvalidLogNameLinkError(f"strength {self.strength} is outside 0 to 100")
        if "version" not in self.evidence:
            raise InvalidLogNameLinkError("the evidence has no version")
        if self.credit_part < 0:
            raise InvalidLogNameLinkError(f"credit part {self.credit_part} is negative")


@dataclass(frozen=True)
class CandidateExclusions:
    """Library files a curator rejected for one broadcast song, and their current works.

    A candidate is excluded when it is a rejected file or currently belongs to the same work as one
    (AUD-R022, D3): rejecting a suggestion rules out that work for that song only.
    """

    file_ids: frozenset[UUID] = frozenset()
    work_ids: frozenset[str] = frozenset()

    def allows(self, candidate: LibraryFile) -> bool:
        if candidate.id in self.file_ids:
            return False
        return not candidate.work_id or candidate.work_id not in self.work_ids


NO_EXCLUSIONS = CandidateExclusions()


@dataclass(frozen=True)
class SongCandidate:
    """One library file a log name's songs may match (phase 4.3 PR 2a, SPEC S1; C16, C31).

    ``link_groups`` holds the merge-root artist id (M33) of every ACTIVE link of the name that
    reaches the file; empty means the file is a candidate by name only.
    """

    file: LibraryFile
    link_groups: frozenset[str]


@dataclass(frozen=True)
class LinkedGroup:
    """One ACTIVE link of a log name, as its merge group (phase 4.3 PR 2a, SPEC S1; M33).

    ``root_id`` is the link's artist's merge root (the artist itself when unmerged); ``mbids``
    are the group's current MBIDs: the root's, then the members' by id, each once.
    """

    artist_id: str
    root_id: str
    mbids: tuple[str, ...]
