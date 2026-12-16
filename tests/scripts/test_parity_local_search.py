"""The offline parity check (``scripts/parity_local_search.py``, AUD-R108): the website's cached
name searches asked again of the local search service, and the answers compared, before any
local answer may land in the cache.

Lance, 2026-12-14: "Ok go ahead and set up a local db search option but allow the old APi code
to stay. If there is a pythonic way to do that please do it".

- **Q1, the keys:** a ``recording-name-title:`` key parses back to its words and title, a
  ``recording-search:`` key to its artist MBID, title and limit (a title may hold colons), and
  re-keying a parsed query gives the key back; any other key parses to None.
- **Q2, an answer:** the top hit, the runner-up, the count, the hits scoring 90 or more, and
  every hit returned.
- **Q3, a comparison:** each of the four agrees or not, and which way a disagreement goes:
  local lacking a hit the website had (a strong hit, or the website's runner-up) can widen a
  lead and let a match through unread; an extra local hit can only widen Lance's review.
- **Q4, the run:** each parsed row is asked of the local service, with the query the website
  client sent for the same key; nothing goes anywhere else, and a website endpoint is refused;
  rows whose key won't parse are counted as skipped. For a C18 (``recording-search:``) key the
  count compared is the hits returned, up to the key's limit, on both sides, because
  ``search_recording`` returns the list only: the cached answer's ``count`` field is not read.
- **Q5, the report:** totals and a share for each comparison, and for each direction of the
  strong hits and the runner-up; the top hit's agreement by the month the website answer was
  cached; every disagreement, listed under "read first" (local lacks a hit the website had, or
  the top hit changed), "extra hits only" or "count only"; and a sample picked with a seed
  (the same seed, the same picks), drawn from the rows to read first before any other.
- **Q6, the command line:** the bench check first (S10); refused without
  ``MB_LOCAL_SEARCH_URL``, and refused when ``--out`` exists, both before any connection.
- **Q7, on the bench copy (integration):** only the live rows of the two searches that the
  website answered (``source`` "musicbrainz.org", ask 7) are read; the cache is left as it was;
  the report is written; no website request goes out.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import parse_qs
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

from backend.config import get_settings
from backend.services.mb_client import (
    _lucene_escape,
    _name_title_query,
    aliases_key,
    name_title_key,
    recording_search_key,
)
from backend.services.mb_endpoint import MUSICBRAINZ_ORG, local_endpoint
from tests.scripts.gate_world import load_tool

type Conn = psycopg.Connection[DictRow]

LOCAL = "http://127.0.0.1:5000/ws/2"
BENCH = "host=localhost dbname=retrostation_bench_parity_unit user=retrostation"  # never reached
A = "0000000a-0000-4000-8000-000000000000"
B = "0000000b-0000-4000-8000-000000000000"
C = "0000000c-0000-4000-8000-000000000000"
D = "0000000d-0000-4000-8000-000000000000"
ARTIST = "000000a1-0000-4000-8000-000000000000"
NOV = datetime(2026, 11, 22, 9, tzinfo=UTC)
DEC = datetime(2026, 12, 12, 9, tzinfo=UTC)


@pytest.fixture
def parity() -> ModuleType:
    return load_tool("parity_local_search")


def hits(*scored: tuple[str, int]) -> list[dict[str, Any]]:
    return [{"id": mbid, "score": score, "title": "t"} for mbid, score in scored]


def name_answer(count: int, *scored: tuple[str, int]) -> dict[str, Any]:
    """A name + title answer as the fill caches it."""
    return {"count": count, "title_only": False, "recordings": hits(*scored)}


def raw_answer(count: int, *scored: tuple[str, int]) -> dict[str, Any]:
    """A search answer as the service sends it (and as C18's key caches it)."""
    return {
        "created": "2026-12-14T10:00:00Z",
        "count": count,
        "offset": 0,
        "recordings": hits(*scored),
    }


# --- Q1: the keys -------------------------------------------------------------------------------

NAME_KEYS = [
    pytest.param(["HEART"], "Barracuda", id="one-word"),
    pytest.param(["Simon", "Garfunkel"], "The Boxer", id="two-words"),
    pytest.param(["HEART"], "Live: Barracuda", id="colon-in-title"),
    pytest.param([], "Barracuda", id="title-only"),
]


@pytest.mark.parametrize(("words", "title"), NAME_KEYS)
def test_a_name_title_key_parses_back_to_its_words_and_title(
    parity: ModuleType, words: list[str], title: str
) -> None:
    key = name_title_key(words, title)

    query = parity.parse_key(key)

    assert query == parity.NameTitleQuery(
        words=tuple(w.lower() for w in words), title=title.lower()
    )
    assert name_title_key(query.words, query.title) == key


def test_a_recording_search_key_parses_back_to_its_mbid_title_and_limit(
    parity: ModuleType,
) -> None:
    key = recording_search_key(ARTIST, "Smooth: Live", 10)

    query = parity.parse_key(key)

    assert query == parity.RecordingQuery(artist_mbid=ARTIST, title="smooth: live", limit=10)
    assert recording_search_key(query.artist_mbid, query.title, query.limit) == key


OTHER_KEYS = [
    pytest.param(aliases_key(A), id="aliases"),
    pytest.param(f"recording:{A}", id="lookup"),
    pytest.param("recording-name-title:heart", id="no-title"),
    pytest.param(f"recording-search:{ARTIST}:smooth:ten", id="bad-limit"),
    pytest.param("recording-search:smooth", id="short"),
]


@pytest.mark.parametrize("key", OTHER_KEYS)
def test_any_other_key_parses_to_none(parity: ModuleType, key: str) -> None:
    assert parity.parse_key(key) is None


# --- Q2: an answer ------------------------------------------------------------------------------


def test_an_answer_is_its_top_runner_up_count_strong_hits_and_every_hit(
    parity: ModuleType,
) -> None:
    answer = parity.answer_of(name_answer(236, (A, 100), (B, 95), (C, 62)))

    assert answer == parity.Answer(
        top=A, runner_up=B, count=236, strong=frozenset({A, B}), ids=frozenset({A, B, C})
    )


def test_an_empty_answer(parity: ModuleType) -> None:
    assert parity.answer_of(name_answer(0)) == parity.Answer(
        top=None, runner_up=None, count=0, strong=frozenset(), ids=frozenset()
    )


def test_a_raw_answer_reads_the_same(parity: ModuleType) -> None:
    assert parity.answer_of(raw_answer(2, (A, 90), (B, 89))) == parity.Answer(
        top=A, runner_up=B, count=2, strong=frozenset({A}), ids=frozenset({A, B})
    )


# --- Q3: a comparison ---------------------------------------------------------------------------

SAME = name_answer(236, (A, 100), (B, 95), (C, 62))
COMPARED = [
    pytest.param(SAME, (True, True, True, True), id="same"),
    pytest.param(name_answer(236, (B, 100), (A, 95)), (False, True, True, False), id="swapped"),
    pytest.param(name_answer(240, (A, 100), (B, 95)), (True, False, True, True), id="count"),
    pytest.param(name_answer(236, (A, 100), (B, 85)), (True, True, False, True), id="strong"),
    pytest.param(name_answer(236, (A, 100), (C, 95)), (True, True, False, False), id="second"),
]


@pytest.mark.parametrize(("local", "agrees"), COMPARED)
def test_each_comparison_agrees_or_not(
    parity: ModuleType, local: dict[str, Any], agrees: tuple[bool, bool, bool, bool]
) -> None:
    found = parity.compare(parity.answer_of(SAME), parity.answer_of(local))

    assert (found.top, found.count, found.strong, found.runner_up) == agrees


# Each: the website's strong hits local lacks, local's strong hits the website lacked, whether
# local lacks the website's runner-up (it is not among local's hits at all), and whether local's
# runner-up differs while the website's is still among local's hits (pushed down by an extra).
DIRECTIONS = [
    pytest.param(SAME, (set(), set(), False, False), id="same"),
    pytest.param(name_answer(236, (B, 100), (A, 95)), (set(), set(), False, True), id="swapped"),
    pytest.param(name_answer(240, (A, 100), (B, 95)), (set(), set(), False, False), id="count"),
    pytest.param(name_answer(236, (A, 100), (B, 85)), ({B}, set(), False, False), id="strong"),
    pytest.param(name_answer(236, (A, 100), (C, 95)), ({B}, {C}, True, False), id="second"),
    pytest.param(
        name_answer(236, (A, 100), (D, 99), (B, 95)), (set(), {D}, False, True), id="extra"
    ),
]


@pytest.mark.parametrize(("local", "direction"), DIRECTIONS)
def test_each_disagreement_has_a_direction(
    parity: ModuleType,
    local: dict[str, Any],
    direction: tuple[set[str], set[str], bool, bool],
) -> None:
    """Local lacking a hit the website had can widen a lead and let a match through unread;
    an extra local hit can only narrow it, widening Lance's review."""
    found = parity.compare(parity.answer_of(SAME), parity.answer_of(local))

    assert (
        found.strong_missing,
        found.strong_extra,
        found.runner_up_missing,
        found.runner_up_extra,
    ) == direction


# --- Q4: the run --------------------------------------------------------------------------------


class LocalService:
    """The local search service: each recording search answered by its query, from *answers*;
    every request kept."""

    def __init__(self, answers: dict[str, dict[str, Any]]) -> None:
        self.answers = answers
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        query = parse_qs(request.url.query.decode())["query"][0]
        return httpx.Response(200, json=self.answers[query])

    def asked(self) -> list[tuple[str, str, str]]:
        """Each request's address, query and limit."""
        out = []
        for request in self.requests:
            params = parse_qs(request.url.query.decode())
            where = (
                f"{request.url.scheme}://{request.url.host}:{request.url.port}{request.url.path}"
            )
            out.append((where, params["query"][0], params["limit"][0]))
        return out


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Any request through the real transport is recorded and refused."""
    sent: list[str] = []

    def refused(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        raise AssertionError("a request left through the real transport")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refused)
    return sent


NAME_Q = _name_title_query(("heart",), "barracuda")
TITLE_Q = _name_title_query((), "magic man")
C18_Q = f'arid:{_lucene_escape(ARTIST)} AND recording:"{_lucene_escape("smooth: live")}"'


def rows(parity: ModuleType) -> list[Any]:
    return [
        parity.CachedRow(name_title_key(["HEART"], "Barracuda"), SAME, NOV),
        parity.CachedRow(name_title_key([], "Magic Man"), name_answer(1, (A, 100)), DEC),
        parity.CachedRow(
            recording_search_key(ARTIST, "Smooth: Live", 10), raw_answer(205, (C, 100)), DEC
        ),
        parity.CachedRow("recording-name-title:broken", name_answer(0), DEC),
    ]


def local_answers() -> dict[str, dict[str, Any]]:
    return {
        NAME_Q: raw_answer(236, (A, 100), (B, 95), (C, 62)),  # agrees
        TITLE_Q: raw_answer(3, (B, 100), (A, 99)),  # top and count differ
        # Agrees: one hit returned on each side; the count fields (205, 999) are not read.
        C18_Q: raw_answer(999, (C, 100)),
    }


def test_each_row_is_asked_of_the_local_service_with_the_websites_query(
    parity: ModuleType, no_network: list[str]
) -> None:
    service = LocalService(local_answers())

    parity.run_parity(rows(parity), local_endpoint(LOCAL), transport=httpx.MockTransport(service))

    recording = "http://127.0.0.1:5000/ws/2/recording/"
    assert service.asked() == [
        (recording, NAME_Q, "25"),
        (recording, TITLE_Q, "25"),
        (recording, C18_Q, "10"),
    ]
    assert no_network == []


def test_the_run_compares_each_row_and_counts_the_skipped(
    parity: ModuleType, no_network: list[str]
) -> None:
    service = LocalService(local_answers())

    found = parity.run_parity(
        rows(parity), local_endpoint(LOCAL), transport=httpx.MockTransport(service)
    )

    agreed = [(r.row.key, r.agreement.top, r.agreement.count) for r in found.results]
    assert agreed == [
        (name_title_key(["HEART"], "Barracuda"), True, True),
        (name_title_key([], "Magic Man"), False, False),
        (recording_search_key(ARTIST, "Smooth: Live", 10), True, True),
    ]
    assert found.skipped == 1


def test_a_website_endpoint_is_refused(parity: ModuleType, no_network: list[str]) -> None:
    service = LocalService(local_answers())

    with pytest.raises(ValueError, match="local"):
        parity.run_parity(rows(parity), MUSICBRAINZ_ORG, transport=httpx.MockTransport(service))
    assert service.requests == []


# --- Q5: the report -----------------------------------------------------------------------------


def _report(parity: ModuleType, *, sample: int = 20, seed: int = 0) -> list[str]:
    service = LocalService(local_answers())
    found = parity.run_parity(
        rows(parity), local_endpoint(LOCAL), transport=httpx.MockTransport(service)
    )
    lines: list[str] = parity.report_lines(found, sample=sample, seed=seed)
    return lines


def test_the_report_gives_each_comparisons_share(parity: ModuleType) -> None:
    lines = _report(parity)

    assert "compared: 3, keys skipped: 1" in lines
    assert "top hit: 2 of 3 agree (66.7%)" in lines
    assert "count: 2 of 3 agree (66.7%)" in lines
    assert "hits scoring 90 or more: 2 of 3 agree (66.7%)" in lines
    assert "runner-up: 2 of 3 agree (66.7%)" in lines


def test_the_report_gives_the_top_hits_agreement_by_month(parity: ModuleType) -> None:
    lines = _report(parity)

    assert "2026-11: top hit 1 of 1 agree" in lines
    assert "2026-12: top hit 1 of 2 agree" in lines


def test_the_report_lists_every_disagreement_and_no_agreement(parity: ModuleType) -> None:
    text = "\n".join(_report(parity))

    assert name_title_key([], "Magic Man") in text
    assert name_title_key(["HEART"], "Barracuda") not in text
    assert recording_search_key(ARTIST, "Smooth: Live", 10) not in text


def test_the_same_seed_gives_the_same_report(parity: ModuleType) -> None:
    assert _report(parity, sample=1, seed=7) == _report(parity, sample=1, seed=7)


def test_the_sample_is_picked_with_its_seed_from_the_disagreements(parity: ModuleType) -> None:
    disagreements = [f"key-{n}" for n in range(30)]

    picked = parity.pick(disagreements, sample=20, seed=7)

    assert len(picked) == 20
    assert set(picked) <= set(disagreements)
    assert picked == parity.pick(disagreements, sample=20, seed=7)
    assert picked == random.Random(7).sample(disagreements, 20)
    assert parity.pick(disagreements[:5], sample=20, seed=7) == disagreements[:5]


# Q5, by direction: one row of each kind, all cached in December.
LACKS_STRONG = name_title_key(["ALPHA"], "One")
LACKS_RUNNER_UP = name_title_key(["BRAVO"], "Two")
EXTRA = name_title_key(["CHARLIE"], "Three")
COUNT_ONLY = name_title_key(["DELTA"], "Four")
AGREES = name_title_key(["ECHO"], "Five")
TOP_CHANGED = name_title_key(["FOXTROT"], "Six")
READ_FIRST = {LACKS_STRONG, LACKS_RUNNER_UP, TOP_CHANGED}
THE_REST = {EXTRA, COUNT_ONLY}

# Each key: the website's cached answer, and local's answer to the same query.
BY_DIRECTION = {
    LACKS_STRONG: (
        name_answer(10, (A, 100), (B, 95), (C, 62)),
        raw_answer(10, (A, 100), (C, 62)),
    ),
    LACKS_RUNNER_UP: (name_answer(10, (A, 100), (B, 80)), raw_answer(10, (A, 100), (C, 80))),
    EXTRA: (name_answer(10, (A, 100), (C, 62)), raw_answer(10, (A, 100), (B, 95), (C, 62))),
    COUNT_ONLY: (name_answer(10, (A, 100)), raw_answer(12, (A, 100))),
    AGREES: (name_answer(10, (A, 100)), raw_answer(10, (A, 100))),
    TOP_CHANGED: (name_answer(10, (A, 100), (B, 95)), raw_answer(10, (B, 100), (A, 95))),
}


def _query_of(parity: ModuleType, key: str) -> str:
    query = parity.parse_key(key)
    return _name_title_query(query.words, query.title)


def _direction_report(parity: ModuleType, *, sample: int, seed: int = 3) -> list[str]:
    service = LocalService({_query_of(parity, k): local for k, (_w, local) in BY_DIRECTION.items()})
    cached_rows = [parity.CachedRow(k, web, DEC) for k, (web, _local) in BY_DIRECTION.items()]
    found = parity.run_parity(
        cached_rows, local_endpoint(LOCAL), transport=httpx.MockTransport(service)
    )
    lines: list[str] = parity.report_lines(found, sample=sample, seed=seed)
    return lines


def _section(lines: list[str], heading: str) -> list[str]:
    """The keys listed under the section whose heading starts with *heading*, in order."""
    starts = [n for n, line in enumerate(lines) if line.startswith(heading)]
    assert len(starts) == 1, f"one section starting {heading!r}"
    body: list[str] = []
    for line in lines[starts[0] + 1 :]:
        if line.startswith("## "):
            break
        body.extend(k for k in BY_DIRECTION if k in line)
    return body


def test_the_report_gives_each_directions_share(parity: ModuleType) -> None:
    lines = _direction_report(parity, sample=20)

    assert "compared: 6, keys skipped: 0" in lines
    assert "hits scoring 90 or more: 4 of 6 agree (66.7%)" in lines
    assert "hits scoring 90 or more, none missing locally: 5 of 6 (83.3%)" in lines
    assert "hits scoring 90 or more, none extra locally: 5 of 6 (83.3%)" in lines
    assert "runner-up: 2 of 6 agree (33.3%)" in lines
    assert "runner-up, not missing locally: 4 of 6 (66.7%)" in lines
    assert "runner-up, not extra locally: 4 of 6 (66.7%)" in lines


def test_the_report_lists_each_disagreement_under_its_direction(parity: ModuleType) -> None:
    """A row where local lacks a strong hit or the runner-up, or whose top hit changed, is read
    first; a row whose only difference is extra local hits, or the count, is listed apart."""
    lines = _direction_report(parity, sample=20)

    assert set(_section(lines, "## read first")) == READ_FIRST
    assert _section(lines, "## extra hits only") == [EXTRA]
    assert _section(lines, "## count only") == [COUNT_ONLY]
    assert AGREES not in "\n".join(lines)


def test_the_sample_is_drawn_from_the_rows_read_first_first(parity: ModuleType) -> None:
    two = _section(_direction_report(parity, sample=2), "## picked to read")
    four = _section(_direction_report(parity, sample=4), "## picked to read")

    assert len(two) == 2 and set(two) <= READ_FIRST
    assert len(four) == 4 and set(four[:3]) == READ_FIRST and four[3] in THE_REST


# --- Q6: the command line -----------------------------------------------------------------------


@pytest.fixture
def no_connection(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    opened: list[str] = []

    def refused(*_args: Any, **_kwargs: Any) -> Any:
        opened.append("connect")
        raise AssertionError("the script connected")

    monkeypatch.setattr(psycopg, "connect", refused)
    return opened


def search_url(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv("MB_LOCAL_SEARCH_URL", url)
    get_settings.cache_clear()


@pytest.fixture
def settings_put_back() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_a_non_bench_database_is_refused_first(
    parity: ModuleType,
    no_connection: list[str],
    settings_put_back: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    search_url(monkeypatch, "")
    not_bench = "host=localhost dbname=retrostation_gate_decoy_missing user=retrostation"

    with pytest.raises(SystemExit) as refused:
        parity.main(["--dsn", not_bench, "--out", str(tmp_path / "parity.md")])

    assert "non-bench" in str(refused.value)
    assert no_connection == []


def test_it_is_refused_without_the_search_url(
    parity: ModuleType,
    no_connection: list[str],
    settings_put_back: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    search_url(monkeypatch, "")

    with pytest.raises(SystemExit) as refused:
        parity.main(["--dsn", BENCH, "--out", str(tmp_path / "parity.md")])

    assert "MB_LOCAL_SEARCH_URL" in str(refused.value)
    assert no_connection == []


def test_a_report_that_exists_is_never_written_over(
    parity: ModuleType,
    no_connection: list[str],
    settings_put_back: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    search_url(monkeypatch, LOCAL)
    out = tmp_path / "parity.md"
    out.write_text("an earlier report", encoding="utf-8")

    with pytest.raises(SystemExit) as refused:
        parity.main(["--dsn", BENCH, "--out", str(out)])

    assert str(out) in str(refused.value)
    assert out.read_text(encoding="utf-8") == "an earlier report"
    assert no_connection == []


# --- Q7: on the bench copy ----------------------------------------------------------------------


def cached(
    conn: Conn,
    key: str,
    payload: dict[str, Any],
    at: datetime,
    *,
    days: int,
    source: str = "musicbrainz.org",
) -> None:
    conn.execute(
        """INSERT INTO mb_cache (id, cache_key, entity_type, entity_mbid, response_data,
                                 cached_at, expires_at, source)
           VALUES (%s, %s, %s, '', %s, %s, %s, %s)""",
        (uuid4(), key, key.split(":", 1)[0], Jsonb(payload), at, at + timedelta(days=days), source),
    )


def cache_rows(conn: Conn) -> list[tuple[Any, ...]]:
    conn.rollback()
    found = conn.execute(
        """SELECT cache_key, response_data, cached_at, expires_at, source
           FROM mb_cache ORDER BY cache_key"""
    ).fetchall()
    conn.rollback()
    return [tuple(row.values()) for row in found]


def local_only(service: LocalService) -> Callable[[httpx.HTTPTransport, httpx.Request], Any]:
    def network(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1", f"a request went to {request.url.host}"
        return service(request)

    return network


class MaskedDsn(str):
    """A DSN whose repr masks its password: pytest prints each frame's arguments, and an
    assert's values, with repr."""

    __slots__ = ()

    def __repr__(self) -> str:
        password = psycopg.conninfo.conninfo_to_dict(self).get("password")
        return repr(str(self).replace(str(password), "***") if password else str(self))


@pytest.fixture
def bench(bench: str) -> MaskedDsn:
    return MaskedDsn(bench)


@pytest.mark.integration
def test_on_the_bench_copy_only_the_websites_live_search_rows_are_read_and_nothing_is_written(
    parity: ModuleType,
    conn: Conn,
    bench: str,
    process_env: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC)
    cached(conn, name_title_key(["HEART"], "Barracuda"), SAME, now - timedelta(days=20), days=3650)
    cached(conn, name_title_key([], "Magic Man"), name_answer(1, (A, 100)), now, days=3650)
    cached(
        conn, name_title_key(["GONE"], "Expired"), name_answer(0), now - timedelta(days=40), days=30
    )
    cached(conn, aliases_key(A), {"aliases": []}, now, days=3650)
    cached(conn, "recording-name-title:broken", name_answer(0), now, days=3650)
    # Already answered by the local service (ask 7's column): not the website's, so not compared.
    local_row = name_title_key(["LOCAL"], "Asked Locally")
    cached(conn, local_row, name_answer(1, (A, 100)), now, days=3650, source="local")
    conn.commit()
    before = cache_rows(conn)
    service = LocalService(local_answers())
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", local_only(service))
    search_url(monkeypatch, LOCAL)
    out = tmp_path / "parity.md"

    code = parity.main(["--dsn", bench, "--out", str(out)])

    shown = capsys.readouterr()
    report = out.read_text(encoding="utf-8")
    password = psycopg.conninfo.conninfo_to_dict(bench).get("password")
    if password:
        held = [
            n
            for n, t in (("out", shown.out), ("err", shown.err), ("report", report))
            if str(password) in t
        ]
        assert not held, f"the password was shown in: {', '.join(held)}"
    assert code == 0
    assert sorted(query for _where, query, _limit in service.asked()) == sorted([NAME_Q, TITLE_Q])
    assert "compared: 2, keys skipped: 1" in report.splitlines()
    assert cache_rows(conn) == before
