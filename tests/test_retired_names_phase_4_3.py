r"""Phase 4.3 PR 1's retired names stay retired (artist model phase 4.3, SPEC S6, S8, S9, D1,
D7, D8, D10; C70, AUD-R045).

Every name PR 1 retires has a Retired row of phase 4.3 in ARCHITECTURE.md citing its own ruling
(D10: one ruling per retired group, AUD-R109 to AUD-R119), so ``tests/test_retired_names.py``
keeps it out of ``backend/``, ``frontend/src/``, ``scripts/`` and ``tests/``:

- AUD-R109: ``mapping_rules`` (the table, its index, the domain model, the ports, the fakes and
  the repos' field; S6);
- AUD-R110: the rule tier in both stages, and its matcher;
- AUD-R111: the old artist stage's engine, strategies, builders and helpers (S8);
- AUD-R112: its MusicBrainz outage path;
- AUD-R113: its thresholds and the settings only it read;
- AUD-R114: its zones and mid-band;
- AUD-R115: its D15 exclusion;
- AUD-R116: its cascades (S9 as D8 redefines it: no name is deferred any more);
- AUD-R117: the ``artist_linker`` setting, its modes and its save rule (D1);
- AUD-R118: the old stage's dry run and its flag;
- AUD-R119: the old stage's hold-back (the linker's own stays).

Each sample line below is one the retired code held, verbatim at 7539e5bd (the migration
lines are 0016's, which made the table's name). No 4.3 row reaches a name PR 1 keeps, and
each kept name is still there; the name width keeps its default, 30 (AUD-040 gate 2). A 4.3
row allows only files from a fixed list, each of which names that row. The files PR 1 retires
are gone.

D1 (AUD-R120): the stage asks the harness gate at the run's own thresholds and reads no
setting; ``tests/services/test_linker_always_on.py`` pins what the answer does.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from backend.config import Settings
from backend.domain.enums import MatchTier, ReasonCode, TargetType
from backend.repositories.artist_catalog import ArtistCatalogRepository
from backend.repositories.broadcast_artists import BroadcastArtistRepository
from backend.repositories.broadcast_track_identities import BroadcastTrackIdentityRepository
from backend.services import artist_matching_service, link_gate, linker_service
from backend.services import matching_constants as mc
from backend.services.matching_reasons import format_deferred_retry
from tests.test_retired_names import RetiredRow, find_hits, retired_rows

ROOT = Path(__file__).resolve().parents[1]
SELF = "tests/test_retired_names_phase_4_3.py"

# (ruling, a line the retired code held)
RETIRED = [
    ("AUD-R109", "ALTER TABLE global_mapping_rules RENAME TO mapping_rules;"),
    ("AUD-R109", "ALTER INDEX idx_rules_priority RENAME TO idx_mapping_rules_priority;"),
    ("AUD-R109", "from backend.domain.matching import MappingRule"),
    ("AUD-R109", "class MappingRuleRepository(ABC):"),
    ("AUD-R109", "class PgMappingRuleRepository(MappingRuleRepository):"),
    ("AUD-R109", "from tests.fakes.mapping_rules import FakeMappingRuleRepository"),
    ("AUD-R109", "    rules_repo: MappingRuleRepository"),
    ("AUD-R109", "                    rules_repo=PgMappingRuleRepository(conn),"),
    ("AUD-R109", "            mapping_rules=PgMappingRuleRepository(conn),"),
    ("AUD-R109", "    mapping_rules: PgMappingRuleRepository"),
    ("AUD-R110", "class MappingRuleStrategy:"),
    ("AUD-R110", "class IdentityMappingRuleStrategy:"),
    ("AUD-R110", "            if not rule_matches(rule.source_pattern, sig):"),
    ("AUD-R111", "class ArtistMatchingEngine:"),
    ("AUD-R111", "class ArtistMatchingStrategy(Protocol):"),
    ("AUD-R111", "class NormalizationStrategy:"),
    ("AUD-R111", "class MusicBrainzApiStrategy:"),
    ("AUD-R111", "class TruncatedNameMbStrategy:"),
    ("AUD-R111", "class DeferredRetryStrategy:"),
    (
        "AUD-R111",
        "def build_local_artist_engine(inputs: ArtistEngineInputs) -> ArtistMatchingEngine:",
    ),
    ("AUD-R111", "def build_mb_artist_engine("),
    ("AUD-R111", "class ArtistEngineInputs:"),
    ("AUD-R111", "def resolve_one_name("),
    ("AUD-R111", "def _run_local_phase("),
    ("AUD-R111", "def _run_mb_or_deferred_phase("),
    ("AUD-R111", "def _build_truncated_search_map("),
    ("AUD-R111", "def coalesce_artist_searches("),
    ("AUD-R111", "def _exact_answer(targets: list[str], tier: MatchTier) -> ArtistMatchResult:"),
    ("AUD-R111", "def format_answer_suggested(score: float) -> str:"),
    ("AUD-R111", "def _suggestions("),
    (
        "AUD-R111",
        "    suggested = _suggestions("
        "[(100.0, target, None) for target in sorted(targets)], 100.0)",
    ),
    ("AUD-R111", "            else _suggestions("),
    ("AUD-R112", "class DeferOnMusicBrainzOutage:"),
    ("AUD-R112", "ARTIST_MB_FAILURE_CUTOFF: int = 5"),
    ("AUD-R113", "class ArtistMatchThresholds:"),
    ("AUD-R113", "    mb_auto_link_score: int = 95"),
    ("AUD-R113", "    mb_score_gap: int = 10"),
    ("AUD-R113", "        min_presentation_score=settings.min_presentation_score,"),
    ("AUD-R114", "def _decide_artist_zone("),
    ("AUD-R114", "MB_MIN_CANDIDATE_SCORE: int = 60"),
    ("AUD-R114", "MID_BAND_LOWER: int = 55"),
    ("AUD-R114", "MID_BAND_UPPER: int = 64"),
    ("AUD-R114", "MID_BAND_GAP_THRESHOLD: int = 5"),
    ("AUD-R115", "    def linked_by_lookup(self) -> bool:"),
    (
        "AUD-R115",
        "            c for c in self._all_canonical if c.mbid is not None and not "
        "c.linked_by_lookup",
    ),
    ("AUD-R116", "def _cascade_deferred("),
    ("AUD-R116", "def _cascade_auto_rejected("),
    ("AUD-R117", 'ARTIST_LINKER_SETTING = "artist_linker"'),
    ("AUD-R117", "class LinkerMode(StrEnum):"),
    (
        "AUD-R117",
        "def linker_mode(settings: UserSettingRepository, thresholds: LinkingThresholds) "
        "-> LinkerMode:",
    ),
    ("AUD-R117", "def _check_artist_linker(value: str) -> None:"),
    (
        "AUD-R118",
        "def artist_stage(conn: Conn, client: MusicBrainzApiClient, hook: Hook) -> dict[str, Any]:",
    ),
    ("AUD-R118", "def _artist_thresholds() -> ArtistMatchThresholds:"),
    ("AUD-R118", "def _follows_linker(conn: Conn) -> bool:"),
    ("AUD-R118", '        "--linker",'),
    ("AUD-R118", "def _dry_run_linker("),
    ("AUD-R119", "def hold_back_refused_link("),
]

# Names PR 1 keeps: no 4.3 row may reach one.
KEPT = [
    "MIN_PRESENTATION_SCORE",
    "SONG_MIN_PRESENTATION_SCORE",
    "MAX_ARTIST_SUGGESTIONS",
    "MB_AUTO_LINK_SCORE",
    "MB_SCORE_GAP",
    "SONG_MB_FAILURE_CUTOFF",
    "from backend.services import link_gate",
    "    if link_gate.harness_passed(repos.linker.thresholds):",
    "ReasonCode.DEFERRED_RETRY",
    "format_deferred_retry()",
    "bulk_defer_by_artist(",
    "bulk_reject_by_artist(",
    "reset_deferred_by_ids(",
    "reset_deferred_by_artist_ids(",
    "strong_match_threshold",
    "broadcast_name_max_len",
    "class ArtistMatchResult:",
    "def matcher_answer(result: ArtistMatchResult) -> MatcherAnswer:",
    "def listed_name_result() -> ArtistMatchResult:",
    "MatchTier.NORMALIZATION",
    "MatchTier.MUSICBRAINZ_API",
    "TargetType.ARTIST",
    "    def list_all(self) -> list[Artist]:",
    "def _hold_back_rejected(name: BroadcastArtist, answer: MatcherAnswer, links: Links):",
    "def _artist_repos(conn: Conn, cache: ReadOnlyMusicBrainzCache) -> ArtistMatchingRepos:",
    "def _without_targets(answer: MatcherAnswer, refused: set[str]) -> MatcherAnswer:",
    'PURGE_COUNT_KEYS = ("missing_purged", "purge_matches_released", "purge_held_back")',
    "def resolve_one_line(",
    "def _suggestions(conn: Conn) -> list[dict[str, Any]]:",
    "    assert _suggestions(conn) == []",
    "tests/scripts/test_dry_run_linker.py",
    "tests/services/test_artist_stage_outage_defer.py",
    "library_suggestions",
]

# The files a 4.3 row may allow: mentions that stay true.
ALLOWED = {
    SELF,
    "tests/integration/test_mapping_rules_retired_pg.py",
    "tests/integration/test_linker_always_on_pg.py",
    "tests/audit/test_rulings_phase_4_3_pr1.py",
    "tests/services/test_placeholder_list_wiring.py",
    "tests/services/test_linker_gate.py",
    "tests/routers/test_matching.py",
    "tests/scripts/test_link_check_sample.py",
    "tests/audit/test_rulings_phase_4_1_pr1.py",
    "tests/audit/test_rulings_phase_4_2_pr2.py",
}

RETIRED_FILES = [
    "backend/db/repositories/mapping_rules.py",
    "backend/repositories/mapping_rules.py",
    "tests/fakes/mapping_rules.py",
    "tests/services/test_artist_matching_engine.py",
    "tests/services/test_artist_matching_strategies.py",
    "tests/test_artist_matching.py",
    "tests/services/test_artist_linking_matching.py",
    "tests/services/test_artist_stage_mb_outage.py",
]

RULINGS = [f"AUD-R{n}" for n in range(109, 120)]


def _phase_4_3() -> list[RetiredRow]:
    return [row for row in retired_rows() if row.phase == "4.3"]


def _reached_by(line: str, rows: list[RetiredRow]) -> list[str]:
    return [row.ruling for row in rows if any(re.search(p, line) for p in row.patterns)]


@pytest.mark.parametrize(("ruling", "line"), RETIRED)
def test_each_retired_name_has_a_phase_4_3_row_citing_its_ruling(ruling: str, line: str) -> None:
    assert ruling in _reached_by(line, _phase_4_3()), (ruling, line)


@pytest.mark.parametrize("line", KEPT)
def test_no_4_3_row_reaches_a_name_pr_1_keeps(line: str) -> None:
    assert _reached_by(line, _phase_4_3()) == []


def _write_samples(root: Path, lines: list[str], newline: str) -> list[str]:
    """Each line in its own scanned file, between other lines; returns the files' paths."""
    paths = []
    for number, line in enumerate(lines):
        rel = f"backend/sample_{number}.py"
        text = newline.join(["x = 1", line, "    y,", ")", ""])
        (root / "backend").mkdir(exist_ok=True)
        (root / rel).write_bytes(text.encode("utf-8"))
        paths.append(rel)
    return paths


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_the_scan_finds_each_retired_sample_inside_a_file(tmp_path: Path, newline: str) -> None:
    """What the 0c scan does, not only the row's regex on one line: each sample sits mid-file
    (a call broken over lines included), with LF and with CRLF endings."""
    paths = _write_samples(tmp_path, [line for _, line in RETIRED], newline)
    found = {(hit.ruling, hit.path) for hit in find_hits(tmp_path, _phase_4_3())}

    missing = [
        (ruling, line)
        for (ruling, line), path in zip(RETIRED, paths, strict=True)
        if (ruling, path) not in found
    ]
    assert missing == []


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_the_scan_finds_no_kept_sample_inside_a_file(tmp_path: Path, newline: str) -> None:
    _write_samples(tmp_path, KEPT, newline)

    assert [str(hit) for hit in find_hits(tmp_path, _phase_4_3())] == []


def test_the_4_3_rows_are_one_per_ruling_with_named_allowed_files() -> None:
    rows = _phase_4_3()

    assert sorted(row.ruling for row in rows) == RULINGS
    assert sorted({path for row in rows for path in row.allowed} - ALLOWED) == []
    unnamed = [
        (row.ruling, path)
        for row in rows
        for path in row.allowed
        if not any(re.search(p, (ROOT / path).read_text(encoding="utf-8")) for p in row.patterns)
    ]
    assert unnamed == []


def test_the_retired_files_are_gone() -> None:
    assert [path for path in RETIRED_FILES if (ROOT / path).exists()] == []


def test_the_kept_names_are_still_there() -> None:
    assert isinstance(mc.MIN_PRESENTATION_SCORE, int)
    assert isinstance(mc.MAX_ARTIST_SUGGESTIONS, int)
    assert isinstance(mc.MB_AUTO_LINK_SCORE, int)
    assert isinstance(mc.MB_SCORE_GAP, int)
    assert callable(link_gate.harness_passed)
    assert ReasonCode.DEFERRED_RETRY.value == "DEFERRED_RETRY"
    assert callable(format_deferred_retry)
    assert callable(BroadcastTrackIdentityRepository.bulk_defer_by_artist)
    assert callable(BroadcastTrackIdentityRepository.bulk_reject_by_artist)
    assert callable(BroadcastTrackIdentityRepository.reset_deferred_by_artist_ids)
    assert callable(BroadcastArtistRepository.reset_deferred_by_ids)
    assert {"strong_match_threshold", "broadcast_name_max_len"} <= set(Settings.model_fields)
    # AUD-040 gate 2's pin (30 -> 29 survived a mutation run): the width the linker's
    # thresholds and the cache fill read; its other pins retired with the old stage.
    assert Settings.model_fields["broadcast_name_max_len"].default == 30
    assert callable(artist_matching_service.matcher_answer)
    assert callable(artist_matching_service.listed_name_result)
    assert artist_matching_service.ArtistMatchResult.__name__ == "ArtistMatchResult"
    assert {MatchTier.NORMALIZATION.value, MatchTier.MUSICBRAINZ_API.value} <= {
        t.value for t in MatchTier
    }
    assert TargetType.ARTIST.value == "artist"
    assert callable(ArtistCatalogRepository.list_all)
    assert callable(linker_service._hold_back_rejected)
    assert callable(linker_service._without_targets)
    dry_run = (ROOT / "scripts" / "dry_run_matching.py").read_text(encoding="utf-8")
    assert "\ndef _artist_repos(" in dry_run


def test_the_retired_settings_are_gone() -> None:
    """AUD-R113: the settings only the old stage read are no longer fields."""
    gone = {"mb_auto_link_score", "mb_score_gap", "min_presentation_score"}
    assert sorted(gone & set(Settings.model_fields)) == []


# --- D1 (AUD-R120): the stage asks the gate, and reads no setting ------------------------------


def _function(tree: ast.Module, name: str) -> ast.FunctionDef:
    [found] = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    return found


def test_the_stage_asks_the_gate_at_the_runs_thresholds() -> None:
    """The one gate call in ``match_artists_for_playlist`` is
    ``link_gate.harness_passed(repos.linker.thresholds)``, and the service module imports no
    setting store."""
    path = ROOT / "backend/services/artist_matching_service.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    stage = _function(tree, "match_artists_for_playlist")

    calls = [
        ast.unparse(n)
        for n in ast.walk(stage)
        if isinstance(n, ast.Call) and ast.unparse(n.func).endswith("harness_passed")
    ]
    assert calls == ["link_gate.harness_passed(repos.linker.thresholds)"]
    imported = {
        n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module is not None
    }
    assert sorted(m for m in imported if "setting" in m) == []
