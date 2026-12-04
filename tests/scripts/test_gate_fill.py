"""The D4-capped cache-fill driver for phase 4.2's staging fill (``scripts/gate_fill.py``), with no
database: its limits, its request guard, its zero checks, its refusals and its report's sums.

The other half, ``test_gate_fill_pg.py``, runs the driver through the fill's real tasks on the
bench database, with MusicBrainz a stand-in behind the transport.

- **Limits (D4):** FILL_LIMITS through ``dataclasses.replace``, with C68, C18, confirmations and
  work links at 0, payoff and tail at the run's ``--payoff`` and ``--tail``, aliases uncapped,
  and D4's batch rules as they are (100 calls or 110 s a batch, cut-off 5, one attempt, a 10 s
  pause, 120 minutes a run). The smoke holds every tier at 0, aliases included. The tail's total,
  4,100, is one named constant.
- **The guard:** only a name + title search (payoff and tail) and an ``arid:`` alias search on
  musicbrainz.org may go out, as the client builds them (operator words quoted, Lucene specials
  escaped); anything else raises, a release lookup and C18's ``arid:`` recording search included,
  and the guard counts what it lets through. It sits on the transport, so a redirect's next hop is
  checked too. The smoke's guard lets nothing through.
- **Zero checks:** a plan holding any zeroed tier's call is refused, and a batch whose run has a
  zeroed tier's call stops the run.
- **Refusals:** a database without "bench" is refused before anything else, whatever else the
  command line says; the copy is named with ``--dsn``, never derived; no mode, two modes, a live
  run without both caps, or a cap over D4's ceilings is refused before any connection or request.
- **The tail's ledger:** the fill's rows only; each run's largest tail count, summed, and one more
  for a run that didn't end completed (killed, its last count from before the call in flight); a
  batch that failed kept no counts, so it adds its calls so far and the one in flight, a batch's
  calls at most (a whole batch when it kept nothing).
- **The report's sums (D14):** requests per answer over 1.6, or a refused share over 40%, needs a
  look (answered = requests - refused - skipped; a release lookup's 404 is an answer, a search's
  404 is skipped); a tier's requests are its calls only while no call was answered from cache;
  work left is read at the 1.1 s clock.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import psycopg
import pytest

from backend.domain.enums import FillTier
from backend.services.cache_fill_constants import FILL_LIMITS
from backend.services.mb_client import _name_title_query
from tests.scripts.gate_world import load_tool

ZEROED = frozenset({FillTier.C68, FillTier.C18, FillTier.CONFIRMATIONS, FillTier.WORK_LINKS})
DECOY = "retrostation_gate_decoy_missing"  # no such database, and no "bench" in its name
NOT_BENCH = f"host=localhost dbname={DECOY} user=retrostation"
NOT_BENCH_URL = f"postgresql://retrostation:not-a-real-password@localhost:5432/{DECOY}"
BENCH = "host=localhost dbname=retrostation_bench_gate_unit user=retrostation"  # never reached
API = "https://musicbrainz.org/ws/2"
MBID_A = "0000000a-0000-4000-8000-000000000000"
MBID_B = "0000000b-0000-4000-8000-000000000000"
D4_BATCH = (100, 110.0, 5, 1, 10.0, 120.0)


@pytest.fixture
def gate_fill() -> ModuleType:
    return load_tool("gate_fill")


def batch_rules(limits: Any) -> tuple[Any, ...]:
    return (
        limits.batch_calls,
        limits.batch_seconds,
        limits.cutoff,
        limits.attempts,
        limits.pause_seconds,
        limits.run_minutes,
    )


def caps(limits: Any) -> dict[FillTier, int | None]:
    return {tier: limits.cap(tier) for tier in FillTier}


# --- limits (D4) --------------------------------------------------------------------------------


def test_the_tails_total_is_one_named_constant(gate_fill: ModuleType) -> None:
    assert gate_fill.D4_TAIL_TOTAL == 4_100
    source = Path(str(gate_fill.__file__)).read_text(encoding="utf-8")
    assert len(re.findall(r"(?<![\w,.])4_?100(?![\w])", source)) == 1


def test_live_limits_zero_four_tiers_and_keep_d4s_batch_rules(gate_fill: ModuleType) -> None:
    limits = gate_fill.fill_limits(FILL_LIMITS, payoff=2_600, tail=4_100)

    assert caps(limits) == {
        FillTier.PAYOFF: 2_600,
        FillTier.C68: 0,
        FillTier.C18: 0,
        FillTier.CONFIRMATIONS: 0,
        FillTier.WORK_LINKS: 0,
        FillTier.TAIL: 4_100,
        FillTier.ALIASES: None,  # uncapped
    }
    assert batch_rules(limits) == D4_BATCH == batch_rules(FILL_LIMITS)
    assert FILL_LIMITS.cap(FillTier.C68) == 300  # the app's own limits are left as they were


def test_a_runs_caps_are_its_payoff_and_tail(gate_fill: ModuleType) -> None:
    limits = gate_fill.fill_limits(FILL_LIMITS, payoff=25, tail=0)

    assert (limits.cap(FillTier.PAYOFF), limits.cap(FillTier.TAIL)) == (25, 0)
    assert {limits.cap(tier) for tier in ZEROED} == {0}
    assert limits.cap(FillTier.ALIASES) is None


def test_smoke_limits_hold_every_tier_at_zero(gate_fill: ModuleType) -> None:
    limits = gate_fill.smoke_limits(FILL_LIMITS)

    assert caps(limits) == dict.fromkeys(FillTier, 0)
    assert batch_rules(limits) == D4_BATCH


# --- the guard ----------------------------------------------------------------------------------


def get(
    path: str,
    query: str | None = None,
    *,
    host: str = "musicbrainz.org",
    scheme: str = "https",
    method: str = "GET",
) -> httpx.Request:
    """A request as the client builds one: ``fmt=json``, and a search's query and limit."""
    params = {"fmt": "json"} if query is None else {"query": query, "fmt": "json", "limit": "100"}
    return httpx.Request(method, f"{scheme}://{host}/ws/2/{path}", params=params)


LET_THROUGH = [
    pytest.param("recording/", 'artist:(HEART) AND recording:"Barracuda"', "name_title", id="name"),
    pytest.param(
        "recording/",
        'artist:(QUEEN AND DAVID AND BOWIE) AND recording:"Under \\"Pressure\\""',
        "name_title",
        id="words",
    ),
    pytest.param("recording/", 'recording:"Magic Man"', "name_title", id="title-only"),
    pytest.param("artist/", f"arid:({MBID_A} OR {MBID_B})", "aliases", id="aliases"),
    # As the client builds them (mb_client._name_title_query): operator words and words with
    # whitespace quoted, Lucene's specials escaped.
    *(
        pytest.param("recording/", _name_title_query(words, title), "name_title", id=case)
        for case, words, title in (
            ("operator-words", ("AND", "OR"), "Not Fade Away"),
            ("lower-case-operator", ("not",), "Down"),
            ("a-spaced-word", ("DAVID BOWIE",), "Heroes"),
            ("slash", ("AC/DC",), "T.N.T."),
            ("parentheses", ("(HED)", "P.E."), "Bartender"),
            ("dash-and-question-mark", ("BLINK-182",), "What's My Age Again?"),
            ("bang-and-brackets", ("!!!",), "Me and Giuliani [Down by the School Yard]"),
            ("colon-star-and-quotes", ("GUNS", "N'", "ROSES"), 'Patience: "Live" *'),
            ("title-only-quoted", (), 'Under "Pressure" (Live)'),
        )
    ),
]

REFUSED = [
    pytest.param(get(f"release/{MBID_A}"), id="work-links-release"),
    pytest.param(get("recording/", f'arid:{MBID_A} AND recording:"smooth"'), id="c18"),
    pytest.param(get("recording/", f"rid:({MBID_A} OR {MBID_B})"), id="recordings-by-mbid"),
    pytest.param(get(f"recording/{MBID_A}"), id="recording-lookup"),
    pytest.param(get("artist/", 'artist:"Heart"'), id="artist-name-search"),
    pytest.param(get(f"artist/{MBID_A}"), id="artist-lookup"),
    pytest.param(get("work/", 'work:"Barracuda"'), id="work-search"),
    pytest.param(get("release-group/", f"arid:{MBID_A}"), id="release-groups"),
    pytest.param(
        get("recording/", 'recording:"Magic Man"', host="coverartarchive.org"), id="other-host"
    ),
    pytest.param(get("recording/", 'recording:"Magic Man"', scheme="http"), id="plain-http"),
    pytest.param(get("recording/", 'recording:"Magic Man"', method="POST"), id="post"),
]


@pytest.mark.parametrize(("path", "query", "kind"), LET_THROUGH)
def test_the_live_guard_lets_payoff_tail_and_alias_searches_through(
    gate_fill: ModuleType, path: str, query: str, kind: str
) -> None:
    guard = gate_fill.RequestGuard(gate_fill.LIVE_KINDS)

    assert guard.check(get(path, query)) == kind
    assert dict(guard.passed) == {kind: 1}


@pytest.mark.parametrize("request_", REFUSED)
def test_the_live_guard_refuses_every_other_request(
    gate_fill: ModuleType, request_: httpx.Request
) -> None:
    guard = gate_fill.RequestGuard(gate_fill.LIVE_KINDS)

    with pytest.raises(gate_fill.OtherRequestError):
        guard.check(request_)
    assert sum(guard.passed.values()) == 0


@pytest.mark.parametrize(("path", "query", "kind"), LET_THROUGH)
def test_the_smoke_guard_lets_nothing_through(
    gate_fill: ModuleType, path: str, query: str, kind: str
) -> None:
    guard = gate_fill.RequestGuard(gate_fill.SMOKE_KINDS)

    with pytest.raises(gate_fill.OtherRequestError):
        guard.check(get(path, query))
    assert sum(guard.passed.values()) == 0


def test_the_installed_guard_checks_every_hop_before_the_network(
    gate_fill: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    reached: list[str] = []

    def network(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        reached.append(request.url.path)
        if request.url.path == "/ws/2/recording/":  # a merged entity: redirected to a release
            location = f"{API}/release/{MBID_A}?fmt=json"
            return httpx.Response(301, headers={"Location": location}, request=request)
        return httpx.Response(200, json={"artists": []}, request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", network)
    guard = gate_fill.RequestGuard(gate_fill.LIVE_KINDS)

    with guard.installed(), httpx.Client(follow_redirects=True) as client:
        aliases = client.get(f"{API}/artist/", params={"query": f"arid:({MBID_A})"})
        with pytest.raises(gate_fill.OtherRequestError):
            client.get(f"{API}/recording/", params={"query": 'recording:"Magic Man"'})
        with pytest.raises(gate_fill.OtherRequestError):
            client.get(f"{API}/release/{MBID_A}", params={"fmt": "json"})

    assert aliases.status_code == 200
    assert reached == ["/ws/2/artist/", "/ws/2/recording/"]  # the release hop never went out
    assert dict(guard.passed) == {"aliases": 1, "name_title": 1}
    assert httpx.HTTPTransport.handle_request is network  # put back as it was


# --- zero checks --------------------------------------------------------------------------------


@dataclass(frozen=True)
class PlannedCall:
    tier: FillTier


@pytest.mark.parametrize("tier", sorted(ZEROED))
def test_a_plan_holding_a_zeroed_tiers_call_is_refused(
    gate_fill: ModuleType, tier: FillTier
) -> None:
    plan = [PlannedCall(FillTier.PAYOFF), PlannedCall(tier), PlannedCall(FillTier.TAIL)]

    with pytest.raises(gate_fill.ZeroedTierError, match=tier.value):
        gate_fill.refuse_zeroed_plan(plan, ZEROED)


def test_a_plan_of_payoff_tail_and_aliases_passes(gate_fill: ModuleType) -> None:
    tiers = (FillTier.PAYOFF, FillTier.TAIL, FillTier.ALIASES)

    gate_fill.refuse_zeroed_plan([PlannedCall(tier) for tier in tiers], ZEROED)


@pytest.mark.parametrize("tier", sorted(ZEROED))
def test_a_batch_whose_run_called_a_zeroed_tier_stops_the_run(
    gate_fill: ModuleType, tier: FillTier
) -> None:
    progress = {"calls": {"payoff": 3, "tail": 2, tier.value: 1}, "requests": 6}

    with pytest.raises(gate_fill.ZeroedTierError, match=tier.value):
        gate_fill.refuse_zeroed_calls(progress, ZEROED)


def test_a_batch_with_its_zeroed_tiers_at_zero_goes_on(gate_fill: ModuleType) -> None:
    progress = {"calls": {"payoff": 3, "c68": 0, "tail": 2, "aliases": 1}, "requests": 6}

    gate_fill.refuse_zeroed_calls(progress, ZEROED)


# --- refusals -----------------------------------------------------------------------------------


@pytest.fixture
def nothing_reached(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any connection or request fails the test: each refusal here comes before both. Connections
    are caught where ``gate_guard.py`` catches them: sync, async, and ``psycopg.connect``."""

    def no_connection(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the driver connected to a database")

    def no_request(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the driver sent a request")

    monkeypatch.setattr(psycopg.Connection, "connect", classmethod(no_connection))
    monkeypatch.setattr(psycopg.AsyncConnection, "connect", classmethod(no_connection))
    monkeypatch.setattr(psycopg, "connect", no_connection)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_request)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", no_request)


EVERY_MODE = [
    pytest.param(["--live", "--payoff", "10", "--tail", "10"], id="live"),
    pytest.param(["--live", "--payoff", "99999", "--tail", "99999"], id="live-over-the-ceilings"),
    pytest.param(["--live"], id="live-without-caps"),
    pytest.param(["--smoke"], id="smoke"),
    pytest.param(["--report"], id="report"),
    pytest.param(["--smoke", "--report"], id="two-modes"),
    pytest.param([], id="no-mode"),
]


@pytest.mark.parametrize("dsn", [NOT_BENCH, NOT_BENCH_URL], ids=["keywords", "url"])
@pytest.mark.parametrize("mode", EVERY_MODE)
def test_a_database_without_bench_is_refused_before_anything_else(
    gate_fill: ModuleType,
    process_env: None,
    nothing_reached: None,
    capsys: pytest.CaptureFixture[str],
    dsn: str,
    mode: list[str],
) -> None:
    before = dict(os.environ)

    with pytest.raises(SystemExit, match=f"non-bench database '{DECOY}'") as refused:
        gate_fill.main(["--dsn", dsn, *mode])

    shown = capsys.readouterr()
    assert "not-a-real-password" not in f"{refused.value}{shown.out}{shown.err}"
    assert dict(os.environ) == before  # no guard set and no password moved: nothing ran


def test_the_copy_is_named_never_derived(
    gate_fill: ModuleType,
    process_env: None,
    nothing_reached: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", BENCH)

    with pytest.raises(SystemExit) as refused:
        gate_fill.main(["--report"])

    assert refused.value.code == 2  # argparse: --dsn is required


def test_no_mode_is_refused_and_live_is_named(
    gate_fill: ModuleType, process_env: None, nothing_reached: None
) -> None:
    with pytest.raises(SystemExit, match="--live"):
        gate_fill.main(["--dsn", BENCH])


def test_two_modes_are_refused(
    gate_fill: ModuleType, process_env: None, nothing_reached: None
) -> None:
    with pytest.raises(SystemExit, match="one of --live, --smoke or --report"):
        gate_fill.main(["--dsn", BENCH, "--live", "--smoke", "--payoff", "1", "--tail", "1"])


@pytest.mark.parametrize(
    "given",
    [[], ["--payoff", "10"], ["--tail", "10"]],
    ids=["neither", "payoff-only", "tail-only"],
)
def test_a_live_run_needs_both_caps(
    gate_fill: ModuleType, process_env: None, nothing_reached: None, given: list[str]
) -> None:
    with pytest.raises(SystemExit, match="--payoff and --tail"):
        gate_fill.main(["--dsn", BENCH, "--live", *given])


@pytest.mark.parametrize(
    ("payoff", "tail", "named"),
    [
        pytest.param(2_601, 10, "2,600", id="payoff-over"),
        pytest.param(10, 4_101, "4,100", id="tail-over"),
        pytest.param(-1, 10, "--payoff", id="payoff-negative"),
        pytest.param(10, -1, "--tail", id="tail-negative"),
    ],
)
def test_caps_over_d4s_ceilings_are_refused_before_any_connection(
    gate_fill: ModuleType,
    process_env: None,
    nothing_reached: None,
    payoff: int,
    tail: int,
    named: str,
) -> None:
    with pytest.raises(SystemExit, match=named):
        gate_fill.main(["--dsn", BENCH, "--live", "--payoff", str(payoff), "--tail", str(tail)])


@pytest.mark.parametrize("mode", ["--smoke", "--report"])
def test_caps_go_with_a_live_run_only(
    gate_fill: ModuleType, process_env: None, nothing_reached: None, mode: str
) -> None:
    with pytest.raises(SystemExit, match="--live"):
        gate_fill.main(["--dsn", BENCH, mode, "--payoff", "10", "--tail", "10"])


# --- the tail's ledger --------------------------------------------------------------------------


def test_the_tails_ledger_sums_each_runs_largest_count_and_bounds_each_uncounted_batch(
    gate_fill: ModuleType,
) -> None:
    fill = "mb_cache_fill"
    rows = [  # progress rows as they are read back: task type and status, then progress_data
        {"task_type": fill, "status": "completed", "run_started_at": "a", "calls": {"tail": 1_000}},
        {
            "task_type": fill,
            "status": "completed",
            "run_started_at": "a",
            "calls": {"payoff": 9, "tail": 3_000},
        },
        {"task_type": fill, "status": "completed", "run_started_at": "b", "calls": {"tail": 300}},
        # Stopped with Ctrl-C and swept to failed: its counts are kept and count, and its run gets
        # one more, the call in flight when it was killed: 501.
        {"task_type": fill, "status": "failed", "run_started_at": "b", "calls": {"tail": 500}},
        # Killed while still running, with no tail call yet in its batch: the call in flight may
        # be the tail's, so 200 + 1.
        {"task_type": fill, "status": "completed", "run_started_at": "c", "calls": {"tail": 200}},
        {"task_type": fill, "status": "running", "run_started_at": "c", "calls": {"tail": 200}},
        # A batch that failed keeps no counts: its calls so far and the one in flight...
        {"task_type": fill, "status": "failed", "processed": 3, "total": 100, "error": "boom"},
        # ...never more than a batch...
        {"task_type": fill, "status": "failed", "processed": 100, "total": 100, "error": "boom"},
        # ...and a whole batch when it kept nothing.
        {"task_type": fill, "status": "failed", "error": "boom"},
        # Another task's failed rows have the same shape and count for nothing.
        {"task_type": "mb_enrichment", "status": "failed", "processed": 50, "total": 100},
        {"task_type": "mb_enrichment", "status": "failed", "error": "boom"},
    ]

    ledger = gate_fill.tail_ledger(rows, batch_calls=100)

    assert (ledger.used, ledger.uncounted_batches) == (3_000 + 501 + 201 + 4 + 100 + 100, 3)


def test_an_empty_tails_ledger_is_zero(gate_fill: ModuleType) -> None:
    ledger = gate_fill.tail_ledger([], batch_calls=100)

    assert (ledger.used, ledger.uncounted_batches) == (0, 0)


# --- the report's sums (D14) --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("requests", "refused", "skipped", "needs_a_look"),
    [
        pytest.param(100, 0, 0, False, id="all-answered"),
        pytest.param(100, 37, 0, False, id="63-answers"),  # 1.59 an answer, 37% refused
        pytest.param(100, 38, 0, True, id="62-answers"),  # 1.61 an answer: over 1.6
        pytest.param(100, 30, 8, True, id="skips-are-no-answers"),  # 62 answers again
        pytest.param(5, 5, 0, True, id="no-answer"),
        pytest.param(0, 0, 0, False, id="nothing-asked"),
    ],
)
def test_d14s_lines(
    gate_fill: ModuleType, requests: int, refused: int, skipped: int, needs_a_look: bool
) -> None:
    ratios = gate_fill.d14(requests=requests, refused=refused, skipped=skipped)

    assert ratios.needs_a_look is needs_a_look


def test_d14s_ratios(gate_fill: ModuleType) -> None:
    ratios = gate_fill.d14(requests=100, refused=38, skipped=2)

    assert ratios.answered == 60
    assert ratios.per_answer == pytest.approx(100 / 60)
    assert ratios.refused_share == pytest.approx(0.38)
    assert (gate_fill.REQUESTS_PER_ANSWER, gate_fill.REFUSED_SHARE) == (1.6, 0.40)


def test_a_tiers_requests_are_its_calls_while_none_was_answered_from_cache(
    gate_fill: ModuleType,
) -> None:
    calls = {"payoff": 3, "c68": 0, "tail": 2, "aliases": 1}

    assert gate_fill.tier_requests(calls, requests=6) == calls


def test_the_split_is_unknown_once_a_call_was_answered_from_cache(gate_fill: ModuleType) -> None:
    assert gate_fill.tier_requests({"payoff": 3, "tail": 2}, requests=4) is None


def test_work_left_is_read_at_the_clocks_11_s(gate_fill: ModuleType) -> None:
    assert gate_fill.minutes_at_the_clock(600) == pytest.approx(11.0)
    assert gate_fill.minutes_at_the_clock(0) == 0
