"""Phase 4.2's D4-capped cache-fill driver for the staging copy (4.2 SPEC D4, D23, D24, D25; the
4.1 SPEC's D10 to D14).

    uv run python scripts/gate_fill.py --dsn <copy> --report
    uv run python scripts/gate_fill.py --dsn <copy> --smoke
    uv run python scripts/gate_fill.py --dsn <copy> --live --payoff N --tail N [--out <file>]
        [--outcomes <file>] [--alternate-pace]

``--live`` makes REAL MusicBrainz calls: each run on Lance's own OK only. ``--report`` alone reads
the copy and writes nothing. ``--smoke`` writes one fill row and makes no request: the zero-call
step before the first live run.

- **The copy is named, never derived:** ``--dsn`` names it, and a database without "bench" is
  refused before anything else. Its password goes in PGPASSWORD for the run
  (``gate.password_in_env``); give ``--dsn`` without one and set PGPASSWORD yourself, so no
  command line carries it.
- **D4's limits:** FILL_LIMITS through ``dataclasses.replace``: C68, C18, confirmations (empty
  until 4.4) and work links at 0, payoff and the tail at the run's ``--payoff`` and ``--tail``,
  aliases uncapped, the batch rules as they are (100 calls or 110 s a batch, cut-off 5, one
  attempt, a 10 s pause, a 1.5 s pace, 120 minutes a run: D10, D11, 4.1 D21). The app's caps are
  per run, so each run names its own: payoff at most 2,600, the tail at most what is left of its
  4,100 in all (D23).
- **The pace (4.1 D21, D22; 4.2 D27):** a live run's batches take their turns on the
  machine-wide clock at FILL_LIMITS' pace, 1.5 s. Given ``--alternate-pace`` (a live run only),
  they alternate 1.1 s and 1.5 s, batch by batch, the first at 1.1 s, every other rule as D4 sets
  it: the read of whether 1.5 s is refused less right after an answer. Each batch runs on
  FILL_LIMITS with its pace put in, and each outcome records it.
- **The guard (D25):** only a name + title recording search (payoff and the tail) and an
  ``arid:`` artist alias search, on https://musicbrainz.org and as the client builds them, may go
  out. Anything else raises before it leaves, a redirect's next hop included, and the guard
  counts what it lets through. C68's search has the payoff's shape, so the guard can't see it:
  each batch's plan is checked before its first call, and its counts after its last; a zeroed
  tier's call stops the run either way.
- **The outcomes:** the fill counts a 429 or 5xx, a timeout, a network error and a dropped
  connection alike as a failed call, so the guard keeps each request's own outcome: when it went
  out (UTC), its kind, and its status code, or the class and first 200 characters of what the
  transport raised (a body that fails partway keeps its status too), and its batch's pace; a
  non-2xx one also holds its Retry-After and its body's first 200 characters. The guard reads
  each body before the client does and hands the same bytes on, so the fill reads every response
  as before, and anything raised goes on unchanged. A live run prints them counted, by status
  code then exception class, and the Retry-After values seen, right after what the guard let
  through; then a line a pace: its requests answered, refused and skipped, those right after an
  answer and how many of them were refused, and D14's two lines, numbers only. Given
  ``--outcomes``, it writes them to that file as JSON Lines, each as its request ends, so a
  killed run keeps the ones before. The file must be new: one that exists is refused before the
  run connects.
- **In process:** ``mb_cache_fill_task``, then each batch it queues, through ``call_local``,
  inside ``gate.stubbed_hand_offs`` with Huey's ``enqueue`` captured, so nothing reaches a queue.
  The run ends by the app's own limits (its 120 minutes, 5 refusals in a row); the driver has no
  timer of its own. The real client: the app's User-Agent and the machine-wide clock.
- **The re-checks (D24):** each ``rematch_names_task`` hand-off is counted and, given ``--out``,
  its names saved; none runs. The rematch is its own later step, on Lance's OK. The file is
  written however the run ends, a Ctrl-C or a failed batch too, but a run hands a tier's names
  off only as it leaves the tier: a killed run's file lacks the names of the tier it was in,
  which stay in its run state.
- **The tail's ledger (D23):** read from the copy's fill rows: each run's largest tail count,
  summed, and one more for a run that didn't end completed (killed, its last count from before
  the call in flight). A batch that failed kept no counts, so it adds its calls so far and the one
  in flight, a batch's calls at most (a whole batch when it kept nothing). It can only overcount.
  It lives on the copy: re-cloning the copy resets it.
- **A run in progress** is not started. A Ctrl-C leaves its batch's row RUNNING, and nothing
  sweeps the copy, so the refusal names the row and the safe recovery: mark it failed. Its counts
  stay in the ledger, with one more for the call it killed; a DELETE would drop them, and marking
  it completed would drop that one.
- **The report** (after each run, and alone): per tier calls, refused, skipped, requests and
  answered from cache; D14's lines (over 1.6 requests an answer, or over 40% refused, needs a
  look; a release lookup's 404 is an answer, a search's 404 is skipped); the last row's status,
  detail, cut-off, failed calls and warning; the mb_cache rows written since the run started, by
  key prefix; the tail's ledger; each tier's work left, in keys and requests, and at most how
  long that is at the 1.1 s clock (a run at the fill's 1.5 s pace takes up to 36% longer).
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
from backend.domain.cache_fill import FillRun, MusicBrainzRefusingError  # noqa: E402
from backend.domain.enums import FillTier, TaskStatus, TaskType  # noqa: E402
from backend.services import cache_fill_service as fill_service  # noqa: E402
from backend.services.cache_fill_constants import FILL_LIMITS, FillLimits  # noqa: E402
from backend.services.mb_client import _LUCENE_SPECIALS  # noqa: E402
from backend.services.mb_clock import CADENCE_S  # noqa: E402
from backend.services.repository_factory import RepositoryFactory  # noqa: E402

type Conn = psycopg.Connection[Any]

D4_TAIL_TOTAL = 4_100
"""D4, D23: the tail's searches on the copy across every fill run ("4,100 in all"), then aliases.
A different ruling is a change to this line alone."""

PAYOFF_CEILING = 2_600
"""D4: payoff's cap for one run (about 2,232 to fill)."""

ZEROED = frozenset({FillTier.C68, FillTier.C18, FillTier.CONFIRMATIONS, FillTier.WORK_LINKS})
"""D4, D25: the tiers a live run holds at 0. The smoke holds every tier at 0."""

LIVE_KINDS = frozenset({"name_title", "aliases"})
"""D25: what a live run may send: payoff's and the tail's name + title searches, and the alias
step's ``arid:`` search."""

SMOKE_KINDS: frozenset[str] = frozenset()
"""What the smoke may send: nothing."""

REQUESTS_PER_ANSWER = 1.6
REFUSED_SHARE = 0.40
"""D14's lines (the 4.1 SPEC's D10): over either, D10's pause needs a look."""

ALTERNATING_PACES = (1.1, 1.5)
"""4.2 D27: ``--alternate-pace``'s paces, in turn, batch by batch: the first batch at the old 1.1 s
(the clock's), the next at 4.1 D21's 1.5 s, and so on."""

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


EXCERPT = 200
"""An outcome keeps this many characters of an exception's message or a non-2xx body."""


@dataclass(frozen=True)
class Outcome:
    """How one request the guard let through ended: its status code, or what the transport
    raised (with the status too when a body failed partway); a non-2xx one with its Retry-After
    and its body's first characters; and the pace its batch took its turns at."""

    at: str  # when it went out, UTC ISO 8601
    kind: str
    status: int | None = None
    error: str | None = None  # the exception's class name
    message: str | None = None
    retry_after: str | None = None
    body: str | None = None
    pace: float | None = None  # its batch's pace, in seconds (4.2 D27); None when not given

    def record(self) -> dict[str, Any]:
        """The outcome as one JSON object: every field, null where it doesn't apply."""
        return asdict(self)


def _utc_now() -> datetime:
    return datetime.now(UTC)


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
    *log* too, when given, a JSON line each), stamped with *pace*, the pace of the batch in
    flight (the driver sets it before each batch); anything else raises ``OtherRequestError``
    before it leaves."""

    kinds: frozenset[str]
    passed: Counter[str] = field(default_factory=Counter)
    outcomes: list[Outcome] = field(default_factory=list)
    log: TextIO | None = None
    now: Callable[[], datetime] = field(default=_utc_now)
    pace: float | None = None

    def keep(self, outcome: Outcome) -> None:
        self.outcomes.append(outcome)
        if self.log is not None:
            self.log.write(json.dumps(outcome.record()) + "\n")
            self.log.flush()

    def check(self, request: httpx.Request) -> str:
        kind = _kind_of(request)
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
            with _InFlight(self.now().isoformat(), kind, self.keep, self.pace) as flight:
                response = send(transport, request)
                flight.heard(response)
            return response

        async def refused(_transport: httpx.AsyncHTTPTransport, request: httpx.Request) -> NoReturn:
            raise OtherRequestError(f"the guard refused an async {request.method} {request.url}")

        with (
            mock.patch.object(httpx.HTTPTransport, "handle_request", guarded),
            mock.patch.object(httpx.AsyncHTTPTransport, "handle_async_request", refused),
        ):
            yield self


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


def pace_lines(outcomes: Iterable[Outcome]) -> dict[float, PaceLine]:
    """Each pace's sums, lowest pace first, from a run's outcomes in the order they went out. A
    request is right after an answer when the one before it in the run was answered, whatever
    its pace; an outcome with no pace counts as the one before, in no line."""
    counts: dict[float, Counter[str]] = {}
    before: str | None = None
    for outcome in outcomes:
        ended = _ended(outcome)
        if outcome.pace is not None:
            sums = counts.setdefault(outcome.pace, Counter())
            sums[ended] += 1
            if before == _ANSWERED:
                sums["after_answer"] += 1
                if ended == _REFUSED:
                    sums["after_answer_refused"] += 1
        before = ended
    return {
        pace: PaceLine(
            requests=sums[_ANSWERED] + sums[_REFUSED] + sums[_SKIPPED],
            answered=sums[_ANSWERED],
            refused=sums[_REFUSED],
            skipped=sums[_SKIPPED],
            after_answer=sums["after_answer"],
            after_answer_refused=sums["after_answer_refused"],
        )
        for pace, sums in sorted(counts.items())
    }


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
    used: int
    uncounted_batches: int  # failed batches that kept no counts, counted at their bound


def tail_ledger(rows: Iterable[Mapping[str, Any]], *, batch_calls: int) -> TailLedger:
    """The tail's calls so far, from the fill's progress rows (task type and status, with
    progress_data's keys); other tasks' rows count for nothing."""
    largest: dict[str, int] = {}
    unfinished: set[str] = set()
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
        tail = int((row.get("calls") or {}).get(FillTier.TAIL.value, 0))
        largest[str(run)] = max(largest.get(str(run), 0), tail)
        if not finished:
            unfinished.add(str(run))
    return TailLedger(sum(largest.values()) + len(unfinished) + bounded, uncounted)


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
        lines["run"] = d14(
            requests=int(requests), refused=sum(failed.values()), skipped=sum(skipped.values())
        )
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
        from_cache=None if requests is None else calls - int(requests),
        d14=lines,
        cache_added=cache_added,
        tail_used=ledger.used,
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
    note = f" (failed batches counted at their bound: {bound:,})" if bound else ""
    print(
        f"the tail (D23): {report.tail_used:,} of {D4_TAIL_TOTAL:,} calls used on this copy,"
        f" {report.tail_left:,} left{note}"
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


def limits_line(limits: FillLimits, *, alternate: bool) -> str:
    """The run's caps and batch rules, its pace named, or the alternation (4.2 D27)."""
    caps = ", ".join(
        f"{tier.value} {'uncapped' if limits.cap(tier) is None else f'{limits.cap(tier):,}'}"
        for tier in FillTier
    )
    paces = " / ".join(f"{pace:g} s" for pace in ALTERNATING_PACES)
    pace = f"alternating {paces} by batch" if alternate else f"a {limits.pace_seconds:g} s pace"
    return (
        f"caps: {caps}; a batch {limits.batch_calls} calls or {limits.batch_seconds:.0f} s,"
        f" cut-off {limits.cutoff}, {limits.attempts} attempt, a {limits.pause_seconds:.0f} s"
        f" pause, {pace}, {limits.run_minutes:.0f} minutes a run"
    )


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
        f" 'failed' WHERE task_id = '{task_id}'): its counts stay in the tail's ledger, with one\n"
        "more for the call it killed. A DELETE would drop its calls, and marking it completed that"
        " one."
    )


# --- the run, in process ------------------------------------------------------------------------


@dataclass
class _Capture:
    """What the run handed on: the batches it queued, its re-checks, anything else kept off."""

    batches: list[Any] = field(default_factory=list)
    rechecks: list[list[str]] = field(default_factory=list)
    kept_off: list[str] = field(default_factory=list)
    progress: dict[str, Any] = field(default_factory=dict)  # the last batch's last row

    def enqueue(self, task: Any) -> None:
        name = str(getattr(task, "name", task)).rsplit(".", 1)[-1]
        if name == BATCH_TASK:
            self.batches.append(task)
        else:
            self.kept_off.append(name)
            print(f"kept off the queue: {name}")

    def pending(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        return list(self.batches)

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
        sources: fill_service.FillSources, run: FillRun, plan_limits: FillLimits
    ) -> list[fill_service.FillCall]:
        plan = real_plan(sources, run, plan_limits)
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
    )
    with gate_common.quiet_logging(), gate.stubbed_hand_offs(), ExitStack() as stack:
        for target, name, value in patches:
            stack.enter_context(mock.patch.object(target, name, value))
        yield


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
    *,
    alternate: bool,
) -> str | None:
    """The run: the start task, then each batch it queues, in turn, at its pace (*limits*' own,
    or alternating), its hand-offs into *capture*. Returns why it stopped short, if it did."""
    from backend.tasks import cache_fill_tasks

    with _in_process(limits, zeroed, capture), guard.installed():
        try:
            cache_fill_tasks.mb_cache_fill_task.call_local()
            if not capture.batches:
                return "did not start: the start task queued no batch (a run in progress?)"
            done = 0
            while capture.batches:
                task = capture.batches.pop(0)
                pace = batch_pace(limits, done + 1, alternate=alternate)
                guard.pace = pace
                paced = replace(limits, pace_seconds=pace)
                with mock.patch.object(cache_fill_tasks, "FILL_LIMITS", paced):
                    cache_fill_tasks.mb_cache_fill_batch_task.call_local(*task.args, **task.kwargs)
                done += 1
                _print_batch(done, capture.progress)
        except (FillDriverError, MusicBrainzRefusingError) as stop:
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


def _hand_over(guard: RequestGuard, capture: _Capture, out: Path | None, *, live: bool) -> None:
    """What the run let out, how a live run's requests ended, and what it handed on, *out*
    written with the re-checks' names: after every run, a killed or failed one too."""
    let_through = ", ".join(f"{n:,} {kind}" for kind, n in sorted(guard.passed.items()))
    print(f"the guard let through: {let_through or 'nothing'}")
    if live:
        print(outcomes_line(guard.outcomes))
        print(retry_after_line(guard.outcomes))
        for line in pace_report(guard.outcomes):
            print(line)
    print(f"re-checks: {len(capture.rechecks):,} hand-offs, counted and not run (D24)")
    if out is not None:
        _save_rechecks(out, capture)
        print(f"re-checks' names saved to {out}")


def _fill(bare: str, args: argparse.Namespace) -> int:
    """A live run or the smoke on the copy, then the report."""
    gate_common.point_at(bare)
    running = _running(bare)
    if running:
        print(_did_not_start(running))
        return 1
    if args.live:
        ledger = _ledger(bare)
        if ledger.used + args.tail > D4_TAIL_TOTAL:
            left = max(0, D4_TAIL_TOTAL - ledger.used)
            raise SystemExit(
                f"--tail {args.tail:,} is over what is left of the tail (D23): {ledger.used:,}"
                f" of {D4_TAIL_TOTAL:,} calls used on this copy, {left:,} left"
            )
        limits = fill_limits(FILL_LIMITS, payoff=args.payoff, tail=args.tail)
        kinds, zeroed = LIVE_KINDS, ZEROED
    else:
        limits = smoke_limits(FILL_LIMITS)
        kinds, zeroed = SMOKE_KINDS, frozenset(FillTier)
    print(f"{'live run' if args.live else 'smoke'} on {gate_common.dbname_of(bare)}")
    alternate = bool(args.alternate_pace)
    print(limits_line(limits, alternate=alternate))
    capture = _Capture()
    with _outcomes_log(args.outcomes) as log:
        guard = RequestGuard(kinds, log=log)
        try:
            stopped = _drive(limits, guard, zeroed, capture, alternate=alternate)
        finally:
            _hand_over(guard, capture, args.out, live=args.live)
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
    return parser


def _refuse_cap(flag: str, cap: int, ceiling: int, what: str) -> None:
    if cap < 0:
        raise SystemExit(f"{flag} {cap}: a cap is 0 or more")
    if cap > ceiling:
        raise SystemExit(f"{flag} {cap:,} is over {ceiling:,}, {what}")


def _refuse_mode(args: argparse.Namespace) -> None:
    """One mode; caps with a live run only, and both of them, within D4's ceilings; an outcomes
    file and the alternation with a live run only, the file a new one."""
    modes = [flag for flag in ("--live", "--smoke", "--report") if getattr(args, flag[2:])]
    if len(modes) != 1:
        given = f", not {' and '.join(modes)}" if modes else " (no call without --live)"
        raise SystemExit(f"name one of --live, --smoke or --report{given}")
    extras = [
        flag
        for flag in ("--payoff", "--tail", "--out", "--outcomes")
        if getattr(args, flag[2:]) is not None
    ]
    if args.alternate_pace:
        extras.append("--alternate-pace")
    if not args.live:
        if extras:
            raise SystemExit(f"{' and '.join(extras)} go with --live only")
        return
    if args.payoff is None or args.tail is None:
        raise SystemExit("a live run names its caps: --payoff and --tail")
    _refuse_cap("--payoff", args.payoff, PAYOFF_CEILING, "D4's payoff cap for a run")
    _refuse_cap("--tail", args.tail, D4_TAIL_TOTAL, "D4's tail in all (D23)")
    if args.outcomes is not None and args.outcomes.exists():
        raise SystemExit(_exists(args.outcomes))


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    gate_common.require_bench(args.dsn)  # S10: before anything else
    _refuse_mode(args)
    with gate.password_in_env(args.dsn) as (bare,):
        if args.report:
            print_report(read_report(bare), gate_common.dbname_of(bare))
            return 0
        return _fill(bare, args)


if __name__ == "__main__":
    sys.exit(main())
