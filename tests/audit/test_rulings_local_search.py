"""The ruling that the cache fill's name searches read the local MusicBrainz search service
first (AUD-R108; amends AUD-R107 for the cache fill, builds on AUD-R093, AUD-R102, AUD-R105 and
AUD-R106).

AUD-R108 records Lance's 2026-12-14 words (coordinator session local_7f8f657b): "Ok go ahead and
set up a local db search option but allow the old APi code to stay. If there is a pythonic way to
do that please do it". Master reserved the number for the artist model (master PR #295), so this
branch's ARCHITECTURE.md rule 3 reads as master's does, line for line, and the last ledger line
is R108 (these two checks moved here from R107's audit test). The pacing bullet says local search
requests are not paced, and keeps R107's sentence. The ruling names the cache's source column
(ask 7), and its rationale quotes the options Lance picked for the design's asks.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.audit.test_rulings_ledger import parse_check

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "audit" / "rulings.jsonl"
ARCHITECTURE = ROOT / "ARCHITECTURE.md"

LANCE = (
    "Ok go ahead and set up a local db search option but allow the old APi code to stay. If "
    "there is a pythonic way to do that please do it"
)

# The options Lance picked for the design's asks, 2026-12-14, as the coordinator relayed them.
LANCE_ANSWERS = (
    '"Local run 7 (Recommended)"',
    '"Keep every hit (Recommended)"',
    '"Add a source column"',
    '"Yes, merge + defaults (Recommended)"',
)

R108_CHECK = (
    "Check: tests/services/test_mb_endpoint.py (4.1), "
    "tests/services/test_mb_local_search.py (4.1), "
    "tests/tasks/test_cache_fill_local_search.py (4.1), "
    "tests/integration/test_mb_cache_source_pg.py (4.1), "
    "tests/audit/test_rulings_local_search.py (4.1), "
    "tests/scripts/test_gate_fill_local.py (4.2), "
    "tests/scripts/test_gate_fill_local_pg.py (4.2), "
    "tests/scripts/test_parity_local_search.py (4.2)."
)

# Master's rule 3 (master PR #295, merged 2026-12-15 UTC as 0ba4713b), as master wraps it.
RULE_3 = [
    "3. **Decisions live in `audit/rulings.jsonl`.** A ruling left PROPOSED for more than a "
    "week is",
    "   treated as rejected. AUD-R032 to AUD-R099 are reserved for the artist model, which reaches",
    "   master in one merge and adds rulings in each phase. AUD-R105 to AUD-R108 are the artist",
    "   model's too (the MusicBrainz client obeying Retry-After, the cache fill's adaptive waits,",
    "   lookups that read the local MusicBrainz copy first, and the cache fill's name searches "
    "that",
    "   read the local search service first), so the next ruling on master is AUD-R109.",
]

R107_PACING = "mirror reads are not paced; every API request still is"
R108_PACING = (
    "The cache fill's name searches may read the local search service first (AUD-R108): local "
    "search requests are not paced and never hold or wait on the clock; every musicbrainz.org "
    "request still is."
)


def _ruling(ruling_id: str) -> dict[str, Any]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    [entry] = [e for e in map(json.loads, lines) if e["id"] == ruling_id]
    return dict(entry)


def _flat(text: str) -> str:
    """ARCHITECTURE.md wraps at 100 columns: compare sentences with the wrapping undone."""
    return " ".join(text.split())


def test_r108_sends_the_fills_name_searches_to_the_local_search_service() -> None:
    ruling = _ruling("AUD-R108")

    assert (ruling["status"], ruling["date"]) == ("ACTIVE", "2026-12-14")
    assert {"AUD-R093", "AUD-R102", "AUD-R105", "AUD-R106", "AUD-R107"} <= set(ruling["refs"])
    assert ruling["ruling"].startswith("Amends AUD-R107 for the cache fill")
    assert ruling["ruling"].endswith(R108_CHECK)
    for words in (
        "MbEndpoint",
        "MUSICBRAINZ_ORG",
        "MusicBrainzApiClient",
        "local_endpoint",
        "loopback",
        "LocalSearchClient",
        "search_recordings_by_name_title",
        "search_recording",
        "cache_fill_tasks._batch",
        "never in MirrorFirstClient",
        "local search requests are not paced",
        "Retry-After",
        "7 days",
        "MB_LOCAL_SEARCH_URL",
        "musicbrainz_search_source",
        "musicbrainz_source moves no search",
        "LocalSearchUnavailableError",
        "no fallback to the website",
        "--local-search",
        "LOCAL_LIVE_KINDS",
        "scripts/parity_local_search.py",
        "NoCache",
        "mb_cache.source",
        "0060_mb_cache_source",
    ):
        assert words in ruling["ruling"], words
    for words in (LANCE, "local_7f8f657b", *LANCE_ANSWERS):
        assert words in ruling["rationale"], words


def test_r108_supersedes_nothing() -> None:
    assert _ruling("AUD-R108")["supersedes"] == []


def test_r108s_check_parses() -> None:
    """The ledger's Check form is enforced only for R032 to R099; R108 keeps it anyway."""
    check = parse_check(_ruling("AUD-R108")["ruling"])

    assert check is not None
    assert ("tests/audit/test_rulings_local_search.py", "4.1") in check.files
    assert ("tests/scripts/test_parity_local_search.py", "4.2") in check.files
    assert check.pending == ()


def test_the_last_line_of_the_ledger_is_r108() -> None:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()

    assert json.loads(lines[-1])["id"] == "AUD-R108"


def test_the_rulings_it_builds_on_still_stand() -> None:
    for ruling_id in ("AUD-R093", "AUD-R102", "AUD-R105", "AUD-R106", "AUD-R107"):
        assert _ruling(ruling_id)["status"] == "ACTIVE", ruling_id


def test_rule_3_reads_as_masters() -> None:
    lines = ARCHITECTURE.read_text(encoding="utf-8").splitlines()
    [start] = [n for n, line in enumerate(lines) if line.startswith("3. **Decisions live in")]

    assert lines[start : start + len(RULE_3)] == RULE_3
    assert not lines[start + len(RULE_3)].startswith("   ")  # nothing more in the item


def test_the_pacing_bullet_says_local_search_requests_are_not_paced() -> None:
    text = ARCHITECTURE.read_text(encoding="utf-8")
    start = text.index("- **MusicBrainz is paced per machine, not per process**")
    bullet = _flat(text[start : text.index("\n- ", start + 1)])

    assert R108_PACING in bullet
    assert R107_PACING in bullet  # R107's sentence stays
