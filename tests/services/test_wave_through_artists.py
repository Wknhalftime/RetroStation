"""The re-check wave takes the names reached through artists (artist model phase 4.4 PR 1; SPEC S1,
C28; AUD-R040's check for 4.4; AUD-R123). What it reaches is checked on PostgreSQL, in
tests/integration/test_artist_wave_pg.py; this is how it joins the wave.

``recheck_names`` takes it as the keyword ``wave``, None by default, so every older call gives
what it gave. The names are added to the two sets it has today, the artists of changed files by
spelling and the names linked since the watermark, and neither set, nor the wave's, is changed: the
sources here hand out the very set they keep, as a caching repository would.
"""

from __future__ import annotations

import ast
import inspect
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from backend.domain.enums import RecheckScope
from backend.services.matching_recheck_service import recheck_names

# Read as text: importing the task module before the Huey app is a circular import.
TASK_MODULE = Path(__file__).resolve().parents[2] / "backend/tasks/matching_recheck_tasks.py"
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


class _Source:
    """One source of names, under each port's method name; it keeps the set it hands out."""

    def __init__(self, *names: str) -> None:
        self.names = set(names)
        self.asked: list[datetime] = []

    def _read(self, when: datetime) -> set[str]:
        self.asked.append(when)
        return self.names

    normalized_artist_names_changed_since = _read
    normalized_names_linked_since = _read
    names_reaching_changes_since = _read


def _recheck(
    scope: RecheckScope, watermark: datetime | None, spelled: Any, linked: Any, wave: Any
) -> set[str] | None:
    parameter = inspect.signature(recheck_names).parameters.get("wave")
    assert parameter is not None, "recheck_names takes no wave"
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is None
    takes_a_wave: Any = recheck_names
    names: set[str] | None = takes_a_wave(scope, watermark, spelled, linked, wave=wave)
    return names


def test_the_wave_joins_the_other_names_and_changes_no_set() -> None:
    spelled, linked, wave = _Source("abba"), _Source("nirvana"), _Source("nirvana uk", "abba")

    names = _recheck(RecheckScope.CHANGED, T0, spelled, linked, wave)

    assert names == {"abba", "nirvana", "nirvana uk"}
    assert wave.asked == [T0]
    assert (spelled.names, linked.names, wave.names) == (
        {"abba"},
        {"nirvana"},
        {"nirvana uk", "abba"},
    )


def test_an_empty_wave_leaves_todays_names() -> None:
    names = _recheck(RecheckScope.CHANGED, T0, _Source("abba"), _Source("nirvana"), _Source())

    assert names == {"abba", "nirvana"}


def test_without_a_wave_the_names_are_todays() -> None:
    names = _recheck(RecheckScope.CHANGED, T0, _Source("abba"), _Source("nirvana"), None)

    assert names == {"abba", "nirvana"}


def test_a_recheck_of_everything_never_reads_the_wave() -> None:
    wave = _Source("nirvana uk")

    assert _recheck(RecheckScope.ALL, T0, _Source(), _Source(), wave) is None
    assert _recheck(RecheckScope.CHANGED, None, _Source(), _Source(), wave) is None
    assert wave.asked == []


def test_the_task_always_passes_the_wave() -> None:
    """Every call of ``recheck_names`` in the task module names it, and never as None."""
    tree = ast.parse(TASK_MODULE.read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "recheck_names"
    ]

    assert calls
    for call in calls:
        wave = {keyword.arg: keyword.value for keyword in call.keywords}.get("wave")
        assert wave is not None, "the task calls recheck_names without a wave"
        assert not (isinstance(wave, ast.Constant) and wave.value is None)
