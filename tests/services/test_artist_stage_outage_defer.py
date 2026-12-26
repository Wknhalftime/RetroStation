"""The artist stage during a MusicBrainz outage (MusicBrainz cache fill, phase 4.1 PR 1; SPEC S6,
D2; AUD-R028 extended by AUD-R042, AUD-R090), from artist model phase 4.3 (PR 1, SPEC S8, D1).

Until phase 4.3 the old artist stage asked MusicBrainz about names that looked cut off by the
log's fixed-width field, and its outage gate deferred such a name (``DEFERRED_RETRY``) when
MusicBrainz failed, cutting the run off after five failures in a row: AUD-R090 (3), "until it
retires (4.3)". Phase 4.3 retired that stage, its outage gate and its cut-off (AUD-R111,
AUD-R112). The linker is the stage, and it reads MusicBrainz only through the cache (4.2 S4,
C24), so an outage changes nothing in the artist stage:

- the stage holds no MusicBrainz client: ``match_artists_for_playlist`` takes none, and the
  artist task opens none;
- a cut-off name and a whole one are decided from the cache, or wait for it
  (``WAITING_FOR_MUSICBRAINZ``), as on any other day. No name is deferred, and MusicBrainz never
  fails the run;
- the cache is only read.

The ``outage`` fixture is a tripwire: the stage builds no client, so it changes nothing
today, and if a later change built one inside the stage, its first request would fail
here. The task's own proof is tests/integration/test_linker_always_on_pg.py, which makes
building a client raise.

The cache fill keeps AUD-R042's outage path for its own calls (tests/tasks/test_cache_fill.py).
"""

from __future__ import annotations

import ast
import inspect
from dataclasses import fields
from pathlib import Path
from typing import Any

import httpx
import pytest

from backend.domain.enums import MatchStatus, ReasonCode
from backend.services.artist_matching_service import (
    ArtistMatchingRepos,
    match_artists_for_playlist,
)
from backend.services.matching_utils import is_likely_truncated
from backend.services.mb_client import MusicBrainzApiClient
from tests.linker_rig import pin_link_gate
from tests.services.test_linker_writes_evidence import (
    MATCHED,
    WAITING,
    T,
    _creedence,
    _World,
)

ROOT = Path(__file__).resolve().parents[2]
CUT_OFF = "QUIXOTIC VELVET HARMONY ORCHES"


def _outage(*args: Any, **kwargs: Any) -> Any:
    request = httpx.Request("GET", "https://musicbrainz.org/ws/2/artist/")
    raise httpx.HTTPStatusError(
        "503", request=request, response=httpx.Response(503, request=request)
    )


@pytest.fixture
def outage(monkeypatch: pytest.MonkeyPatch) -> None:
    """MusicBrainz is down: any request the client would make fails with a 503."""
    monkeypatch.setattr(MusicBrainzApiClient, "_fetch", _outage)


def test_the_stage_takes_no_musicbrainz_client() -> None:
    """S8: the stage's signature and its repos hold no client."""
    assert list(inspect.signature(match_artists_for_playlist).parameters) == [
        "playlist_id",
        "repos",
        "progress",
    ]
    assert "mb_client" not in {field.name for field in fields(ArtistMatchingRepos)}


def test_the_artist_task_opens_no_musicbrainz_client() -> None:
    """S8: the task neither imports nor builds ``MusicBrainzApiClient``, by name or as a
    module's attribute."""
    tree = ast.parse((ROOT / "backend" / "tasks" / "artist_matching_tasks.py").read_text("utf-8"))
    named = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    named |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }

    assert "MusicBrainzApiClient" not in named | imported


@pytest.mark.parametrize("gate", [True, False], ids=["gate-holds", "gate-fails"])
def test_an_outage_defers_no_name_and_fails_no_run(
    outage: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gate: bool
) -> None:
    """A cut-off name with nothing cached waits, and a whole one is decided from its cached
    searches, exactly as without the outage; while the gate fails both stay pending (D1).
    Nothing is deferred, nothing raises, and the cache is untouched."""
    pin_link_gate(monkeypatch, tmp_path / "link-harness", T, passed=gate)
    world = _World()
    assert is_likely_truncated(CUT_OFF, T.name_max_len)
    cut_off = world.pending(CUT_OFF, "Prairie Song")
    whole = _creedence(world)
    held = dict(world.cache._data)

    world.run()

    if gate:
        assert (world.state(cut_off), world.state(whole)) == (WAITING, MATCHED)
    else:
        assert {world.state(cut_off), world.state(whole)} == {(MatchStatus.PENDING, None)}
    for name_id in (cut_off, whole):
        assert world.state(name_id)[1] is not ReasonCode.DEFERRED_RETRY
    assert (world.cache.writes, world.cache._data) == (0, held)
