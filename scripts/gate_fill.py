"""Phase 4.2's D4-capped cache-fill driver for the staging copy (4.2 SPEC D4, D23, D24, D25; the
4.1 SPEC's D10 to D14).

    uv run python scripts/gate_fill.py --dsn <copy> --report
    uv run python scripts/gate_fill.py --dsn <copy> --smoke
    uv run python scripts/gate_fill.py --dsn <copy> --live --payoff N --tail N [--out <file>]
        [--outcomes <file>] [--local-search]
        [--alternate-pace | --alternate-wait | [--alternate-retry] [--alternate-agent]]

``--live`` makes REAL MusicBrainz calls: each run on Lance's own OK only. ``--report`` alone reads
the copy and writes nothing. ``--smoke`` writes one fill row and makes no request: the zero-call
step before the first live run.

- **The copy is named, never derived:** ``--dsn`` names it, and a database without "bench" is
  refused before anything else. Its password goes in PGPASSWORD for the run
  (``gate.password_in_env``); give ``--dsn`` without one and set PGPASSWORD yourself, so no
  command line carries it.
- **MusicBrainz's hold (AUD-R105):** while a Retry-After hold longer than
  ``mb_clock.HOLD_LIMIT_S`` (110 s) is in force on this machine, ``--live`` is refused after the
  bench check and before any connection, naming the time and the hold's file. A run such a hold
  stops part-way ends ``held``, the time in its last row's detail.
- **D4's limits:** FILL_LIMITS through ``dataclasses.replace``: C68, C18, confirmations (nothing
  queues any) and work links at 0, payoff and the tail at the run's ``--payoff`` and ``--tail``,
  aliases uncapped, the batch rules as they are (100 calls or 110 s a batch, cut-off 5, one
  attempt, a 10 s pause, a 1.1 s pace, 120 minutes a run: D10, D11, 4.1 D21, D23). The app's caps
  are per run, so each run names its own: payoff at most 2,600, the tail at most what is left of
  its 4,100 in all (D23). A ``--local-search`` run's tail may pass the 4,100, which spares
  musicbrainz.org; the ledger counts its searches all the same (D31).
- **The pace (4.1 D21, D22, D23; 4.2 D27):** a live run's batches take their turns on the
  machine-wide clock at FILL_LIMITS' pace, back at the clock's 1.1 s (4.1 D23: run 5's read
  refused 1.5 s more right after an answer). Given ``--alternate-pace`` (a live run only), they
  alternate 1.1 s and 1.5 s, batch by batch, the first at 1.1 s, every other rule as D4 sets it.
  Each batch runs on FILL_LIMITS with its pace put in, and each outcome records it.
- **The retry (4.1 D23; 4.2 D28):** given ``--alternate-retry`` (a live run only, never with
  ``--alternate-pace``), the batches alternate a call's tries: D10's one, then the client's own 3
  (``with_attempts(3)``, ``_fetch``'s tenacity policy: 2 s, then 2 s, on a 429 or a 5xx only),
  the first batch one try, both at 1.1 s, every other rule as D4 sets it. D10's 10 s still follows
  a call whose tries all failed, and the cut-off counts failed calls. Each batch runs on
  FILL_LIMITS with its tries put in, and each outcome records them.
- **The tag (4.1 D24; 4.2 D29):** the client sends its fixed User-Agent, the project's public repo
  as its contact. Given ``--alternate-agent`` (a live run only, with ``--alternate-retry`` or
  without, never with ``--alternate-pace``), the batches alternate it with the old tag, whose
  contact is in this file alone, the first batch new; with the tries alternated too, the batches
  cycle (1 try, new), (3 tries, new), (1 try, old), (3 tries, old). Each batch's client is built
  with its tag put in, and each outcome records the tag its request went out with.
- **The wait (4.1 D26; 4.2 D30; AUD-R106):** the wait after a failed call follows FILL_LIMITS'
  rule, D10's fixed 10 s until run 7 is read. Given ``--alternate-wait`` (a live run only, and
  alone: never with another alternation), the batches alternate it with the growing rule (10,
  20, 40, then 80 s by failed calls in a row), the first batch fixed; both sides make one try a
  call at 1.1 s with the new tag. A grown wait handed on is waited out at the next batch's start:
  the driver runs each queued batch at once, its eta unread. Each outcome records its batch's
  rule and the seconds since the request before it ended, on the guard's steady clock.
- **The guard (D25):** only a name + title recording search (payoff and the tail) and an
  ``arid:`` artist alias search, on https://musicbrainz.org and as the client builds them, may go
  out. Anything else raises before it leaves, a redirect's next hop included, and the guard
  counts what it lets through. C68's search has the payoff's shape, so the guard can't see it:
  each batch's plan is checked before its first call, and its counts after its last; a zeroed
  tier's call stops the run either way.
- **The outcomes:** the fill counts a 429 or 5xx, a timeout, a network error and a dropped
  connection alike as a failed call, so the guard keeps each request's own outcome: when it went
  out (UTC), its kind, and its status code, or the class and first 200 characters of what the
  transport raised (a body that fails partway keeps its status too), and its batch's pace and
  tries, and the tag it went out with; a non-2xx one also holds its Retry-After and its body's
  first 200 characters. The guard reads each body before the client does and hands the same
  bytes on, so the fill reads every response as before, and anything raised goes on unchanged.
  A live run prints them counted, by status code then exception class, and the Retry-After
  values seen, right after what the guard let through; then a line a pace: its requests
  answered, refused and skipped, those right after an answer and how many of them were refused,
  and D14's two lines, numbers only. Under ``--alternate-wait`` the wait lines follow: refused
  right after a refusal a side (4.1 D26's keep rule), then a line a side: its requests answered,
  refused and skipped, those right after a refusal and how many were refused, and the same after
  2 or more refusals in a row, numbers only. Under
  ``--alternate-retry`` the tries lines follow: answers a minute a side (4.1 D23's keep rule),
  then a line a side: its requests, answered, refused and skipped, its calls and failed calls and
  its batch minutes (from the batch rows), answers a minute, and the refused share of the request
  right after a refusal (1 try: the next key's, after the 10 s; 3 tries: the same key's next
  try, after 2 s), numbers only. Under ``--alternate-agent`` the tag lines follow: the two tags,
  then a tag's requests, answered, refused and skipped, and those right after an answer and how
  many of them were refused, then the same a pair when the tries alternate too. Given
  ``--outcomes``, it writes them to that file as JSON Lines, each as its request ends, so a
  killed run keeps the ones before. The file must be new: one that exists is refused before the
  run connects.
- **The local search (AUD-R108):** given ``--local-search`` (a live run only), payoff's and
  the tail's name searches go to the local search service at ``MB_LOCAL_SEARCH_URL``, as the
  fill sends them where the copy's ``musicbrainz_search_source`` is ``local_db``; the alias
  search still goes to musicbrainz.org. The flag is refused without ``MB_LOCAL_SEARCH_URL``
  before any connection, and against the copy's effective choice either way (the flag while the
  copy searches the website, no flag while it searches locally) before any request or fill row.
  The guard then lets through ``LOCAL_LIVE_KINDS``: the local service's name + title search, as
  the client builds it on that base and nothing else there, and the website's alias search; a
  website name search is refused, so the run proves none went out. A local request is kept as a
  ``LocalOutcome`` (when, status or exception, seconds), apart from the website's outcomes, the
  ``--outcomes`` file and the wait they measure, and counted in one line at hand-over. A local
  service that is down stops the run (``LocalSearchUnavailableError``), never asking the website
  instead.
- **In process:** ``mb_cache_fill_task``, then each batch it queues, through ``call_local``,
  inside ``gate.stubbed_hand_offs`` with Huey's ``enqueue`` captured, so nothing reaches a queue.
  The run ends by the app's own limits (its 120 minutes, 5 refusals in a row); the driver has no
  timer of its own. The real client: the app's User-Agent (or the batch's tag) and the
  machine-wide clock.
- **The re-checks (D24):** each ``rematch_names_task`` hand-off is counted and, given ``--out``,
  its names saved; none runs. The rematch is its own later step, on Lance's OK. The file is
  written however the run ends, a Ctrl-C or a failed batch too, but a run hands a tier's names
  off only as it leaves the tier: a killed run's file lacks the names of the tier it was in,
  which stay in its run state.
- **The tail's ledger (D23):** read from the copy's fill rows: each run's largest tail count,
  summed, as the tail's cap counts it (4.1 D23: a call of 1 or 2 requests counts 1, a call of 3
  counts 3; a row from before D23 holds no count, so its calls count, one request each), and the
  most a call can count more for a run that didn't end completed (killed, its last count from
  before the call in flight): 3 since D23, 1 before. A batch that failed kept no counts, so it
  adds its calls so far and the one in flight, a batch's calls at most (a whole batch when it
  kept nothing), counted 1 each: under 3 tries its calls can count 3, so only there can the
  ledger undercount; elsewhere it can only overcount. It lives on the copy: re-cloning the copy
  resets it. Beside it the report names the tail's requests, each run's largest the same way.
- **A run in progress** is not started. A Ctrl-C leaves its batch's row RUNNING, and nothing
  sweeps the copy, so the refusal names the row and the safe recovery: mark it failed. Its counts
  stay in the ledger, with the most a call can count for the call it killed; a DELETE would drop
  them, and marking it completed would drop that call's.
- **The report** (after each run, and alone): per tier calls, refused, skipped, requests and
  answered from cache; D14's lines (over 1.6 requests an answer, or over 40% refused, needs a
  look; a release lookup's 404 is an answer, a search's 404 is skipped); the last row's status,
  detail, cut-off, failed calls and warning; the mb_cache rows written since the run started, by
  key prefix; the tail's ledger; each tier's work left, in keys and requests, and at most how
  long that is at the 1.1 s clock (the fill's pace).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from types import MappingProxyType, TracebackType
from typing import Any, NoReturn, Protocol, TextIO
from unittest import mock

import httpx
import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate_common  # noqa: E402

if __name__ == "__main__":
    gate_common.guard_from_argv(sys.argv[1:])  # S10: before the backend imports below

import gate  # noqa: E402

from backend.config import get_settings  # noqa: E402
from backend.domain.cache_fill import (  # noqa: E402
    FillRun,
    MusicBrainzRefusingError,
    cap_count,
)
from backend.domain.enums import FillTier, MatchStatus, TaskStatus, TaskType  # noqa: E402
from backend.domain.matching import ARTIST_UNDECIDED_STATUSES  # noqa: E402
from backend.domain.system import (  # noqa: E402
    MUSICBRAINZ_SEARCH_SOURCE_SETTING,
    LocalSearchUnavailableError,
    MusicBrainzHoldError,
    MusicBrainzSource,
)
from backend.services import cache_fill_service as fill_service  # noqa: E402
from backend.services import mb_client, mb_clock  # noqa: E402
from backend.services.cache_fill_constants import FILL_LIMITS, FillLimits  # noqa: E402
from backend.services.mb_client import _LUCENE_SPECIALS, _USER_AGENT  # noqa: E402
from backend.services.mb_clock import CADENCE_S  # noqa: E402
from backend.services.mb_local_search import local_search_endpoint, search_source  # noqa: E402
from backend.services.repository_factory import RepositoryFactory  # noqa: E402

type Conn = psycopg.Connection[Any]

D4_TAIL_TOTAL = 4_100
"""D4, D23: the tail's searches on the copy across every fill run ("4,100 in all"), then aliases,
each counted as the tail's cap counts it (4.1 D23: 1, or 3 for a call that took 3 tries). It
holds a run whose name searches go to musicbrainz.org; a ``--local-search`` run may pass it, its
searches counted too (D31). A different total is a change to this line alone."""

PAYOFF_CEILING = 2_600
"""D4: payoff's cap for one run (about 2,232 to fill)."""

ZEROED = frozenset({FillTier.C68, FillTier.C18, FillTier.CONFIRMATIONS, FillTier.WORK_LINKS})
"""D4, D25: the tiers a live run holds at 0. The smoke holds every tier at 0."""

LIVE_KINDS = frozenset({"name_title", "aliases"})
"""D25: what a live run may send: payoff's and the tail's name + title searches, and the alias
step's ``arid:`` search."""

LOCAL_NAME_TITLE = "local_name_title"
"""AUD-R108: a name + title search on the local search service, in ``name_title``'s shape."""

LOCAL_LIVE_KINDS = frozenset({LOCAL_NAME_TITLE, "aliases"})
"""AUD-R108: what a ``--local-search`` run may send: payoff's and the tail's name + title
searches to the local search service, and the alias step's ``arid:`` search to musicbrainz.org.
A website name search is not among them."""

SMOKE_KINDS: frozenset[str] = frozenset()
"""What the smoke may send: nothing."""

REQUESTS_PER_ANSWER = 1.6
REFUSED_SHARE = 0.40
"""D14's lines (the 4.1 SPEC's D10): over either, D10's pause needs a look."""

ALTERNATING_PACES = (1.1, 1.5)
"""4.2 D27: ``--alternate-pace``'s paces, in turn, batch by batch: the first batch at the old 1.1 s
(the clock's), the next at 4.1 D21's 1.5 s, and so on."""

ALTERNATING_ATTEMPTS = (1, 3)
"""4.2 D28: ``--alternate-retry``'s tries a call, in turn, batch by batch: the first batch D10's
one, the next the client's own 3 (``with_attempts(3)``, ``_fetch``'s policy), and so on."""

MOST_TRIES = cap_count(max(FILL_LIMITS.attempts, *ALTERNATING_ATTEMPTS))
"""The most a call this driver makes can count against the tail (4.1 D23): its most tries, as
``cap_count`` counts them. The tail's ledger adds it for the call a killed run was in."""

OLD_AGENT = "RetroStation/0.1.0 (https://github.com/retrostation)"
"""4.1 D24: the client's tag before D24, which ``--alternate-agent``'s old batches send again. Its
contact is in this file alone: no backend file holds it."""

AGENTS = MappingProxyType({"new": _USER_AGENT, "old": OLD_AGENT})
"""The tags a run may send, by name: the client's own (4.1 D24's) and the old one."""

ALTERNATING_AGENTS = ("new", "old")
"""4.2 D29: ``--alternate-agent``'s tags, in turn, batch by batch, new first; with
``--alternate-retry`` too, each tag holds for one batch of each side's tries, so the batches cycle
(1 try, new), (3 tries, new), (1 try, old), (3 tries, old) and each pair runs equally often."""

ALTERNATING_WAITS = ("fixed", "growing")
"""4.2 D30: ``--alternate-wait``'s rules for the wait after a refusal, in turn, batch by batch:
the first batch D10's fixed 10 s, the next AUD-R106's growing 10, 20, 40, 80 s, and so on."""

ALTERNATIONS = ("--alternate-pace", "--alternate-retry", "--alternate-agent", "--alternate-wait")
"""What a live run's batches may alternate: the pace alone, the tries, the tag or both, or the
wait alone."""

FILL = TaskType.MB_CACHE_FILL.value
BATCH_TASK = "mb_cache_fill_batch_task"

# The searches the guard lets through, as ``mb_client`` builds them: a name word or a title is
# Lucene-escaped, and a name word reading as an operator or holding whitespace is quoted.
_SPECIAL = re.escape(_LUCENE_SPECIALS)
_CHAR = rf"(?:\\[{_SPECIAL}]|[^{_SPECIAL}])"
_WORD_CHAR = rf"(?:\\[{_SPECIAL}]|[^{_SPECIAL}\s])"
_TERM = rf'(?:"{_CHAR}+"|{_WORD_CHAR}+)'
_NAME_TITLE = re.compile(rf'(?:artist:\({_TERM}(?: AND {_TERM})*\) AND )?recording:"{_CHAR}+"')
_MBID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_ALIASES = re.compile(rf"arid:\({_MBID}(?: OR {_MBID})*\)")
_SEARCHES = {
    "/ws/2/recording/": ("name_title", _NAME_TITLE),
    "/ws/2/artist/": ("aliases", _ALIASES),
}
_SEARCH_PARAMS = frozenset({"query", "fmt", "limit"})


class FillDriverError(Exception):
    """Base class of the driver's own stops."""


class OtherRequestError(FillDriverError):
    """A request the run may not send tried to go out (D25). Not an httpx error, on purpose: the
    batch fails on it, and it is never counted as MusicBrainz refusing."""


class ZeroedTierError(FillDriverError):
    """A tier D4 holds at 0 had a call planned, or made one."""


# --- limits (D4) --------------------------------------------------------------------------------


def fill_limits(base: FillLimits, *, payoff: int, tail: int) -> FillLimits:
    """A live run's limits: *base* with the zeroed tiers at 0, payoff and the tail at the run's
    caps, aliases uncapped, and *base*'s batch rules."""
    caps: dict[FillTier, int] = {
        tier: cap for tier, cap in base.caps.items() if tier is not FillTier.ALIASES
    }
    caps |= dict.fromkeys(ZEROED, 0)
    caps |= {FillTier.PAYOFF: payoff, FillTier.TAIL: tail}
    return replace(base, caps=MappingProxyType(caps))


def smoke_limits(base: FillLimits) -> FillLimits:
    """The smoke's limits: every tier at 0, aliases included, and *base*'s batch rules."""
    return replace(base, caps=MappingProxyType(dict.fromkeys(FillTier, 0)))


def batch_pace(limits: FillLimits, number: int, *, alternate: bool) -> float:
    """The pace batch *number* (from 1) takes its turns at: *limits*' own, or, alternating,
    ``ALTERNATING_PACES`` in turn from the first."""
    if not alternate:
        return limits.pace_seconds
    return ALTERNATING_PACES[(number - 1) % len(ALTERNATING_PACES)]


def batch_attempts(limits: FillLimits, number: int, *, alternate: bool) -> int:
    """The tries a call of batch *number* (from 1) makes: *limits*' own, or, alternating,
    ``ALTERNATING_ATTEMPTS`` in turn from the first."""
    if not alternate:
        return limits.attempts
    return ALTERNATING_ATTEMPTS[(number - 1) % len(ALTERNATING_ATTEMPTS)]


def batch_agent(number: int, *, alternate: bool, crossed: bool) -> str:
    """The tag batch *number* (from 1) sends: the new one, or, alternating, ``ALTERNATING_AGENTS``
    in turn from the first, each for one batch of each side's tries when *crossed* with them."""
    if not alternate:
        return ALTERNATING_AGENTS[0]
    turn = (number - 1) // len(ALTERNATING_ATTEMPTS) if crossed else number - 1
    return ALTERNATING_AGENTS[turn % len(ALTERNATING_AGENTS)]


def batch_wait(limits: FillLimits, number: int, *, alternate: bool) -> str:
    """The rule batch *number* (from 1) waits by after a refusal: *limits*' own ("growing" when
    its ``pause_grows``, else "fixed"), or, alternating, ``ALTERNATING_WAITS`` in turn from the
    first (4.2 D30)."""
    if not alternate:
        return ALTERNATING_WAITS[1] if limits.pause_grows else ALTERNATING_WAITS[0]
    return ALTERNATING_WAITS[(number - 1) % len(ALTERNATING_WAITS)]


# --- the guard (D25) ----------------------------------------------------------------------------


def _kind_of(request: httpx.Request) -> str | None:
    """The kind of search *request* is, or None when it is none the guard knows."""
    url = request.url
    if (request.method, url.scheme, url.host, url.port) != (
        "GET",
        "https",
        "musicbrainz.org",
        None,
    ):
        return None
    queries = url.params.get_list("query")
    search = _SEARCHES.get(url.path)
    if search is None or len(queries) != 1 or not set(url.params.keys()) <= _SEARCH_PARAMS:
        return None
    kind, shape = search
    return kind if shape.fullmatch(queries[0]) else None


def _local_kind_of(request: httpx.Request, base: str) -> str | None:
    """``LOCAL_NAME_TITLE`` when *request* is a name + title search on the local service at
    *base*, as the client builds it there; None for anything else (AUD-R108)."""
    url, local = request.url, httpx.URL(base)
    if (request.method, url.scheme, url.host, url.port) != (
        "GET",
        local.scheme,
        local.host,
        local.port,
    ):
        return None
    queries = url.params.get_list("query")
    if url.path != f"{local.path.rstrip('/')}/recording/" or len(queries) != 1:
        return None
    if not set(url.params.keys()) <= _SEARCH_PARAMS:
        return None
    return LOCAL_NAME_TITLE if _NAME_TITLE.fullmatch(queries[0]) else None


def _tag_of(request: httpx.Request) -> str | None:
    """The tag *request* goes out with: "new" or "old" (4.1 D24), or None for neither."""
    sent = request.headers.get("User-Agent")
    return next((tag for tag, agent in AGENTS.items() if agent == sent), None)


EXCERPT = 200
"""An outcome keeps this many characters of an exception's message or a non-2xx body."""


@dataclass(frozen=True)
class Outcome:
    """How one request the guard let through ended: its status code, or what the transport
    raised (with the status too when a body failed partway); a non-2xx one with its Retry-After
    and its body's first characters; the pace its batch took its turns at and the tries its
    batch's calls made; the tag it went out with; and its batch's wait rule and the seconds since
    the request before it ended (4.2 D30). Runs 1-6's records, without the last one to five, read
    with None there."""

    at: str  # when it went out, UTC ISO 8601
    kind: str
    status: int | None = None
    error: str | None = None  # the exception's class name
    message: str | None = None
    retry_after: str | None = None
    body: str | None = None
    pace: float | None = None  # its batch's pace, in seconds (4.2 D27); None when not given
    attempts: int | None = None  # its batch's tries a call (4.2 D28); None when not given
    agent: str | None = None  # "new" or "old" (4.2 D29), read from it; None for neither
    wait: str | None = None  # its batch's wait rule, "fixed" or "growing" (4.2 D30)
    waited: float | None = None  # seconds since the request before it ended; None for the first

    def record(self) -> dict[str, Any]:
        """The outcome as one JSON object: every field, null where it doesn't apply."""
        return asdict(self)


@dataclass(frozen=True)
class LocalOutcome:
    """How one request to the local search service ended (AUD-R108): when it went out, its
    status code or what the transport raised, and how long it took, on the guard's steady
    clock. Kept apart from the website's ``Outcome``s, so every line read from those is the
    website's alone."""

    at: str  # when it went out, UTC ISO 8601
    status: int | None
    error: str | None  # the exception's class name
    seconds: float

    @property
    def answered(self) -> bool:
        """A 2xx answer, read through; anything else is a failure."""
        return self.error is None and self.status is not None and 200 <= self.status < 300


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _steady() -> float:
    """The guard's steady clock: the module's ``monotonic``, read at each call (a test seam)."""
    return monotonic()


def _read_through(response: httpx.Response) -> bytes | None:
    """*response*'s body as the transport sent it, the stream given back and replaced by the
    same bytes, so the client reads it as before; None for a stream a sync client can't read."""
    stream = response.stream
    if not isinstance(stream, httpx.SyncByteStream):
        return None
    try:
        raw = b"".join(stream)
    finally:
        stream.close()
    response.stream = httpx.ByteStream(raw)
    return raw


def _text_of(response: httpx.Response, raw: bytes) -> str:
    """*raw* as *response*'s text, its content encoding undone; as UTF-8 when that fails."""
    try:
        return httpx.Response(response.status_code, headers=response.headers, content=raw).text
    except httpx.DecodingError:
        return raw.decode("utf-8", "replace")


@dataclass
class _InFlight:
    """One request let through, from when it goes out until it ends: its outcome kept however it
    ends. Anything raised goes on unchanged."""

    at: str
    kind: str
    keep: Callable[[Outcome], None]
    pace: float | None = None
    attempts: int | None = None
    agent: str | None = None
    wait: str | None = None
    waited: float | None = None
    status: int | None = None
    retry_after: str | None = None
    body: str | None = None

    def __enter__(self) -> _InFlight:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.keep(
            Outcome(
                at=self.at,
                kind=self.kind,
                status=self.status,
                error=None if exc is None else type(exc).__name__,
                message=None if exc is None else str(exc)[:EXCERPT],
                retry_after=self.retry_after,
                body=self.body,
                pace=self.pace,
                attempts=self.attempts,
                agent=self.agent,
                wait=self.wait,
                waited=self.waited,
            )
        )

    def heard(self, response: httpx.Response) -> None:
        """The answer's status, then its body read through; a non-2xx one's Retry-After and
        text kept."""
        self.status = response.status_code
        if not response.is_success:
            self.retry_after = response.headers.get("Retry-After")
        raw = _read_through(response)
        if raw is not None and not response.is_success:
            self.body = _text_of(response, raw)[:EXCERPT]


@dataclass
class RequestGuard:
    """Lets through only *kinds* of request, counting each and keeping its outcome (written to
    *log* too, when given, a JSON line each), stamped with *pace*, *attempts* and *wait*, the
    pace, the tries and the wait rule of the batch in flight (the driver sets them before each
    batch), with the tag read from the request, and with the seconds since the request before
    it ended, on *clock*; anything else raises ``OtherRequestError`` before it leaves, and
    neither waits nor ends a wait. Given *local*, the local search service's base URL
    (AUD-R108), a name + title search there is ``LOCAL_NAME_TITLE``, and its outcome a
    ``LocalOutcome`` in *local_outcomes*: never logged, and never a wait's end."""

    kinds: frozenset[str]
    passed: Counter[str] = field(default_factory=Counter)
    outcomes: list[Outcome] = field(default_factory=list)
    log: TextIO | None = None
    now: Callable[[], datetime] = field(default=_utc_now)
    pace: float | None = None
    attempts: int | None = None
    wait: str | None = None
    clock: Callable[[], float] = field(default=_steady)
    ended_at: float | None = field(default=None, init=False)  # the last one let through, on *clock*
    local: str | None = None  # the local search service's base URL (AUD-R108); None: none
    local_outcomes: list[LocalOutcome] = field(default_factory=list)

    def keep(self, outcome: Outcome) -> None:
        self.outcomes.append(outcome)
        if self.log is not None:
            self.log.write(json.dumps(outcome.record()) + "\n")
            self.log.flush()

    def _kind(self, request: httpx.Request) -> str | None:
        local = None if self.local is None else _local_kind_of(request, self.local)
        return local or _kind_of(request)

    def check(self, request: httpx.Request) -> str:
        kind = self._kind(request)
        if kind is None or kind not in self.kinds:
            url = request.url
            where = f"{url.scheme}://{url.host}{url.path}"
            raise OtherRequestError(f"the guard refused {request.method} {where}")
        self.passed[kind] += 1
        return kind

    @contextmanager
    def installed(self) -> Iterator[RequestGuard]:
        """The guard on the transport every sync client sends through, so each hop of a redirect
        is checked too, and each one let through gets its outcome; an async request is refused
        outright (the fill makes none)."""
        send = httpx.HTTPTransport.handle_request

        def guarded(transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
            kind = self.check(request)
            if kind == LOCAL_NAME_TITLE:
                return self._sent_locally(send, transport, request)
            at = self.now().isoformat()
            tag = _tag_of(request)
            started = self.clock()
            waited = None if self.ended_at is None else round(started - self.ended_at, 3)
            flight = _InFlight(
                at, kind, self.keep, self.pace, self.attempts, tag, wait=self.wait, waited=waited
            )
            try:
                with flight:
                    response = send(transport, request)
                    flight.heard(response)
            finally:
                self.ended_at = self.clock()
            return response

        async def refused(_transport: httpx.AsyncHTTPTransport, request: httpx.Request) -> NoReturn:
            raise OtherRequestError(f"the guard refused an async {request.method} {request.url}")

        with (
            mock.patch.object(httpx.HTTPTransport, "handle_request", guarded),
            mock.patch.object(httpx.AsyncHTTPTransport, "handle_async_request", refused),
        ):
            yield self

    def _sent_locally(
        self,
        send: Callable[[httpx.HTTPTransport, httpx.Request], httpx.Response],
        transport: httpx.HTTPTransport,
        request: httpx.Request,
    ) -> httpx.Response:
        """*request* to the local search service, its body read through, its ``LocalOutcome``
        kept however it ends; the website's wait and outcomes untouched, anything raised passed
        on unchanged."""
        at = self.now().isoformat()
        started = self.clock()
        status: int | None = None
        error: str | None = None
        try:
            response = send(transport, request)
            status = response.status_code
            _read_through(response)
        except BaseException as failed:
            error = type(failed).__name__
            raise
        finally:
            seconds = round(self.clock() - started, 3)
            self.local_outcomes.append(LocalOutcome(at, status, error, seconds))
        return response


# --- the outcomes -------------------------------------------------------------------------------


def _counted_under(outcome: Outcome) -> tuple[int, int, str]:
    """Where *outcome* is counted, as a sort key ending in its label: a status code by number,
    then an exception's class (a body that failed partway counts under its exception)."""
    if outcome.error is not None:
        return 1, 0, outcome.error
    return 0, outcome.status or 0, str(outcome.status)


def outcomes_line(outcomes: Iterable[Outcome]) -> str:
    counts = Counter(_counted_under(outcome) for outcome in outcomes)
    shown = ", ".join(f"{label} × {n:,}" for (_, _, label), n in sorted(counts.items()))
    return f"outcomes: {shown or 'none'}"


def local_line(outcomes: Sequence[LocalOutcome]) -> str:
    """A local run's requests to the local search service (AUD-R108): how many, how many were
    answered (a 2xx) and failed (anything else), and the slowest, to a tenth of a second."""
    if not outcomes:
        return "local searches: none"
    answered = sum(1 for outcome in outcomes if outcome.answered)
    slowest = max(outcome.seconds for outcome in outcomes)
    return (
        f"local searches: {len(outcomes):,} (answered {answered:,},"
        f" failed {len(outcomes) - answered:,}), slowest {slowest:.1f} s"
    )


def _seconds_first(value: str) -> tuple[bool, int, str]:
    """A Retry-After's sort key: seconds by number, then any other value (a date) as text."""
    seconds = value.isascii() and value.isdecimal()
    return not seconds, int(value) if seconds else 0, value


def retry_after_line(outcomes: Iterable[Outcome]) -> str:
    seen = Counter(outcome.retry_after for outcome in outcomes if outcome.retry_after is not None)
    shown = ", ".join(f"{value} × {seen[value]:,}" for value in sorted(seen, key=_seconds_first))
    return f"Retry-After seen: {shown or 'none'}"


# --- the outcomes by pace (4.2 D27) -------------------------------------------------------------

_ANSWERED, _REFUSED, _SKIPPED = "answered", "refused", "skipped"


def _ended(outcome: Outcome) -> str:
    """How the fill counts *outcome*: refused (a 429 or 5xx, or anything raised, a body that
    failed partway included), answered (a 2xx), or skipped (a search's 404, a redirect's hop)."""
    status = outcome.status or 0
    if outcome.error is not None or status == 429 or status >= 500:
        return _REFUSED
    return _ANSWERED if 200 <= status < 300 else _SKIPPED


@dataclass(frozen=True)
class PaceLine:
    """One pace's requests, how they ended, and those made right after an answer."""

    requests: int
    answered: int
    refused: int
    skipped: int
    after_answer: int  # the request before it in the run, at either pace, was answered
    after_answer_refused: int

    @property
    def d14(self) -> D14Line:
        return d14(requests=self.requests, refused=self.refused, skipped=self.skipped)


def _lines_by[K](
    outcomes: Iterable[Outcome], key: Callable[[Outcome], K | None]
) -> dict[K, PaceLine]:
    """Each *key*'s sums, in the order the keys first went out, from a run's outcomes in the order
    they went out. A request is right after an answer when the one before it in the run was
    answered, whatever its key; an outcome with no key counts as the one before, in no line."""
    counts: dict[K, Counter[str]] = {}
    before: str | None = None
    for outcome in outcomes:
        ended = _ended(outcome)
        found = key(outcome)
        if found is not None:
            sums = counts.setdefault(found, Counter())
            sums[ended] += 1
            if before == _ANSWERED:
                sums["after_answer"] += 1
                if ended == _REFUSED:
                    sums["after_answer_refused"] += 1
        before = ended
    return {
        found: PaceLine(
            requests=sums[_ANSWERED] + sums[_REFUSED] + sums[_SKIPPED],
            answered=sums[_ANSWERED],
            refused=sums[_REFUSED],
            skipped=sums[_SKIPPED],
            after_answer=sums["after_answer"],
            after_answer_refused=sums["after_answer_refused"],
        )
        for found, sums in counts.items()
    }


def pace_lines(outcomes: Iterable[Outcome]) -> dict[float, PaceLine]:
    """Each pace's sums, lowest pace first (``_lines_by``)."""
    return dict(sorted(_lines_by(outcomes, lambda outcome: outcome.pace).items()))


def _share(part: int, whole: int) -> str:
    return f" ({part / whole:.0%})" if whole else ""


def _pace_line(pace: float, line: PaceLine) -> str:
    d14_line = line.d14
    per = d14_line.per_answer
    per_answer = "no answer" if per is None else f"{per:.2f} requests an answer"
    return (
        f"pace {pace:g} s: {line.requests:,} request{'' if line.requests == 1 else 's'},"
        f" {line.answered:,} answered, {line.refused:,} refused, {line.skipped:,} skipped;"
        f" right after an answer: {line.after_answer:,}, of them refused"
        f" {line.after_answer_refused:,}{_share(line.after_answer_refused, line.after_answer)};"
        f" D14: {per_answer} (line {REQUESTS_PER_ANSWER}),"
        f" {d14_line.refused_share:.0%} refused (line {REFUSED_SHARE:.0%})"
    )


def pace_report(outcomes: Iterable[Outcome]) -> list[str]:
    """A line a pace, numbers only: the coordinator reads them, and Lance decides whether 1.5 s
    stays (4.1 D21, D22)."""
    lines = pace_lines(outcomes)
    return [_pace_line(pace, line) for pace, line in lines.items()] or ["by pace: none"]


# --- the sums by tries (4.1 D23; 4.2 D28) -------------------------------------------------------


@dataclass(frozen=True)
class BatchRow:
    """A batch the run made: its calls' tries, and its last row (the run's counts so far)."""

    attempts: int
    progress: Mapping[str, Any]


@dataclass(frozen=True)
class TriesLine:
    """One side's sums: from its batches' rows, its requests, answers, refusals, skips, calls,
    failed calls and minutes; from the outcomes, its requests right after a refusal."""

    requests: int
    answered: int
    refused: int
    skipped: int
    calls: int
    failed_calls: int  # calls whose every try was refused
    minutes: float
    after_refusal: int  # 1 try: the next key's request after a refusal; 3: the same key's next
    after_refusal_refused: int

    @property
    def per_minute(self) -> float | None:
        """Answers a minute: 4.1 D23's keep rule reads them."""
        return self.answered / self.minutes if self.minutes > 0 else None


_ROW_SUMS = ("calls", "failed", "skipped", "requests", "minutes")


def _row_sums(progress: Mapping[str, Any]) -> dict[str, float]:
    """A batch's last row's run counts so far, summed over the tiers."""

    def total(name: str) -> float:
        return float(sum(int(n) for n in (progress.get(name) or {}).values()))

    return {
        "calls": total("calls"),
        "failed": total("failed"),
        "skipped": total("skipped"),
        "requests": float(progress.get("requests") or 0),
        "minutes": float(progress.get("minutes") or 0.0),
    }


def _sums_by_side(batches: Iterable[BatchRow]) -> dict[int, dict[str, float]]:
    """Each side's sums: each batch's last row less the one before it in the run."""
    sides: dict[int, dict[str, float]] = {}
    before = dict.fromkeys(_ROW_SUMS, 0.0)
    for batch in batches:
        now = _row_sums(batch.progress)
        side = sides.setdefault(batch.attempts, dict.fromkeys(_ROW_SUMS, 0.0))
        for name in _ROW_SUMS:
            side[name] += now[name] - before[name]
        before = now
    return sides


def _retried(outcome: Outcome) -> bool:
    """tenacity tries again after a 429 or a 5xx with nothing raised (``_is_transient_mb_error``),
    never after a timeout, a network error or a body that failed partway."""
    status = outcome.status or 0
    return outcome.error is None and (status == 429 or status >= 500)


def _after_refusal(outcomes: Iterable[Outcome]) -> dict[int, Counter[str]]:
    """Each side's requests right after a refusal, and those refused: on a side of one try, a
    request whose request before it in the run was refused; on a side of more, a call's next try
    (the request before it the same side's, retried, and short of its call's tries)."""
    counts: dict[int, Counter[str]] = {}
    before: Outcome | None = None
    tried = 0  # the try *before* was, of its call
    for outcome in outcomes:
        attempts = outcome.attempts
        retry = (
            before is not None
            and attempts is not None
            and before.attempts == attempts
            and _retried(before)
            and tried < attempts
        )
        if attempts is not None:
            sums = counts.setdefault(attempts, Counter())
            follows = retry if attempts > 1 else before is not None and _ended(before) == _REFUSED
            if follows:
                sums["after"] += 1
                if _ended(outcome) == _REFUSED:
                    sums["refused"] += 1
        tried = tried + 1 if retry else 1
        before = outcome
    return counts


def tries_lines(outcomes: Iterable[Outcome], batches: Iterable[BatchRow]) -> dict[int, TriesLine]:
    """Each side's sums, fewest tries first: from the batch rows, and from a run's outcomes in
    the order they went out. A call answered on a later try is one answer: answered = calls -
    failed - skipped, refused = requests - answered - skipped (``plan_run`` plans no cached key).
    A batch that left no row (failed or killed) counts in no side's sums or minutes; an outcome
    with no tries counts as the one before, in no side."""
    sums = _sums_by_side(batches)
    after = _after_refusal(outcomes)
    lines: dict[int, TriesLine] = {}
    for attempts in sorted(sums.keys() | after.keys()):
        side = sums.get(attempts, dict.fromkeys(_ROW_SUMS, 0.0))
        calls, failed, skipped = int(side["calls"]), int(side["failed"]), int(side["skipped"])
        requests = int(side["requests"])
        answered = calls - failed - skipped
        follows = after.get(attempts, Counter())
        lines[attempts] = TriesLine(
            requests=requests,
            answered=answered,
            refused=requests - answered - skipped,
            skipped=skipped,
            calls=calls,
            failed_calls=failed,
            minutes=round(side["minutes"], 1),  # the rows' minutes are tenths
            after_refusal=follows["after"],
            after_refusal_refused=follows["refused"],
        )
    return lines


def _tries(attempts: int) -> str:
    return f"{attempts} {'try' if attempts == 1 else 'tries'}"


def _counted_as(n: int, what: str) -> str:
    return f"{n:,} {what}{'' if n == 1 else 's'}"


def _per_minute(line: TriesLine) -> str:
    per = line.per_minute
    return "no minutes" if per is None else f"{per:.2f}"


def _tries_line(attempts: int, line: TriesLine) -> str:
    follows = (
        "the next key's request, after the 10 s pause"
        if attempts == 1
        else "the same key's next try, after 2 s"
    )
    per = "no minutes" if line.per_minute is None else f"{_per_minute(line)} answers a minute"
    return (
        f"{_tries(attempts)}: {_counted_as(line.requests, 'request')}, {line.answered:,} answered,"
        f" {line.refused:,} refused, {line.skipped:,} skipped; {_counted_as(line.calls, 'call')},"
        f" {line.failed_calls:,} failed (every try refused); {line.minutes:.1f} batch minutes,"
        f" {per}; right after a refusal ({follows}): {line.after_refusal:,}, of them refused"
        f" {line.after_refusal_refused:,}{_share(line.after_refusal_refused, line.after_refusal)}"
    )


def tries_report(outcomes: Iterable[Outcome], batches: Iterable[BatchRow]) -> list[str]:
    """4.1 D23's keep rule's line (answers a minute, a side), then a line a side, numbers only:
    the coordinator reads them, and Lance decides whether the retry stays."""
    lines = tries_lines(outcomes, batches)
    if not lines:
        return ["by tries: none"]
    keep = ", ".join(f"{_tries(attempts)} {_per_minute(line)}" for attempts, line in lines.items())
    return [
        f"answers a minute (4.1 D23's keep rule: more): {keep}",
        *(_tries_line(attempts, line) for attempts, line in lines.items()),
    ]


# --- the outcomes by tag (4.1 D24; 4.2 D29) -----------------------------------------------------


def _agent_order(agent: str) -> int:
    """Where *agent* comes in the tag lines: the alternation's order, any other last."""
    known = ALTERNATING_AGENTS
    return known.index(agent) if agent in known else len(known)


def agent_lines(outcomes: Iterable[Outcome]) -> dict[str, PaceLine]:
    """Each tag's sums, the new one first, counted as the pace lines count them."""
    lines = _lines_by(outcomes, lambda outcome: outcome.agent)
    return dict(sorted(lines.items(), key=lambda item: _agent_order(item[0])))


def _pair(outcome: Outcome) -> tuple[int, str] | None:
    """*outcome*'s tries and tag, or None when it lacks either."""
    if outcome.attempts is None or outcome.agent is None:
        return None
    return outcome.attempts, outcome.agent


def pair_lines(outcomes: Iterable[Outcome]) -> dict[tuple[int, str], PaceLine]:
    """Each (tries, tag) pair's sums in the cycle's order: (1 try, new), (3 tries, new), (1 try,
    old), (3 tries, old); counted as the pace lines count them."""
    lines = _lines_by(outcomes, _pair)
    return dict(sorted(lines.items(), key=lambda item: (_agent_order(item[0][1]), item[0][0])))


def _tag_line(label: str, line: PaceLine) -> str:
    return (
        f"{label}: {_counted_as(line.requests, 'request')}, {line.answered:,} answered,"
        f" {line.refused:,} refused, {line.skipped:,} skipped; right after an answer:"
        f" {line.after_answer:,}, of them refused"
        f" {line.after_answer_refused:,}{_share(line.after_answer_refused, line.after_answer)}"
    )


def agent_report(outcomes: Iterable[Outcome], *, crossed: bool) -> list[str]:
    """The two tags, then a line a tag, then, *crossed* with the tries, a line a pair, numbers
    only: the coordinator reads them, and Lance reads whether the tag matters (4.1 D24)."""
    seen = list(outcomes)
    tags = agent_lines(seen)
    if not tags:
        return ["by tag: none"]
    named = ", ".join(f"{tag} {AGENTS[tag]}" for tag in ALTERNATING_AGENTS)
    printed = [f"tags (4.1 D24): {named}"]
    printed += [_tag_line(f"tag {tag}", line) for tag, line in tags.items()]
    if crossed:
        printed += [
            _tag_line(f"{_tries(attempts)}, tag {tag}", line)
            for (attempts, tag), line in pair_lines(seen).items()
        ]
    return printed


# --- the outcomes by wait (4.1 D26; 4.2 D30) ----------------------------------------------------


@dataclass(frozen=True)
class WaitLine:
    """One wait rule's sums: the requests its batches sent and how they ended, and the requests
    right after one of its refusals (its wait before them), all of them and after 2 or more
    refusals in a row, and how many of each were refused."""

    requests: int
    answered: int
    refused: int
    skipped: int
    after_refusal: int  # the request before it in the run was refused, in a batch of this rule
    after_refusal_refused: int
    after_two: int  # of those, after 2 or more refusals in a row, where the rules' waits differ
    after_two_refused: int


def _wait_order(wait: str) -> int:
    """Where *wait* comes in the wait lines: the alternation's order, any other last."""
    known = ALTERNATING_WAITS
    return known.index(wait) if wait in known else len(known)


def wait_lines(outcomes: Iterable[Outcome]) -> dict[str, WaitLine]:
    """Each wait rule's sums, fixed first, from a run's outcomes in the order they went out. A
    request right after a refusal counts on the side of the refused request, whose batch picked
    the wait before it. An answer ends refusals in a row; a skip is no refusal and ends none, as
    the fill counts its failed calls in a row. An outcome with no rule counts as the one before,
    in no side."""
    counts: dict[str, Counter[str]] = {}
    before: Outcome | None = None
    in_a_row = 0  # refusals in a row, up to and including *before*
    for outcome in outcomes:
        ended = _ended(outcome)
        if outcome.wait is not None:
            counts.setdefault(outcome.wait, Counter())[ended] += 1
        if before is not None and before.wait is not None and _ended(before) == _REFUSED:
            sums = counts.setdefault(before.wait, Counter())
            refused = int(ended == _REFUSED)
            sums["after"] += 1
            sums["after_refused"] += refused
            if in_a_row >= 2:
                sums["after_two"] += 1
                sums["after_two_refused"] += refused
        if ended == _REFUSED:
            in_a_row += 1
        elif ended == _ANSWERED:
            in_a_row = 0
        before = outcome
    ordered = sorted(counts.items(), key=lambda item: _wait_order(item[0]))
    return {
        wait: WaitLine(
            requests=sums[_ANSWERED] + sums[_REFUSED] + sums[_SKIPPED],
            answered=sums[_ANSWERED],
            refused=sums[_REFUSED],
            skipped=sums[_SKIPPED],
            after_refusal=sums["after"],
            after_refusal_refused=sums["after_refused"],
            after_two=sums["after_two"],
            after_two_refused=sums["after_two_refused"],
        )
        for wait, sums in ordered
    }


def _wait_line(wait: str, line: WaitLine) -> str:
    return (
        f"wait {wait}: {_counted_as(line.requests, 'request')}, {line.answered:,} answered,"
        f" {line.refused:,} refused, {line.skipped:,} skipped; right after a refusal:"
        f" {line.after_refusal:,}, of them refused {line.after_refusal_refused:,}"
        f"{_share(line.after_refusal_refused, line.after_refusal)}; after 2 or more in a row:"
        f" {line.after_two:,}, of them refused {line.after_two_refused:,}"
        f"{_share(line.after_two_refused, line.after_two)}"
    )


def wait_report(outcomes: Iterable[Outcome]) -> list[str]:
    """4.1 D26's keep rule's line (refused right after a refusal, a side), then a line a side,
    numbers only: the coordinator reads them, and Lance decides whether growing stays."""
    lines = wait_lines(outcomes)
    if not lines:
        return ["by wait: none"]
    keep = ", ".join(
        f"{wait} {line.after_refusal_refused:,} of {line.after_refusal:,}"
        f"{_share(line.after_refusal_refused, line.after_refusal)}"
        for wait, line in lines.items()
    )
    return [
        f"refused right after a refusal (4.1 D26's keep rule: fewer): {keep}",
        *(_wait_line(wait, line) for wait, line in lines.items()),
    ]


def _exists(path: Path) -> str:
    return f"--outcomes {path} already exists: a run's outcomes go in a new file"


def open_outcomes(path: Path) -> TextIO:
    """*path*, made for a run's outcomes: one that exists is refused, so no run's records are
    written over."""
    try:
        return path.open("x", encoding="utf-8", newline="\n")
    except FileExistsError:
        raise SystemExit(_exists(path)) from None


@contextmanager
def _outcomes_log(path: Path | None) -> Iterator[TextIO | None]:
    if path is None:
        yield None
        return
    with open_outcomes(path) as log:
        yield log


# --- zero checks --------------------------------------------------------------------------------


class _Tiered(Protocol):
    @property
    def tier(self) -> FillTier: ...


def _counted(calls: Counter[FillTier]) -> str:
    return ", ".join(
        f"{calls[tier]:,} {tier.value} call{'' if calls[tier] == 1 else 's'}"
        for tier in FillTier
        if calls[tier] > 0
    )


def refuse_zeroed_plan(plan: Iterable[_Tiered], zeroed: Collection[FillTier]) -> None:
    """A plan holding any *zeroed* tier's call is refused."""
    held = Counter(call.tier for call in plan if call.tier in zeroed)
    if held:
        raise ZeroedTierError(f"the plan holds {_counted(held)}, of tiers held at 0")


def refuse_zeroed_calls(progress: Mapping[str, Any], zeroed: Collection[FillTier]) -> None:
    """A batch whose run has made any *zeroed* tier's call stops the run."""
    calls = progress.get("calls") or {}
    made = Counter({tier: int(calls.get(tier.value, 0)) for tier in zeroed})
    if any(made.values()):
        raise ZeroedTierError(f"the run made {_counted(made)}, of tiers held at 0")


# --- the tail's ledger (D23) --------------------------------------------------------------------


@dataclass(frozen=True)
class TailLedger:
    used: int  # as the tail's cap counts it (4.1 D23)
    uncounted_batches: int  # failed batches that kept no counts, counted at their bound
    requests: int = 0  # the tail's requests, every try (4.1 D23)


def _tail(row: Mapping[str, Any], key: str) -> int:
    """The tail's *key* count on *row*, or its calls on a row from before 4.1 D23 (one try made
    a call one request, counted 1)."""
    counts = row[key] if key in row else row.get("calls")
    return int((counts or {}).get(FillTier.TAIL.value, 0))


def tail_ledger(rows: Iterable[Mapping[str, Any]], *, batch_calls: int) -> TailLedger:
    """The tail's count so far, from the fill's progress rows (task type and status, with
    progress_data's keys); other tasks' rows count for nothing. Beside it, the tail's requests
    (4.1 D23): each run's largest on its rows, summed."""
    largest: dict[str, int] = {}
    requests: dict[str, int] = {}
    in_flight: dict[str, int] = {}  # a killed run's call in flight: the most it can count
    bounded = uncounted = 0
    for row in rows:
        if row.get("task_type") != FILL:
            continue
        finished = row.get("status") == TaskStatus.COMPLETED.value
        run = row.get("run_started_at")
        if run is None:
            if not finished:
                processed = row.get("processed")
                bounded += (
                    batch_calls if processed is None else min(int(processed) + 1, batch_calls)
                )
                uncounted += 1
            continue
        key = str(run)
        largest[key] = max(largest.get(key, 0), _tail(row, "counted"))
        requests[key] = max(requests.get(key, 0), _tail(row, "requested"))
        if not finished:
            most = MOST_TRIES if "counted" in row else 1
            in_flight[key] = max(in_flight.get(key, 0), most)
    return TailLedger(
        sum(largest.values()) + sum(in_flight.values()) + bounded,
        uncounted,
        sum(requests.values()),
    )


# --- the report's sums (D14) --------------------------------------------------------------------


@dataclass(frozen=True)
class D14Line:
    """Requests against answers: an answer is a request neither refused nor skipped."""

    requests: int
    refused: int
    skipped: int

    @property
    def answered(self) -> int:
        return self.requests - self.refused - self.skipped

    @property
    def per_answer(self) -> float | None:
        return self.requests / self.answered if self.answered > 0 else None

    @property
    def refused_share(self) -> float:
        return self.refused / self.requests if self.requests else 0.0

    @property
    def needs_a_look(self) -> bool:
        if not self.requests:
            return False
        per_answer = self.per_answer
        too_many = per_answer is None or per_answer > REQUESTS_PER_ANSWER
        return too_many or self.refused_share > REFUSED_SHARE


def d14(*, requests: int, refused: int, skipped: int) -> D14Line:
    return D14Line(requests=requests, refused=refused, skipped=skipped)


def tier_requests(calls: Mapping[str, int], *, requests: int) -> dict[str, int] | None:
    """Each tier's requests: its calls while every call made one request (one attempt a call, so
    a call short of a request was answered from cache); unknown (None) once one wasn't."""
    return dict(calls) if sum(calls.values()) == requests else None


def minutes_at_the_clock(requests: int) -> float:
    """How long *requests* take at the machine-wide clock's 1.1 s."""
    return requests * CADENCE_S / 60


@dataclass(frozen=True)
class TierLine:
    calls: int
    refused: int
    skipped: int
    requests: int | None  # None: the run's split by tier is unknown
    from_cache: int | None


@dataclass(frozen=True)
class WorkLeft:
    keys: int
    requests: int

    @property
    def minutes(self) -> float:
        return minutes_at_the_clock(self.requests)


@dataclass(frozen=True)
class Report:
    last: dict[str, Any]  # the latest fill row: status, and its progress_data
    tiers: dict[str, TierLine]  # the latest run's, as its latest counted row holds them
    requests: int | None
    from_cache: int | None
    d14: dict[str, D14Line]  # "run", then each tier that made calls (while the split is known)
    cache_added: dict[str, int]  # mb_cache rows written since the run started, by key prefix
    tail_used: int
    tail_requests: int  # the tail's requests, every try (4.1 D23)
    tail_left: int
    uncounted_batches: int
    work_left: dict[str, WorkLeft]


# --- reading the copy ---------------------------------------------------------------------------


def _fill_rows(conn: Conn) -> list[dict[str, Any]]:
    """The fill's progress rows, oldest first: their progress_data's keys, task id, task type
    and status."""
    rows = conn.execute(
        """SELECT task_id, task_type, status, progress_data FROM progress_tracking
           WHERE task_type = %s ORDER BY started_at, updated_at, task_id""",
        (FILL,),
    ).fetchall()
    return [
        {
            **dict(row["progress_data"] or {}),
            "task_id": row["task_id"],
            "task_type": row["task_type"],
            "status": row["status"],
        }
        for row in rows
    ]


def _counts(row: Mapping[str, Any], name: str) -> dict[str, int]:
    found = row.get(name) or {}
    return {tier.value: int(found.get(tier.value, 0)) for tier in FillTier}


def run_refused(*, requests: int, calls: int, failed: int) -> int:
    """The run's refused requests: its failed calls' last tries, and every request past one a
    call (a retried try, refused, 4.1 D23), when its requests exceed its calls. A call answered
    from cache makes no request, so with fewer requests than calls only the failed calls count."""
    return failed + max(0, requests - calls)


def _run_lines(row: Mapping[str, Any]) -> tuple[dict[str, TierLine], dict[str, D14Line]]:
    """A run's tier lines and D14's lines, from its latest counted row."""
    calls, failed = _counts(row, "calls"), _counts(row, "failed")
    skipped = _counts(row, "skipped")
    requests = row.get("requests")
    split = None if requests is None else tier_requests(calls, requests=int(requests))
    tiers = {
        tier: TierLine(
            calls=calls[tier],
            refused=failed[tier],
            skipped=skipped[tier],
            requests=None if split is None else split[tier],
            from_cache=None if split is None else calls[tier] - split[tier],
        )
        for tier in calls
    }
    lines: dict[str, D14Line] = {}
    if requests is not None:
        refused = run_refused(
            requests=int(requests), calls=sum(calls.values()), failed=sum(failed.values())
        )
        lines["run"] = d14(requests=int(requests), refused=refused, skipped=sum(skipped.values()))
    for tier, line in tiers.items():
        if line.calls and line.requests is not None:
            lines[tier] = d14(requests=line.requests, refused=line.refused, skipped=line.skipped)
    return tiers, lines


def _cache_added(conn: Conn, since: str | None) -> dict[str, int]:
    if since is None:
        return {}
    rows = conn.execute(
        """SELECT split_part(cache_key, ':', 1) AS prefix, count(*) AS n FROM mb_cache
           WHERE cached_at >= %s GROUP BY 1 ORDER BY 1""",
        (datetime.fromisoformat(since),),
    ).fetchall()
    return {str(row["prefix"]): int(row["n"]) for row in rows}


def _work_left(conn: Conn) -> dict[str, WorkLeft]:
    """Each tier's work left: the fill's own plan for a fresh run with no caps (a query)."""
    settings = get_settings()
    repos = RepositoryFactory(conn)
    sources = fill_service.FillSources(
        work=repos.cache_fill_work,
        cache=repos.musicbrainz_cache,
        write_aliases=fill_service.alias_writer(repos.artists, repos.artist_names),
        write_work_links=fill_service.work_link_writer(
            repos.musicbrainz_cache, settings.mb_cache_ttl_days
        ),
        name_max_len=settings.broadcast_name_max_len,
    )
    uncapped = replace(FILL_LIMITS, caps=MappingProxyType({}))
    plan = fill_service.plan_run(sources, FillRun.start(datetime.now(UTC)), uncapped)
    keys: Counter[FillTier] = Counter()
    calls: Counter[FillTier] = Counter()
    for call in plan:
        keys[call.tier] += len(call.keys)
        calls[call.tier] += 1
    return {tier.value: WorkLeft(keys=keys[tier], requests=calls[tier]) for tier in FillTier}


def _from_cache(calls: int, requests: Any) -> int | None:
    """The run's calls answered from cache: unknown (None) with no requests on its row, or once
    its requests exceed its calls (a retried try hides a cached call, 4.1 D23)."""
    if requests is None or int(requests) > calls:
        return None
    return calls - int(requests)


def read_report(dsn: str) -> Report:
    """The copy's report, from one read-only snapshot: nothing is written."""
    with gate_common.snapshot_read(dsn) as conn:
        conn.execute("SET search_path TO public, pg_catalog")
        rows = _fill_rows(conn)
        counted = next((r for r in reversed(rows) if "run_started_at" in r and "calls" in r), {})
        cache_added = _cache_added(conn, counted.get("run_started_at"))
        work_left = _work_left(conn)
    tiers, lines = _run_lines(counted)
    requests = counted.get("requests")
    calls = sum(line.calls for line in tiers.values())
    ledger = tail_ledger(rows, batch_calls=FILL_LIMITS.batch_calls)
    return Report(
        last=rows[-1] if rows else {},
        tiers=tiers,
        requests=None if requests is None else int(requests),
        from_cache=_from_cache(calls, requests),
        d14=lines,
        cache_added=cache_added,
        tail_used=ledger.used,
        tail_requests=ledger.requests,
        tail_left=max(0, D4_TAIL_TOTAL - ledger.used),
        uncounted_batches=ledger.uncounted_batches,
        work_left=work_left,
    )


def _running(dsn: str) -> list[dict[str, Any]]:
    """The fill's RUNNING rows: a run in progress, or one a Ctrl-C left behind."""
    with gate_common.snapshot_read(dsn) as conn:
        return [r for r in _fill_rows(conn) if r["status"] == TaskStatus.RUNNING.value]


def _ledger(dsn: str) -> TailLedger:
    with gate_common.snapshot_read(dsn) as conn:
        return tail_ledger(_fill_rows(conn), batch_calls=FILL_LIMITS.batch_calls)


# --- printing -----------------------------------------------------------------------------------

_LAST_ROW = ("status", "detail", "ended", "cut_off", "failed_calls", "warning", "error")


def _number(value: int | None) -> str:
    return "?" if value is None else f"{value:,}"


def _print_tiers(report: Report) -> None:
    print(f"{'tier':<14}{'calls':>8}{'refused':>9}{'skipped':>9}{'requests':>10}{'from cache':>12}")
    for tier, line in report.tiers.items():
        print(
            f"{tier:<14}{line.calls:>8,}{line.refused:>9,}{line.skipped:>9,}"
            f"{_number(line.requests):>10}{_number(line.from_cache):>12}"
        )
    print(f"run: {_number(report.requests)} requests, {_number(report.from_cache)} from cache")


def _print_d14(lines: Mapping[str, D14Line]) -> None:
    if "run" not in lines:
        print("D14: the run's requests are not on its row")
    for name, line in lines.items():
        per = "no answer" if line.per_answer is None else f"{line.per_answer:.2f}"
        verdict = "needs a look" if line.needs_a_look else "holds"
        print(
            f"D14 {name}: {line.requests:,} requests, {line.answered:,} answered, {per} requests"
            f" an answer (line {REQUESTS_PER_ANSWER}), {line.refused_share:.0%} refused (line"
            f" {REFUSED_SHARE:.0%}): {verdict}"
        )


def print_report(report: Report, copy: str) -> None:
    print(f"report on {copy}")
    shown = {key: report.last[key] for key in _LAST_ROW if key in report.last}
    print(f"the last fill row: {shown or 'none on this copy'}")
    _print_tiers(report)
    _print_d14(report.d14)
    added = ", ".join(f"{prefix} {n:,}" for prefix, n in report.cache_added.items()) or "none"
    print(f"mb_cache rows written since the run started, by key prefix: {added}")
    bound = report.uncounted_batches
    note = f"; failed batches counted at their bound: {bound:,}" if bound else ""
    print(
        f"the tail (D23): {report.tail_used:,} of {D4_TAIL_TOTAL:,} used on this copy,"
        f" {report.tail_left:,} left ({report.tail_requests:,} requests; a call counts 1, or 3 if"
        f" it took 3 tries{note})"
    )
    print("work left (keys, requests, at most minutes at the 1.1 s clock):")
    for tier, left in report.work_left.items():
        print(f"  {tier}: {left.keys:,} keys, {left.requests:,} requests, {left.minutes:,.1f} min")
    _print_live_work(report)


def _print_live_work(report: Report) -> None:
    """What a live run still has to do (D11's "N requests, at most M minutes"): payoff, the tail
    up to what is left of it, and aliases."""
    work = report.work_left
    tail = min(work[FillTier.TAIL.value].requests, report.tail_left)
    requests = work[FillTier.PAYOFF.value].requests + tail + work[FillTier.ALIASES.value].requests
    print(
        f"a live run's work left (payoff, the tail up to its {report.tail_left:,} left,"
        f" aliases): {requests:,} requests, at most {minutes_at_the_clock(requests):,.1f} minutes"
    )


def _growing_steps(limits: FillLimits) -> str:
    """The waits a growing rule takes before *limits*' cut-off: "10, 20, 40, 80 s" at D10's."""
    grows = replace(limits, pause_grows=True)
    steps = ", ".join(f"{grows.pause_after(n):.0f}" for n in range(1, limits.cutoff))
    return f"{steps} s"


def _pause(limits: FillLimits, *, alternate: bool) -> str:
    """The wait after a refusal as the caps line names it: *limits*' own rule, or the
    alternation of both (4.2 D30)."""
    fixed = f"a fixed {limits.pause_seconds:.0f} s"
    growing = f"a growing {_growing_steps(limits)}"
    if alternate:
        return f"alternating {fixed} / {growing} pause by batch"
    return f"{growing} pause" if limits.pause_grows else f"a {limits.pause_seconds:.0f} s pause"


def limits_line(
    limits: FillLimits,
    *,
    alternate: bool,
    alternate_retry: bool = False,
    alternate_agent: bool = False,
    alternate_wait: bool = False,
) -> str:
    """The run's caps and batch rules, its pace, tries and pause named, or their alternation,
    and the tag's alternation when it alternates (4.2 D27, D28, D29, D30)."""
    caps = ", ".join(
        f"{tier.value} {'uncapped' if limits.cap(tier) is None else f'{limits.cap(tier):,}'}"
        for tier in FillTier
    )
    paces = " / ".join(f"{pace:g} s" for pace in ALTERNATING_PACES)
    pace = f"alternating {paces} by batch" if alternate else f"a {limits.pace_seconds:g} s pace"
    each = " / ".join(_tries(attempts) for attempts in ALTERNATING_ATTEMPTS)
    tries = f"alternating {each} by batch" if alternate_retry else f"{limits.attempts} attempt"
    line = (
        f"caps: {caps}; a batch {limits.batch_calls} calls or {limits.batch_seconds:.0f} s,"
        f" cut-off {limits.cutoff}, {tries}, {_pause(limits, alternate=alternate_wait)}, {pace},"
        f" {limits.run_minutes:.0f} minutes a run"
    )
    if not alternate_agent:
        return line
    cycle = len(ALTERNATING_ATTEMPTS) * len(ALTERNATING_AGENTS)
    tags = (
        ", ".join(batch_agent(n, alternate=True, crossed=True) for n in range(1, cycle + 1))
        if alternate_retry
        else " / ".join(ALTERNATING_AGENTS)
    )
    return f"{line}; the User-Agent alternating {tags} by batch"


def _did_not_start(running: Sequence[Mapping[str, Any]]) -> str:
    rows = ", ".join(
        f"{row['task_id']} (run {row.get('run_started_at')}, tail"
        f" {int((row.get('calls') or {}).get(FillTier.TAIL.value, 0)):,})"
        for row in running
    )
    task_id = running[0]["task_id"] if len(running) == 1 else "<id>"
    return (
        f"did not start: a fill batch is RUNNING on the copy: {rows}.\n"
        "A run stopped with Ctrl-C leaves its batch's row RUNNING, and nothing sweeps the copy.\n"
        "If no fill is running, mark that row failed (UPDATE progress_tracking SET status ="
        f" 'failed' WHERE task_id = '{task_id}'): its counts stay in the tail's ledger, with the\n"
        "most a call can count for the call it killed. A DELETE would drop its calls, and marking"
        " it completed that call's."
    )


# --- the run, in process ------------------------------------------------------------------------


@dataclass
class _Capture:
    """What the run handed on: the batches it queued, its re-checks, anything else kept off."""

    batches: list[Any] = field(default_factory=list)
    rechecks: list[list[str]] = field(default_factory=list)
    kept_off: list[str] = field(default_factory=list)
    progress: dict[str, Any] = field(default_factory=dict)  # the last batch's last row
    rows: list[BatchRow] = field(default_factory=list)  # each batch that ended: tries, last row

    def enqueue(self, task: Any) -> None:
        name = str(getattr(task, "name", task)).rsplit(".", 1)[-1]
        if name == BATCH_TASK:
            self.batches.append(task)
        else:
            self.kept_off.append(name)
            print(f"kept off the queue: {name}")

    def pending(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        return list(self.batches)

    def scheduled(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        """Huey's schedule as the run sees it: empty, every batch captured above (AUD-R106)."""
        return []

    def recheck(self, names: Sequence[str]) -> None:
        self.rechecks.append(list(names))


@contextmanager
def _in_process(
    limits: FillLimits, zeroed: frozenset[FillTier], capture: _Capture
) -> Iterator[None]:
    """The fill's tasks on *limits*, each batch's plan and counts checked against *zeroed*, every
    hand-off captured; all put back after."""
    from backend.tasks import cache_fill_tasks
    from backend.tasks.huey_app import huey

    # The service's own functions: the ones the task module imported, and patched here.
    real_plan, real_batch = fill_service.plan_run, fill_service.run_batch

    def checked_plan(
        sources: fill_service.FillSources,
        run: FillRun,
        plan_limits: FillLimits,
        *,
        statuses: tuple[MatchStatus, ...] = ARTIST_UNDECIDED_STATUSES,
    ) -> list[fill_service.FillCall]:
        # The task passes the names it searches (COST-1: pending ones too while the gate fails).
        plan = real_plan(sources, run, plan_limits, statuses=statuses)
        refuse_zeroed_plan(plan, zeroed)
        return plan

    def checked_batch(
        plan: Sequence[fill_service.FillCall],
        run: FillRun,
        batch_limits: FillLimits,
        ports: fill_service.BatchPorts,
    ) -> fill_service.BatchOutcome:
        outcome = real_batch(plan, run, batch_limits, ports)
        capture.progress = dict(outcome.progress)
        refuse_zeroed_calls(outcome.progress, zeroed)
        return outcome

    patches: tuple[tuple[Any, str, Any], ...] = (
        (cache_fill_tasks, "FILL_LIMITS", limits),
        (cache_fill_tasks, "plan_run", checked_plan),
        (cache_fill_tasks, "run_batch", checked_batch),
        (cache_fill_tasks, "rematch_names_task", capture.recheck),
        (huey, "enqueue", capture.enqueue),
        (huey, "pending", capture.pending),
        (huey, "scheduled", capture.scheduled),
    )
    with gate_common.quiet_logging(), gate.stubbed_hand_offs(), ExitStack() as stack:
        for target, name, value in patches:
            stack.enter_context(mock.patch.object(target, name, value))
        yield


@dataclass(frozen=True)
class Alternations:
    """What a live run's batches alternate (4.2 D27, D28, D29, D30): nothing by default."""

    pace: bool = False
    retry: bool = False
    agent: bool = False
    wait: bool = False


def _print_batch(number: int, progress: Mapping[str, Any]) -> None:
    calls = sum(int(n) for n in (progress.get("calls") or {}).values())
    print(
        f"batch {number}: {progress.get('detail')}; the run so far {calls:,} calls,"
        f" {int(progress.get('requests', 0)):,} requests",
        flush=True,
    )


def _drive(
    limits: FillLimits,
    guard: RequestGuard,
    zeroed: frozenset[FillTier],
    capture: _Capture,
    alternations: Alternations,
) -> str | None:
    """The run: the start task, then each batch it queues, in turn, at its pace, tries and wait
    rule (*limits*' own, or alternating) with its tag, its hand-offs and last row into
    *capture*. A batch queued with a wait runs at once and waits out the rest itself (AUD-R106).
    Returns why it stopped short, if it did."""
    from backend.tasks import cache_fill_tasks

    with _in_process(limits, zeroed, capture), guard.installed():
        try:
            cache_fill_tasks.mb_cache_fill_task.call_local()
            if not capture.batches:
                return "did not start: the start task queued no batch (a run in progress?)"
            done = 0
            while capture.batches:
                task = capture.batches.pop(0)
                number = done + 1
                pace = batch_pace(limits, number, alternate=alternations.pace)
                attempts = batch_attempts(limits, number, alternate=alternations.retry)
                agent = batch_agent(
                    number, alternate=alternations.agent, crossed=alternations.retry
                )
                wait = batch_wait(limits, number, alternate=alternations.wait)
                guard.pace, guard.attempts, guard.wait = pace, attempts, wait
                batch_limits = replace(
                    limits,
                    pace_seconds=pace,
                    attempts=attempts,
                    pause_grows=wait == ALTERNATING_WAITS[1],
                )
                with (
                    mock.patch.object(cache_fill_tasks, "FILL_LIMITS", batch_limits),
                    mock.patch.object(mb_client, "_USER_AGENT", AGENTS[agent]),
                ):
                    cache_fill_tasks.mb_cache_fill_batch_task.call_local(*task.args, **task.kwargs)
                done += 1
                capture.rows.append(BatchRow(attempts, dict(capture.progress)))
                _print_batch(done, capture.progress)
        except (FillDriverError, MusicBrainzRefusingError, LocalSearchUnavailableError) as stop:
            return f"stopped: {stop}"
        except KeyboardInterrupt:
            print(
                "interrupted: the batch's row stays RUNNING; the next run names it (mark it failed)"
            )
            raise
    return None


def _save_rechecks(path: Path, capture: _Capture) -> None:
    names = sorted({name for names in capture.rechecks for name in names})
    doc = {
        "run_started_at": capture.progress.get("run_started_at"),
        "hand_offs": len(capture.rechecks),
        "names": names,
    }
    gate_common.write_doc(path, doc)


def _hand_over(
    guard: RequestGuard,
    capture: _Capture,
    out: Path | None,
    alternations: Alternations,
    *,
    live: bool,
) -> None:
    """What the run let out, how a live run's requests ended (by wait, tries and tag too, when it
    alternated them), and what it handed on, *out* written with the re-checks' names: after every
    run, a killed or failed one too."""
    let_through = ", ".join(f"{n:,} {kind}" for kind, n in sorted(guard.passed.items()))
    print(f"the guard let through: {let_through or 'nothing'}")
    if guard.local is not None:
        print(local_line(guard.local_outcomes))
    if live:
        print(outcomes_line(guard.outcomes))
        print(retry_after_line(guard.outcomes))
        for line in pace_report(guard.outcomes):
            print(line)
        if alternations.wait:
            for line in wait_report(guard.outcomes):
                print(line)
        if alternations.retry:
            for line in tries_report(guard.outcomes, capture.rows):
                print(line)
        if alternations.agent:
            for line in agent_report(guard.outcomes, crossed=alternations.retry):
                print(line)
    print(f"re-checks: {len(capture.rechecks):,} hand-offs, counted and not run (D24)")
    if out is not None:
        _save_rechecks(out, capture)
        print(f"re-checks' names saved to {out}")


def _local_base(bare: str, *, local_search: bool) -> str | None:
    """The local search service's base URL for a ``--local-search`` run, else None, the copy's
    effective search choice read first (AUD-R108): the flag is refused while the copy's name
    searches go to musicbrainz.org, and a run without it while they go to the local service, so a
    live run is never local, or never on the website, by surprise. Before any request."""
    endpoint = local_search_endpoint(get_settings())
    with gate_common.snapshot_read(bare) as conn:
        source = search_source(RepositoryFactory(conn).user_settings, endpoint)
    if endpoint is None or source is not MusicBrainzSource.LOCAL_DB:
        if local_search:
            raise SystemExit(
                f"--local-search: the copy's {MUSICBRAINZ_SEARCH_SOURCE_SETTING} is not local_db,"
                " so its name searches go to musicbrainz.org; choose the local search in the"
                " copy's Settings first, or run without --local-search"
            )
        return None
    if not local_search:
        raise SystemExit(
            f"the copy's {MUSICBRAINZ_SEARCH_SOURCE_SETTING} is local_db, so its name searches"
            f" go to the local search service at {endpoint.base_url}: run with --local-search,"
            " or choose musicbrainz.org in the copy's Settings first"
        )
    return endpoint.base_url


def _refuse_past_the_total(bare: str, tail: int) -> None:
    """D23: a run is refused when its ``--tail`` is more than the copy's runs left of the 4,100,
    local ones counted (D31). One that asks none of the tail never is, though local runs have
    passed the total."""
    ledger = _ledger(bare)
    left = max(0, D4_TAIL_TOTAL - ledger.used)
    if tail > left:
        raise SystemExit(
            f"--tail {tail:,} is over what is left of the tail (D23): {ledger.used:,}"
            f" of {D4_TAIL_TOTAL:,} used on this copy, {left:,} left"
        )


def _fill(bare: str, args: argparse.Namespace) -> int:
    """A live run or the smoke on the copy, then the report."""
    gate_common.point_at(bare)
    running = _running(bare)
    if running:
        print(_did_not_start(running))
        return 1
    if args.live:
        if not args.local_search:  # D31: a local run's name searches never reach the website
            _refuse_past_the_total(bare, args.tail)
        local = _local_base(bare, local_search=args.local_search)
        limits = fill_limits(FILL_LIMITS, payoff=args.payoff, tail=args.tail)
        kinds, zeroed = (LIVE_KINDS if local is None else LOCAL_LIVE_KINDS), ZEROED
    else:
        local = None
        limits = smoke_limits(FILL_LIMITS)
        kinds, zeroed = SMOKE_KINDS, frozenset(FillTier)
    print(f"{'live run' if args.live else 'smoke'} on {gate_common.dbname_of(bare)}")
    alternations = Alternations(
        pace=bool(args.alternate_pace),
        retry=bool(args.alternate_retry),
        agent=bool(args.alternate_agent),
        wait=bool(args.alternate_wait),
    )
    print(
        limits_line(
            limits,
            alternate=alternations.pace,
            alternate_retry=alternations.retry,
            alternate_agent=alternations.agent,
            alternate_wait=alternations.wait,
        )
    )
    capture = _Capture()
    with _outcomes_log(args.outcomes) as log:
        guard = RequestGuard(kinds, log=log, local=local)
        try:
            stopped = _drive(limits, guard, zeroed, capture, alternations)
        finally:
            _hand_over(guard, capture, args.out, alternations, live=args.live)
    if stopped is not None:
        print(stopped)
    print_report(read_report(bare), gate_common.dbname_of(bare))
    return 0 if stopped is None else 1


# --- the command line ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--dsn", required=True, help="the copy (its password in PGPASSWORD)")
    parser.add_argument("--live", action="store_true", help="a run: REAL MusicBrainz calls")
    parser.add_argument("--smoke", action="store_true", help="every tier at 0: no request")
    parser.add_argument("--report", action="store_true", help="read the copy, write nothing")
    parser.add_argument("--payoff", type=int, help="a live run's payoff cap")
    parser.add_argument("--tail", type=int, help="a live run's tail cap")
    parser.add_argument("--out", type=Path, help="a live run's re-checks' names (JSON)")
    parser.add_argument(
        "--outcomes", type=Path, help="a live run's request outcomes (JSON Lines, a new file)"
    )
    parser.add_argument(
        "--alternate-pace",
        action="store_true",
        help="a live run's batches alternate the pace, 1.1 s then 1.5 s (4.2 D27)",
    )
    parser.add_argument(
        "--alternate-retry",
        action="store_true",
        help="a live run's batches alternate a call's tries, 1 then the client's 3 (4.2 D28)",
    )
    parser.add_argument(
        "--alternate-agent",
        action="store_true",
        help="a live run's batches alternate the User-Agent, the new tag then the old (4.2 D29)",
    )
    parser.add_argument(
        "--alternate-wait",
        action="store_true",
        help="a live run's batches alternate the wait after a refusal, fixed, growing (4.2 D30)",
    )
    parser.add_argument(
        "--local-search",
        action="store_true",
        help="a live run's name searches go to MB_LOCAL_SEARCH_URL (AUD-R108)",
    )
    return parser


def _refuse_cap(flag: str, cap: int, ceiling: int | None, what: str) -> None:
    """Refuse a negative *cap*, or one over *ceiling* (None: no ceiling)."""
    if cap < 0:
        raise SystemExit(f"{flag} {cap}: a cap is 0 or more")
    if ceiling is not None and cap > ceiling:
        raise SystemExit(f"{flag} {cap:,} is over {ceiling:,}, {what}")


def _refuse_mode(args: argparse.Namespace) -> None:
    """One mode; caps with a live run only, and both of them, within D4's ceilings; an outcomes
    file, an alternation and the local search with a live run only, the file a new one, the
    pace's alternation alone, and the wait's alone (4.2 D30)."""
    modes = [flag for flag in ("--live", "--smoke", "--report") if getattr(args, flag[2:])]
    if len(modes) != 1:
        given = f", not {' and '.join(modes)}" if modes else " (no call without --live)"
        raise SystemExit(f"name one of --live, --smoke or --report{given}")
    extras = [
        flag
        for flag in ("--payoff", "--tail", "--out", "--outcomes")
        if getattr(args, flag[2:]) is not None
    ]
    alternated = [flag for flag in ALTERNATIONS if getattr(args, flag[2:].replace("-", "_"))]
    extras += alternated
    if args.local_search:
        extras.append("--local-search")
    if not args.live:
        if extras:
            raise SystemExit(f"{' and '.join(extras)} go with --live only")
        return
    if args.alternate_wait:
        others = [flag for flag in alternated if flag != "--alternate-wait"]
        if others:
            raise SystemExit(
                f"--alternate-wait runs alone, not with {' or '.join(others)} (4.2 D30)"
            )
    crossed = [flag for flag in ("--alternate-retry", "--alternate-agent") if flag in alternated]
    if args.alternate_pace and crossed:
        raise SystemExit(
            f"--alternate-pace runs alone, not with {' or '.join(crossed)} (4.2 D28, D29)"
        )
    if args.payoff is None or args.tail is None:
        raise SystemExit("a live run names its caps: --payoff and --tail")
    _refuse_cap("--payoff", args.payoff, PAYOFF_CEILING, "D4's payoff cap for a run")
    tail_ceiling = None if args.local_search else D4_TAIL_TOTAL  # D31
    _refuse_cap("--tail", args.tail, tail_ceiling, "D4's tail in all (D23)")
    if args.outcomes is not None and args.outcomes.exists():
        raise SystemExit(_exists(args.outcomes))


def _refuse_hold() -> None:
    """AUD-R105: while MusicBrainz's hold is longer than a turn waits out, a live run would stop
    at its first turn, so it is refused before any connection, naming the time and the file."""
    in_force = mb_clock.held()
    if in_force is not None and in_force.too_long:
        raise SystemExit(
            f"{MusicBrainzHoldError(in_force.until)}: no live run before then. The hold is "
            f"{mb_clock.hold_path()}; delete it only to clear a bogus value"
        )


def _refuse_local_url(args: argparse.Namespace) -> None:
    """AUD-R108: a ``--local-search`` run needs the driver's ``MB_LOCAL_SEARCH_URL``; refused
    without it before any connection."""
    if args.local_search and local_search_endpoint(get_settings()) is None:
        raise SystemExit(
            "--local-search needs MB_LOCAL_SEARCH_URL in the driver's .env, the local search"
            " service on this machine (such as http://127.0.0.1:5000/ws/2); it is not set"
        )


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    gate_common.require_bench(args.dsn)  # S10: before anything else
    _refuse_mode(args)
    if args.live:
        _refuse_hold()
        _refuse_local_url(args)
    with gate.password_in_env(args.dsn) as (bare,):
        if args.report:
            print_report(read_report(bare), gate_common.dbname_of(bare))
            return 0
        return _fill(bare, args)


if __name__ == "__main__":
    sys.exit(main())
