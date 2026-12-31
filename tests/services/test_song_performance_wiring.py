"""The identity task and the matching dry run pass phase 4.3 PR 2b's performance ports (SPEC S3;
AUD-R122; the precedent is ``test_song_ports_wiring.py``'s ``song_candidates``).

``IdentityMatchingRepos.song_performances`` defaults to None, so locked tests that build the
dataclass without it keep working, and None asks no performance. So that None never reaches
production, the identity task and ``scripts/dry_run_matching.py`` (which decides what the task
would, for the gate) pass ``SongPerformances(PgSongPerformanceRepository(...),
PgPerformanceRepository(...))`` in the call itself. ``dry_run_title_scoring.py`` compares the
title scorers only and passes none: S3 changes no score.
"""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path

import pytest

from backend.services.identity_matching_service import IdentityMatchingRepos

ROOT = Path(__file__).resolve().parents[2]
MUST_WIRE = ("backend/tasks/identity_matching_tasks.py", "scripts/dry_run_matching.py")


def _name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _builds(path: str) -> list[ast.Call]:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _name(node.func) == "IdentityMatchingRepos"
    ]


def _wired(call: ast.Call) -> bool:
    value = next((k.value for k in call.keywords if k.arg == "song_performances"), None)
    if not (isinstance(value, ast.Call) and _name(value.func) == "SongPerformances"):
        return False
    parts = [*value.args, *(k.value for k in value.keywords)]
    called = [_name(p.func) for p in parts if isinstance(p, ast.Call)]
    return called == ["PgSongPerformanceRepository", "PgPerformanceRepository"]


def test_the_field_defaults_to_none() -> None:
    fields = {f.name: f for f in dataclasses.fields(IdentityMatchingRepos)}
    assert fields["song_performances"].default is None


@pytest.mark.parametrize("path", MUST_WIRE)
def test_the_build_passes_the_pg_ports(path: str) -> None:
    builds = _builds(path)
    assert builds, f"{path} builds no IdentityMatchingRepos"
    assert all(_wired(call) for call in builds), path


def test_the_check_refuses_a_build_without_them() -> None:
    bare = ast.parse("IdentityMatchingRepos(match_repo=m)").body[0]
    none = ast.parse("IdentityMatchingRepos(song_performances=None)").body[0]
    assert isinstance(bare, ast.Expr) and isinstance(bare.value, ast.Call)
    assert isinstance(none, ast.Expr) and isinstance(none.value, ast.Call)
    assert not _wired(bare.value)
    assert not _wired(none.value)
