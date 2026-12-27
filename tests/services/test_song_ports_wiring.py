"""The matching code passes phase 4.3 PR 2a's two song ports (artist model phase 4.3 PR 2a, SPEC
S1, D13; AUD-R121; the precedent is test_matching_repos_wiring.py's ``link_repo``).

- ``IdentityMatchingRepos.song_candidates`` (S1: the one song-candidate rule, one read per log
  name) and ``ArtistMatchingRepos.song_rewind`` (D13: a link reopens the name's songs) are
  optional fields defaulting to None, so locked tests that build these dataclasses without
  them keep working. None means: candidates composed from the other ports (no credit reach, no
  merges), and no rewind.
- So that None never reaches production, every place in ``backend/`` and ``scripts/`` that
  builds an ``IdentityMatchingRepos`` passes ``song_candidates`` explicitly, and not as None:
  the identity task and both dry runs (``dry_run_matching.py``, ``dry_run_title_scoring.py``).
- ``song_rewind`` writes, so exactly one build passes it, the artist task's
  (``song_rewind=track_identity_repo``, the stage's own song repository). The dry run's
  ``ArtistMatchingRepos`` is read-only and never runs the stage (its linker stage calls
  ``plan_name``), so it passes none.
"""

from __future__ import annotations

import ast
import dataclasses
from collections.abc import Iterator
from pathlib import Path

import pytest

from backend.services.artist_matching_service import ArtistMatchingRepos
from backend.services.identity_matching_service import IdentityMatchingRepos

ROOT = Path(__file__).resolve().parents[2]
SCANNED = ("backend", "scripts")
PORTS = {"IdentityMatchingRepos": "song_candidates", "ArtistMatchingRepos": "song_rewind"}
MUST_BUILD = {
    ("backend/tasks/identity_matching_tasks.py", "IdentityMatchingRepos"),
    ("scripts/dry_run_matching.py", "IdentityMatchingRepos"),
    ("scripts/dry_run_title_scoring.py", "IdentityMatchingRepos"),
}
REWIND_BUILDS = {"backend/tasks/artist_matching_tasks.py"}


def _builds(source: str) -> Iterator[tuple[str, int, ast.Call]]:
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        if name in PORTS:
            yield str(name), node.lineno, node


def _passes_its_port(name: str, call: ast.Call) -> bool:
    port = next((k.value for k in call.keywords if k.arg == PORTS[name]), None)
    return port is not None and not (isinstance(port, ast.Constant) and port.value is None)


def _every_build() -> dict[tuple[str, str, int], bool]:
    found: dict[tuple[str, str, int], bool] = {}
    for top in SCANNED:
        for path in sorted((ROOT / top).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            relative = path.relative_to(ROOT).as_posix()
            for name, line, call in _builds(path.read_text(encoding="utf-8")):
                found[relative, name, line] = _passes_its_port(name, call)
    return found


@pytest.mark.parametrize(
    ("repos", "port"),
    [(IdentityMatchingRepos, "song_candidates"), (ArtistMatchingRepos, "song_rewind")],
    ids=["song_candidates", "song_rewind"],
)
def test_each_port_is_an_optional_field_defaulting_to_none(repos: type, port: str) -> None:
    fields = {f.name: f for f in dataclasses.fields(repos)}

    assert port in fields, repos.__name__
    assert fields[port].default is None, repos.__name__


def test_the_matching_code_always_passes_the_candidate_port() -> None:
    builds = {k: v for k, v in _every_build().items() if k[1] == "IdentityMatchingRepos"}

    assert {(path, name) for path, name, _ in builds} >= MUST_BUILD
    assert sorted(key for key, passes in builds.items() if not passes) == []


def test_only_the_artist_task_passes_the_rewind_port() -> None:
    builds = {k: v for k, v in _every_build().items() if k[1] == "ArtistMatchingRepos"}

    assert {path for path, _, _ in builds} >= REWIND_BUILDS | {"scripts/dry_run_matching.py"}
    assert {path for (path, _, _), passes in builds.items() if passes} == REWIND_BUILDS


def test_the_artist_task_passes_its_own_song_repository() -> None:
    source = (ROOT / "backend/tasks/artist_matching_tasks.py").read_text(encoding="utf-8")
    [(_, _, call)] = [b for b in _builds(source) if b[0] == "ArtistMatchingRepos"]
    port = next(k.value for k in call.keywords if k.arg == "song_rewind")

    assert isinstance(port, ast.Name) and port.id == "track_identity_repo"


def test_the_scan_reads_a_build() -> None:
    passes = (
        "IdentityMatchingRepos(match_repo=m, song_candidates=PgSongCandidateRepository(conn))\n"
        "service.ArtistMatchingRepos(linker=l, song_rewind=songs)\n"
    )
    fails = (
        "IdentityMatchingRepos(match_repo=m)\n"
        "ArtistMatchingRepos(linker=l, song_rewind=None)\n"
        "IdentityMatchingRepos(match_repo=m, song_rewind=songs)\n"
    )

    assert [_passes_its_port(n, c) for n, _, c in _builds(passes)] == [True, True]
    assert [_passes_its_port(n, c) for n, _, c in _builds(fails)] == [False, False, False]
