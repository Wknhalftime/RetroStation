"""The ruling that lookups read the local MusicBrainz copy first (AUD-R107; builds on AUD-R017,
AUD-R102, AUD-R105 and AUD-R106).

AUD-R107 records Lance's 2026-12-13 words (session local_3d44b561): the API client stays, and his
local copy of the MusicBrainz database answers lookups by MBID first, chosen on the Settings page as
"Local MusicBrainz DB" or "MusicBrainz API". He confirmed the October plan's D1, D2, D4 and D6
("Yes, all four"). Master reserved the number for the artist model (master PR #292, 3bfdc4bf), so
this branch's ARCHITECTURE.md rule 3 reads as master's does, line for line, and the last ledger
line is R107 (these two checks moved here from R106's audit test). ARCHITECTURE.md names the
worker's new entry module, says mirror reads are not paced, and says what the API process reads.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.audit.test_rulings_ledger import parse_check

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "audit" / "rulings.jsonl"
ARCHITECTURE = ROOT / "ARCHITECTURE.md"

R107_CHECK = (
    "Check: tests/services/test_mb_mirror_first.py (4.1), "
    "tests/services/test_mb_mirror_wiring.py (4.1), "
    "tests/services/test_mb_source.py (4.1), "
    "tests/routers/test_mb_mirror_lifespan.py (4.1), "
    "tests/routers/test_mb_source_route.py (4.1), "
    "tests/integration/test_mb_mirror_schema_error_pg.py (4.1), "
    "tests/integration/test_mb_source_pg.py (4.1), "
    "tests/audit/test_rulings_mirror_first.py (4.1), "
    "tests/services/test_mb_mirror_parity.py (4.1)."
)

# Master's rule 3 (master PR #292, 3bfdc4bf), as master wraps it.
RULE_3 = [
    "3. **Decisions live in `audit/rulings.jsonl`.** A ruling left PROPOSED for more than a "
    "week is",
    "   treated as rejected. AUD-R032 to AUD-R099 are reserved for the artist model, which reaches",
    "   master in one merge and adds rulings in each phase. AUD-R105, AUD-R106 and AUD-R107 are "
    "the",
    "   artist model's too (the MusicBrainz client obeying Retry-After, the cache fill's adaptive",
    "   waits, and lookups that read the local MusicBrainz copy first), so the next ruling on "
    "master",
    "   is AUD-R108.",
]

API_PROCESS = (
    "The API process reads only the copy's replication date, for the settings page; it never "
    "looks anything up there."
)


def _ruling(ruling_id: str) -> dict[str, Any]:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()
    [entry] = [e for e in map(json.loads, lines) if e["id"] == ruling_id]
    return dict(entry)


def _flat(text: str) -> str:
    """ARCHITECTURE.md wraps at 100 columns: compare sentences with the wrapping undone."""
    return " ".join(text.split())


def test_r107_reads_the_local_copy_first() -> None:
    ruling = _ruling("AUD-R107")

    assert (ruling["status"], ruling["date"]) == ("ACTIVE", "2026-12-13")
    assert {"AUD-R017", "AUD-R102", "AUD-R105", "AUD-R106"} <= set(ruling["refs"])
    assert ruling["ruling"].endswith(R107_CHECK)
    for words in (
        "worker_main",
        "MB_MIRROR_",
        "mirror_first",
        "MusicBrainzApiClient",
        "never an answer",
        "gid redirect",
        "Malformed MBIDs",
        "Name searches never read the copy",
        "not paced",
        "_fetch",
        "AUD-R105",
        "musicbrainz_cache",
        "read-only",
        "3 s",
        "MusicBrainzMirrorError",
        "mirror_hits",
        "musicbrainz_source",
        "local_db",
        "once per task run",
        "StorageUnavailableError",
        API_PROCESS,
        "huey_app.huey",
        "opt-in",
        "MB_MIRROR_PARITY=1",
    ):
        assert words in ruling["ruling"], words
    for words in (
        "fast responcese",
        "We can use our local one for now",
        "local muscibrainz db",
        "Yes, all four",
        "local_3d44b561",
    ):
        assert words in ruling["rationale"], words


def test_r107_supersedes_nothing() -> None:
    assert _ruling("AUD-R107")["supersedes"] == []


def test_r107s_check_parses() -> None:
    """The ledger's Check form is enforced only for R032 to R099; R107 keeps it anyway."""
    check = parse_check(_ruling("AUD-R107")["ruling"])

    assert check is not None
    assert ("tests/audit/test_rulings_mirror_first.py", "4.1") in check.files
    assert ("tests/services/test_mb_mirror_parity.py", "4.1") in check.files


def test_the_last_line_of_the_ledger_is_r107() -> None:
    lines = LEDGER.read_text(encoding="utf-8").splitlines()

    assert json.loads(lines[-1])["id"] == "AUD-R107"


def test_the_rulings_it_builds_on_still_stand() -> None:
    for ruling_id in ("AUD-R017", "AUD-R102", "AUD-R105", "AUD-R106"):
        assert _ruling(ruling_id)["status"] == "ACTIVE", ruling_id


def test_rule_3_reads_as_masters() -> None:
    lines = ARCHITECTURE.read_text(encoding="utf-8").splitlines()
    [start] = [n for n, line in enumerate(lines) if line.startswith("3. **Decisions live in")]

    assert lines[start : start + len(RULE_3)] == RULE_3
    assert not lines[start + len(RULE_3)].startswith("   ")  # nothing more in the item


def test_the_process_table_runs_the_worker_from_its_entry_module() -> None:
    lines = ARCHITECTURE.read_text(encoding="utf-8").splitlines()
    [worker] = [line for line in lines if line.startswith("| `worker` |")]

    assert "`backend.tasks.worker_main.huey -w 1`" in worker


def test_the_pacing_bullet_says_mirror_reads_are_not_paced() -> None:
    text = ARCHITECTURE.read_text(encoding="utf-8")
    start = text.index("- **MusicBrainz is paced per machine, not per process**")
    bullet = _flat(text[start : text.index("\n- ", start + 1)])

    assert "AUD-R107" in bullet
    assert "mirror reads are not paced; every API request still is" in bullet


def test_architecture_says_what_the_api_process_reads() -> None:
    assert API_PROCESS in _flat(ARCHITECTURE.read_text(encoding="utf-8"))
