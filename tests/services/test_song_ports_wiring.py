"""The matching code passes phase 4.3 PR 2a's two song ports (artist model phase 4.3 PR 2a, SPEC
S1, D13; AUD-R121; the precedent is test_matching_repos_wiring.py's ``link_repo``).

- ``IdentityMatchingRepos.song_candidates`` (S1: the one song-candidate rule, one read per log
  name) and ``ArtistMatchingRepos.song_rewind`` (D13: a link reopens the name's songs) are
  optional fields defaulting to None, so locked tests that build these dataclasses without
  them keep working. None means: candidates composed from the other ports (no credit reach, no
  merges), and no rewind.
- So that None never reaches production, every place in ``backend/`` and ``scripts/`` that
  builds one passes the port explicitly, and not as None: the identity task and both dry runs
  (``dry_run_matching.py``, ``dry_run_title_scoring.py``) pass ``song_candidates``; the artist
  task and the dry run's artist stage pass ``song_rewind``, so the dry run's song stage sees the
  songs a link reopens, as a run's does.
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
    ("backend/tasks/artist_matching_tasks.py", "ArtistMatchingRepos"),
    ("scripts/dry_run_matching.py", "ArtistMatchingRepos"),
}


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


def test_the_matching_code_always_passes_the_ports() -> None:
    builds = _every_build()

    assert {(path, name) for path, name, _ in builds} >= MUST_BUILD
    assert sorted(key for key, passes in builds.items() if not passes) == []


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
