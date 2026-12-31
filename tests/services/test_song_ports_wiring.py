"""The matching code passes phase 4.3 PR 2a's two song ports (artist model phase 4.3 PR 2a, SPEC
S1, D13; AUD-R121; the precedent is test_matching_repos_wiring.py's ``link_repo``).

- ``IdentityMatchingRepos.song_candidates`` (S1: the one song-candidate rule, one read per log
  name) and ``ArtistMatchingRepos.song_rewind`` (D13: a link reopens the name's songs) are
  optional fields defaulting to None, so locked tests that build these dataclasses without
  them keep working. None means: candidates composed from the other ports (no credit reach, no
  merges), and no rewind.
- So that None never reaches production, every place in ``backend/`` and ``scripts/`` that
  builds an ``IdentityMatchingRepos`` passes ``song_candidates`` explicitly, and not as None.
  The identity task and both dry runs (``dry_run_matching.py``, ``dry_run_title_scoring.py``)
  pass a ``PgSongCandidateRepository``: the keyword's value is a ``PgSongCandidateRepository(
  ...)`` call, or a name that the same function binds only to such a call. No behavioural test
  drives these three builds, so this check is what pins them.
- ``song_rewind`` writes, so exactly one build passes it, the artist task's. Its value is the
  stage's own song repository: a name that the same function binds only to a
  ``PgBroadcastTrackIdentityRepository(...)`` call (today ``track_identity_repo``, which the
  stage's D8 reset already uses), never a second repository built in the call. The dry run's
  ``ArtistMatchingRepos`` is read-only and never runs the stage (its linker stage calls
  ``plan_name``), so it passes none.
"""

from __future__ import annotations

import ast
import dataclasses
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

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
CANDIDATES = "PgSongCandidateRepository"
SONGS = "PgBroadcastTrackIdentityRepository"

Scope = ast.Module | ast.FunctionDef | ast.AsyncFunctionDef
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


class Build(NamedTuple):
    """One ``IdentityMatchingRepos(...)`` or ``ArtistMatchingRepos(...)`` call, with the
    innermost function around it (the module for a call outside any function)."""

    path: str
    name: str
    line: int
    call: ast.Call
    scope: Scope


def _called(node: ast.AST) -> str | None:
    """The name a call calls (``Foo(...)`` or ``module.Foo(...)``); None for anything else."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _own_nodes(scope: Scope) -> Iterator[ast.AST]:
    """The nodes of *scope* itself, not those of a function nested in it (a lambda's are
    its scope's: a lambda binds no name a build could pass)."""
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, _FUNCTIONS):
            stack.extend(ast.iter_child_nodes(node))


def _scopes(tree: ast.Module) -> Iterator[Scope]:
    yield tree
    for node in ast.walk(tree):
        if isinstance(node, _FUNCTIONS):
            yield node


def _builds(source: str, path: str = "<snippet>") -> list[Build]:
    found = [
        Build(path, str(_called(node)), node.lineno, node, scope)
        for scope in _scopes(ast.parse(source))
        for node in _own_nodes(scope)
        if isinstance(node, ast.Call) and _called(node) in PORTS
    ]
    return sorted(found, key=lambda b: (b.line, b.call.col_offset))


def _port(build: Build) -> ast.expr | None:
    return next((k.value for k in build.call.keywords if k.arg == PORTS[build.name]), None)


def _passes_its_port(build: Build) -> bool:
    port = _port(build)
    return port is not None and not (isinstance(port, ast.Constant) and port.value is None)


def _binds_only(scope: Scope, var: str, ctor: str) -> bool:
    """Whether *scope* binds *var*, and binds it only by ``var = ctor(...)``: a parameter, a
    ``with``/``for`` target, an unpacking or any other value makes it False."""
    bindings = 0
    by_ctor = 0
    if isinstance(scope, _FUNCTIONS):
        params = scope.args
        every = [*params.posonlyargs, *params.args, *params.kwonlyargs]
        every += [a for a in (params.vararg, params.kwarg) if a is not None]
        bindings += sum(1 for a in every if a.arg == var)
    for node in _own_nodes(scope):
        if isinstance(node, ast.Name) and node.id == var and isinstance(node.ctx, ast.Store):
            bindings += 1
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        if _called(value) == ctor:
            by_ctor += sum(1 for t in targets if isinstance(t, ast.Name) and t.id == var)
    return bindings > 0 and by_ctor == bindings


def _passes_the_pg_candidates(build: Build) -> bool:
    port = _port(build)
    if port is None:
        return False
    if _called(port) == CANDIDATES:
        return True
    return isinstance(port, ast.Name) and _binds_only(build.scope, port.id, CANDIDATES)


def _passes_its_own_song_repository(build: Build) -> bool:
    port = _port(build)
    return isinstance(port, ast.Name) and _binds_only(build.scope, port.id, SONGS)


def _every_build(name: str) -> list[Build]:
    found: list[Build] = []
    for top in SCANNED:
        for path in sorted((ROOT / top).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            relative = path.relative_to(ROOT).as_posix()
            found += _builds(path.read_text(encoding="utf-8"), relative)
    return [b for b in found if b.name == name]


@pytest.mark.parametrize(
    ("repos", "port"),
    [(IdentityMatchingRepos, "song_candidates"), (ArtistMatchingRepos, "song_rewind")],
    ids=["song_candidates", "song_rewind"],
)
def test_each_port_is_an_optional_field_defaulting_to_none(repos: type, port: str) -> None:
    fields = {f.name: f for f in dataclasses.fields(repos)}

    assert port in fields, repos.__name__
    assert fields[port].default is None, repos.__name__


def test_each_port_is_where_the_contract_puts_it() -> None:
    """Guard (holds on the stub base): ``ArtistMatchingRepos`` ends ``placeholders``,
    ``song_rewind`` (contract.md:73-74 adds it after ``placeholders``), and ``song_candidates``
    is the last field of ``IdentityMatchingRepos`` (contract.md:217). Positional builds of
    either dataclass keep their meaning only if the new port is appended there."""
    artist = [f.name for f in dataclasses.fields(ArtistMatchingRepos)]
    identity = [f.name for f in dataclasses.fields(IdentityMatchingRepos)]

    assert artist[-2:] == ["placeholders", "song_rewind"], artist
    assert identity[-1] == "song_candidates", identity


def test_the_matching_code_always_passes_the_candidate_port() -> None:
    builds = _every_build("IdentityMatchingRepos")

    assert {(b.path, b.name) for b in builds} >= MUST_BUILD
    assert sorted((b.path, b.line) for b in builds if not _passes_its_port(b)) == []


def test_the_task_and_both_dry_runs_pass_the_pg_candidate_repository() -> None:
    builds = [b for b in _every_build("IdentityMatchingRepos") if (b.path, b.name) in MUST_BUILD]

    assert {(b.path, b.name) for b in builds} == MUST_BUILD
    assert sorted((b.path, b.line) for b in builds if not _passes_the_pg_candidates(b)) == []


def test_only_the_artist_task_passes_the_rewind_port() -> None:
    builds = _every_build("ArtistMatchingRepos")

    assert {b.path for b in builds} >= REWIND_BUILDS | {"scripts/dry_run_matching.py"}
    assert {b.path for b in builds if _passes_its_port(b)} == REWIND_BUILDS


def test_the_artist_task_passes_its_own_song_repository() -> None:
    path = "backend/tasks/artist_matching_tasks.py"
    source = (ROOT / path).read_text(encoding="utf-8")
    [build] = [b for b in _builds(source, path) if b.name == "ArtistMatchingRepos"]

    assert _passes_its_own_song_repository(build)


def test_the_scan_reads_a_build() -> None:
    """Guard (holds today): a self-test of the scan's not-None check, on snippets."""
    passes = (
        "IdentityMatchingRepos(match_repo=m, song_candidates=PgSongCandidateRepository(conn))\n"
        "service.ArtistMatchingRepos(linker=l, song_rewind=songs)\n"
    )
    fails = (
        "IdentityMatchingRepos(match_repo=m)\n"
        "ArtistMatchingRepos(linker=l, song_rewind=None)\n"
        "IdentityMatchingRepos(match_repo=m, song_rewind=songs)\n"
    )

    assert [_passes_its_port(b) for b in _builds(passes)] == [True, True]
    assert [_passes_its_port(b) for b in _builds(fails)] == [False, False, False]


def test_the_scan_requires_the_pg_candidate_repository() -> None:
    """Guard (holds today): a self-test of the strict candidate check, on snippets. A direct
    call, or a name its function binds only to one, passes; anything else that is not None
    (another class, a name bound elsewhere or to something else) fails."""
    passes = (
        "IdentityMatchingRepos(song_candidates=PgSongCandidateRepository(conn))\n"
        "IdentityMatchingRepos(song_candidates=repos.PgSongCandidateRepository(conn))\n"
        "def build(conn):\n"
        "    candidates = PgSongCandidateRepository(conn)\n"
        "    return IdentityMatchingRepos(song_candidates=candidates)\n"
        "def typed(conn):\n"
        "    candidates: SongCandidateRepository = PgSongCandidateRepository(conn)\n"
        "    return IdentityMatchingRepos(song_candidates=candidates)\n"
    )
    fails = (
        "IdentityMatchingRepos(song_candidates=SkipStepB(files))\n"
        "def other_class(conn):\n"
        "    candidates = SkipStepB(PgLibraryFileRepository(conn))\n"
        "    return IdentityMatchingRepos(song_candidates=candidates)\n"
        "def maybe_none(conn, live):\n"
        "    candidates = PgSongCandidateRepository(conn) if live else None\n"
        "    return IdentityMatchingRepos(song_candidates=candidates)\n"
        "def rebound(conn):\n"
        "    candidates = PgSongCandidateRepository(conn)\n"
        "    candidates = wrap(candidates)\n"
        "    return IdentityMatchingRepos(song_candidates=candidates)\n"
        "def a_parameter(candidates):\n"
        "    return IdentityMatchingRepos(song_candidates=candidates)\n"
        "def binds(conn):\n"
        "    candidates = PgSongCandidateRepository(conn)\n"
        "def another_function(conn):\n"
        "    return IdentityMatchingRepos(song_candidates=candidates)\n"
    )

    assert [_passes_the_pg_candidates(b) for b in _builds(passes)] == [True] * 4
    assert [_passes_its_port(b) for b in _builds(fails)] == [True] * 6
    assert [_passes_the_pg_candidates(b) for b in _builds(fails)] == [False] * 6


def test_the_scan_requires_the_stages_own_song_repository() -> None:
    """Guard (holds today): a self-test of the rewind check, on snippets. Only a name its
    function binds to a ``PgBroadcastTrackIdentityRepository(...)`` call passes: a second
    repository built in the call is not the stage's own."""
    passes = (
        "def stage(conn):\n"
        "    songs = PgBroadcastTrackIdentityRepository(conn)\n"
        "    songs.reset_deferred_by_artist_ids(ids)\n"
        "    return ArtistMatchingRepos(linker=l, song_rewind=songs)\n"
    )
    fails = (
        "def built_in_the_call(conn):\n"
        "    return ArtistMatchingRepos(song_rewind=PgBroadcastTrackIdentityRepository(conn))\n"
        "def another_class(conn):\n"
        "    songs = PgSongCandidateRepository(conn)\n"
        "    return ArtistMatchingRepos(song_rewind=songs)\n"
        "def a_parameter(songs):\n"
        "    return ArtistMatchingRepos(song_rewind=songs)\n"
        "def no_port(conn):\n"
        "    return ArtistMatchingRepos(linker=l)\n"
    )

    assert [_passes_its_own_song_repository(b) for b in _builds(passes)] == [True]
    assert [_passes_its_own_song_repository(b) for b in _builds(fails)] == [False] * 4
