"""The local search service's parity with musicbrainz.org (AUD-R108), offline, before any local
answer may land in the cache.

    uv run python scripts/parity_local_search.py --dsn <copy> --out <report.md>
        [--sample N] [--seed S]

The copy's live name + title searches (``recording-name-title:``) and C18's recording searches
(``recording-search:``) that musicbrainz.org answered (``source`` "musicbrainz.org": runs 1 to 6)
are read in one read-only snapshot, each key parsed back into its query and asked again of the
local search service at ``MB_LOCAL_SEARCH_URL``, through the fill's own client on a cache that
keeps nothing (``NoCache``). **It makes no website call and writes nothing to the copy.**

- **The copy is named, never derived:** ``--dsn`` names it, and a database without "bench" is
  refused before anything else (S10). Its password goes in PGPASSWORD for the run
  (``gate.password_in_env``), never on a command line.
- **Refused before any connection:** without ``MB_LOCAL_SEARCH_URL``, and when ``--out`` exists:
  the report is always a new file.
- **A key** that doesn't parse is skipped and counted. A name word can hold a colon (the
  tokenizer splits on whitespace and ``& / ,`` only), so such a key parses wrongly at its first
  colon: it asks a different query, and shows as a disagreement rather than hiding.
- **The comparison,** key by key: the top hit, the count (for a C18 key the hits returned, up to
  the key's limit, on both sides: ``search_recording`` returns the list only), the hits scoring
  90 or more, and the runner-up. Which way a disagreement goes matters (Lance's human-in-review
  rule): local **lacking** a strong hit the website had, or the website's runner-up, can widen
  a lead and let a match through unread; an **extra** local hit can only narrow a lead, which
  widens his review.
- **The report** (markdown): each comparison's share, and each direction's for the strong hits
  and the runner-up; the top hit's agreement by the month the website answer was cached; every
  disagreement, under "read first" (local lacks a hit the website had, or the top hit changed),
  "extra hits only" or "count only"; and ``--sample`` of them (20) picked with ``--seed`` for
  Lance to read, from "read first" before any other.
"""

from __future__ import annotations

import argparse
import random
import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate_common  # noqa: E402

if __name__ == "__main__":
    gate_common.guard_from_argv(sys.argv[1:])  # S10: before the backend imports below

import gate  # noqa: E402

from backend.config import get_settings  # noqa: E402
from backend.domain.system import MUSICBRAINZ_ORG_SOURCE  # noqa: E402
from backend.services.mb_client import MusicBrainzApiClient  # noqa: E402
from backend.services.mb_endpoint import MbEndpoint  # noqa: E402
from backend.services.mb_local_search import NoCache, local_search_endpoint  # noqa: E402

NAME_TITLE_PREFIX = "recording-name-title:"
RECORDING_SEARCH_PREFIX = "recording-search:"
STRONG_SCORE = 90
"""A hit scoring this or more is a strong one (C68's "hits scoring 90 or more")."""

SAMPLE = 20
"""Disagreements picked for Lance to read, by default."""

_MBID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")

_ROWS_SQL = """
SELECT cache_key, response_data, cached_at
FROM mb_cache
WHERE source = %s
  AND expires_at > now()
  AND (starts_with(cache_key, %s) OR starts_with(cache_key, %s))
ORDER BY cache_key
"""


# --- the keys -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class NameTitleQuery:
    """A ``recording-name-title:`` key's query: its name words and title, lower-cased as keyed
    (a search is case-insensitive, so it asks the same query)."""

    words: tuple[str, ...]
    title: str


@dataclass(frozen=True)
class RecordingQuery:
    """A ``recording-search:`` key's query (song matching's, and C18's)."""

    artist_mbid: str
    title: str
    limit: int


type Query = NameTitleQuery | RecordingQuery


def parse_key(key: str) -> Query | None:
    """*key*'s query, or None for any other key, or one that doesn't parse."""
    if key.startswith(NAME_TITLE_PREFIX):
        return _name_title_query(key.removeprefix(NAME_TITLE_PREFIX))
    if key.startswith(RECORDING_SEARCH_PREFIX):
        return _recording_query(key.removeprefix(RECORDING_SEARCH_PREFIX))
    return None


def _name_title_query(rest: str) -> NameTitleQuery | None:
    """``<words>:<title>``, split at the first colon; the title may hold colons."""
    words, colon, title = rest.partition(":")
    if not colon or not title:
        return None
    return NameTitleQuery(words=tuple(words.split()), title=title)


def _recording_query(rest: str) -> RecordingQuery | None:
    """``<mbid>:<title>:<limit>``; the title may hold colons."""
    artist_mbid, colon, tail = rest.partition(":")
    title, last_colon, limit = tail.rpartition(":")
    if not (colon and last_colon and title) or not _MBID.fullmatch(artist_mbid):
        return None
    if not (limit.isascii() and limit.isdecimal()) or int(limit) < 1:
        return None
    return RecordingQuery(artist_mbid=artist_mbid, title=title, limit=int(limit))


# --- an answer, and a comparison ----------------------------------------------------------------


@dataclass(frozen=True)
class Answer:
    """One side's answer to a key: its top hit and runner-up (ids), its count, the hits scoring
    90 or more, and every hit returned; the top's title and score shown, never compared."""

    top: str | None
    runner_up: str | None
    count: int
    strong: frozenset[str]
    ids: frozenset[str]
    top_title: str | None = field(default=None, compare=False)
    top_score: int | None = field(default=None, compare=False)


def _score(hit: Mapping[str, Any]) -> int:
    return int(hit.get("score") or 0)


def answer_of(payload: Mapping[str, Any], *, count: int | None = None) -> Answer:
    """*payload*'s answer, a cached one or the service's (both hold ``recordings`` and
    ``count``); *count* in place of its ``count`` when given."""
    hits: Sequence[Mapping[str, Any]] = payload.get("recordings") or []
    ids = [str(hit.get("id")) for hit in hits]
    top = hits[0] if hits else None
    return Answer(
        top=ids[0] if ids else None,
        runner_up=ids[1] if len(ids) > 1 else None,
        count=int(payload.get("count", len(hits))) if count is None else count,
        strong=frozenset(
            i for i, hit in zip(ids, hits, strict=True) if _score(hit) >= STRONG_SCORE
        ),
        ids=frozenset(ids),
        top_title=None if top is None else str(top.get("title", "")),
        top_score=None if top is None else _score(top),
    )


@dataclass(frozen=True)
class Agreement:
    """The four comparisons of a key, and which way a disagreement goes: the website's strong
    hits local lacks and local's extra ones; whether local lacks the website's runner-up (it is
    among none of local's hits); and whether local's runner-up differs otherwise (the website's
    pushed down by an extra, or local has one where the website had none)."""

    top: bool
    count: bool
    strong: bool
    runner_up: bool
    strong_missing: frozenset[str]
    strong_extra: frozenset[str]
    runner_up_missing: bool
    runner_up_extra: bool

    @property
    def agrees(self) -> bool:
        return self.top and self.count and self.strong and self.runner_up

    @property
    def lacking(self) -> bool:
        """Local lacks a hit the website had: a lead can widen (risky)."""
        return bool(self.strong_missing) or self.runner_up_missing


def compare(website: Answer, local: Answer) -> Agreement:
    """*local* against *website*, key by key."""
    runner_up_missing = website.runner_up is not None and website.runner_up not in local.ids
    return Agreement(
        top=website.top == local.top,
        count=website.count == local.count,
        strong=website.strong == local.strong,
        runner_up=website.runner_up == local.runner_up,
        strong_missing=website.strong - local.strong,
        strong_extra=local.strong - website.strong,
        runner_up_missing=runner_up_missing,
        runner_up_extra=website.runner_up != local.runner_up and not runner_up_missing,
    )


# --- the run ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CachedRow:
    """A website answer as the copy caches it."""

    key: str
    payload: Mapping[str, Any]
    cached_at: datetime


@dataclass(frozen=True)
class Result:
    """A key compared: its row, both answers, and how they compare."""

    row: CachedRow
    website: Answer
    local: Answer
    agreement: Agreement


@dataclass(frozen=True)
class Refusal:
    """A key the local service answered with a 4xx (a query it won't take)."""

    row: CachedRow
    status: int


@dataclass
class Parity:
    """The run: each key compared, the keys skipped, and those the local service refused."""

    results: list[Result] = field(default_factory=list)
    skipped: int = 0
    refused: list[Refusal] = field(default_factory=list)


def _asked(client: MusicBrainzApiClient, query: Query) -> Answer:
    """*query* asked of the local service through the fill's own client."""
    if isinstance(query, NameTitleQuery):
        return answer_of(client.search_recordings_by_name_title(query.words, query.title))
    hits = client.search_recording(query.artist_mbid, query.title, query.limit)
    return answer_of({"recordings": hits}, count=len(hits))


def _website(row: CachedRow, query: Query) -> Answer:
    """*row*'s cached website answer; for a C18 key, its count is the hits kept, up to the
    key's limit (the local side's ``search_recording`` gives the list only)."""
    if isinstance(query, NameTitleQuery):
        return answer_of(row.payload)
    hits = list(row.payload.get("recordings") or [])[: query.limit]
    return answer_of({"recordings": hits}, count=len(hits))


def _refused_by_the_service(failed: httpx.HTTPStatusError) -> bool:
    """A 4xx other than 429: the service won't take this query (a transient failure, or the
    service down, stops the run instead)."""
    status = failed.response.status_code
    return 400 <= status < 500 and status != 429


def run_parity(
    rows: Iterable[CachedRow], endpoint: MbEndpoint, *, transport: httpx.BaseTransport | None
) -> Parity:
    """Each row's key asked again of the local service at *endpoint*, with nothing cached, and
    compared with the website's answer. A website endpoint is refused before any request."""
    if endpoint.paced:
        raise ValueError(f"parity asks the local search service only, not {endpoint.base_url}")
    parity = Parity()
    with MusicBrainzApiClient(NoCache(), transport=transport, endpoint=endpoint) as client:
        for row in rows:
            query = parse_key(row.key)
            if query is None:
                parity.skipped += 1
                continue
            try:
                local = _asked(client, query)
            except httpx.HTTPStatusError as failed:
                if not _refused_by_the_service(failed):
                    raise
                parity.refused.append(Refusal(row, failed.response.status_code))
                continue
            website = _website(row, query)
            parity.results.append(Result(row, website, local, compare(website, local)))
    return parity


# --- the report ---------------------------------------------------------------------------------


def pick[T](items: Sequence[T], *, sample: int, seed: int) -> list[T]:
    """*sample* of *items* at random with *seed* (the same seed, the same picks), or every item
    when there are no more than that."""
    if len(items) <= sample:
        return list(items)
    return random.Random(seed).sample(list(items), sample)


def _share(part: int, whole: int, *, verb: str = "") -> str:
    """``part of whole [verb] (share)``; no share of nothing."""
    said = f"{part:,} of {whole:,}" + (f" {verb}" if verb else "")
    return said + (f" ({part / whole:.1%})" if whole else "")


def _month(at: datetime) -> str:
    return (at.astimezone(UTC) if at.tzinfo is not None else at).strftime("%Y-%m")


def _totals(parity: Parity) -> list[str]:
    results = parity.results
    whole = len(results)

    def counted(name: str, test: Callable[[Agreement], bool], *, verb: str = "") -> str:
        part = sum(1 for result in results if test(result.agreement))
        return f"{name}: {_share(part, whole, verb=verb)}"

    def agree(name: str, test: Callable[[Agreement], bool]) -> str:
        return counted(name, test, verb="agree")

    def held(name: str, test: Callable[[Agreement], bool]) -> str:
        return counted(name, test)

    return [
        f"compared: {whole:,}, keys skipped: {parity.skipped:,}",
        f"refused by the local service: {len(parity.refused):,}",
        agree("top hit", lambda a: a.top),
        agree("count", lambda a: a.count),
        agree("hits scoring 90 or more", lambda a: a.strong),
        held("hits scoring 90 or more, none missing locally", lambda a: not a.strong_missing),
        held("hits scoring 90 or more, none extra locally", lambda a: not a.strong_extra),
        agree("runner-up", lambda a: a.runner_up),
        held("runner-up, not missing locally", lambda a: not a.runner_up_missing),
        held("runner-up, not extra locally", lambda a: not a.runner_up_extra),
    ]


def _by_month(results: Sequence[Result]) -> list[str]:
    months: dict[str, list[Result]] = {}
    for result in results:
        months.setdefault(_month(result.row.cached_at), []).append(result)
    return [
        f"{month}: top hit {sum(1 for r in found if r.agreement.top):,} of {len(found):,} agree"
        for month, found in sorted(months.items())
    ]


def _side(name: str, answer: Answer) -> str:
    top = (
        "none" if answer.top is None else f'{answer.top} "{answer.top_title}" ({answer.top_score})'
    )
    return f"{name} top {top}, count {answer.count:,}"


def _line(result: Result) -> str:
    """A disagreement: its key, both tops with title and score, both counts, and what differs."""
    found = result.agreement
    differs = [
        name
        for name, same in (
            ("top hit", found.top),
            ("count", found.count),
            ("strong hits", found.strong),
            ("runner-up", found.runner_up),
        )
        if not same
    ]
    how = []
    if found.strong_missing:
        how.append(f"lacks strong {', '.join(sorted(found.strong_missing))}")
    if found.runner_up_missing:
        how.append(f"lacks the runner-up {result.website.runner_up}")
    if found.strong_extra:
        how.append(f"extra strong {', '.join(sorted(found.strong_extra))}")
    if found.runner_up_extra:
        how.append(f"runner-up {result.local.runner_up} for {result.website.runner_up}")
    detail = "; ".join(how)
    return (
        f"- `{result.row.key}`: {_side('website', result.website)};"
        f" {_side('local', result.local)}; differs: {', '.join(differs)}"
        + (f" (local {detail})" if detail else "")
    )


def _sections(results: Sequence[Result]) -> tuple[list[Result], list[Result], list[Result]]:
    """The disagreements: read first (local lacks a hit the website had, or the top hit
    changed), extra hits only, and count only."""
    read_first: list[Result] = []
    extra: list[Result] = []
    count_only: list[Result] = []
    for result in results:
        found = result.agreement
        if found.agrees:
            continue
        if found.lacking or not found.top:
            read_first.append(result)
        elif found.strong_extra or found.runner_up_extra:
            extra.append(result)
        else:
            count_only.append(result)
    return read_first, extra, count_only


def _listed(heading: str, results: Sequence[Result]) -> list[str]:
    return [f"## {heading} ({len(results):,})", "", *(_line(r) for r in results), ""]


def report_lines(parity: Parity, *, sample: int, seed: int) -> list[str]:
    """The report's lines (markdown): the totals and shares, by month, every disagreement by
    direction, *sample* picked with *seed* to read (read first's before any other), and the keys
    the local service refused. No agreeing key appears."""
    read_first, extra, count_only = _sections(parity.results)
    picked = pick(read_first, sample=sample, seed=seed)
    picked += pick([*extra, *count_only], sample=sample - len(picked), seed=seed)
    lines = ["```", *_totals(parity), "```", "", "By the month the website answer was cached:"]
    lines += ["", "```", *_by_month(parity.results), "```", ""]
    lines += _listed(
        "picked to read, at random with seed " + str(seed) + ", read first's first", picked
    )
    lines += _listed(
        "read first: local lacks a hit the website had, or the top hit changed", read_first
    )
    lines += _listed("extra hits only: nothing lacking locally", extra)
    lines += _listed("count only", count_only)
    lines += [f"## refused by the local service ({len(parity.refused):,})", ""]
    lines += [f"- `{refusal.row.key}`: HTTP {refusal.status}" for refusal in parity.refused]
    return lines


# --- the copy, and the command line -------------------------------------------------------------


def read_rows(dsn: str) -> list[CachedRow]:
    """The copy's live name + title and recording search rows that musicbrainz.org answered,
    from one read-only snapshot."""
    with gate_common.snapshot_read(dsn) as conn:
        found = conn.execute(
            _ROWS_SQL, (MUSICBRAINZ_ORG_SOURCE, NAME_TITLE_PREFIX, RECORDING_SEARCH_PREFIX)
        ).fetchall()
    return [CachedRow(r["cache_key"], r["response_data"], r["cached_at"]) for r in found]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--dsn", required=True, help="the copy (its password in PGPASSWORD)")
    parser.add_argument("--out", type=Path, required=True, help="the report (markdown, a new file)")
    parser.add_argument("--sample", type=int, default=SAMPLE, help="disagreements to read (20)")
    parser.add_argument("--seed", type=int, default=0, help="the sample's seed (0)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    gate_common.require_bench(args.dsn)  # S10: before anything else
    endpoint = local_search_endpoint(get_settings())
    if endpoint is None:
        raise SystemExit(
            "parity needs MB_LOCAL_SEARCH_URL, the local search service on this machine (such as"
            " http://127.0.0.1:5000/ws/2); it is not set"
        )
    if args.out.exists():
        raise SystemExit(f"{args.out} exists: the report is always a new file")
    with gate.password_in_env(args.dsn) as (bare,):
        rows = read_rows(bare)
        copy = gate_common.dbname_of(bare)
    parity = run_parity(rows, endpoint, transport=None)
    header = [
        f"# Local search parity: {copy}",
        "",
        f"The local search service at {endpoint.base_url} against musicbrainz.org's cached"
        f" answers; written {datetime.now(UTC).isoformat(timespec='seconds')}.",
        "",
    ]
    with args.out.open("x", encoding="utf-8", newline="\n") as report:
        report.write(
            "\n".join([*header, *report_lines(parity, sample=args.sample, seed=args.seed)])
        )
        report.write("\n")
    print(
        f"compared {len(parity.results):,} keys ({parity.skipped:,} skipped,"
        f" {len(parity.refused):,} refused); report written to {args.out}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
