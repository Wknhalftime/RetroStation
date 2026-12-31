"""Unit tests for artist_matching_task's wiring (AUD-040; artist model phase 4.3 PR 1, S8).

Exercises only the wiring the task performs: which concrete repository lands in which
``ArtistMatchingRepos`` field and which ``LinkerInputs`` port, and that the linker's thresholds
are the task's (``build_thresholds``, with the log's name width from the settings). From phase
4.3 the stage is the linker alone: the task opens no MusicBrainz client and builds no
old-stage thresholds (AUD-R113). Repositories and the DB connection are lightweight doubles via
monkeypatch: no real Postgres connection is opened, and the fire-and-forget
``identity_matching_task`` enqueue at the end is replaced with a no-op so this test never
touches the Huey SQLite queue.

The task also clears what an older run deferred (phase 4.3, D8): a name it left
DEFERRED_RETRY, and that name's lines, are reset to pending before the stage runs.

From phase 4.3 PR 2a (D13; AUD-R121) the stage's song store is its rewind port
(``song_rewind``), and the task reads the start set's names back before the commit: a name
still unmatched there (as here: the stage is a double) queues no other playlist, so the task
asks for none.

``match_artists_for_playlist`` itself is covered in tests/services/test_linker_always_on.py and
test_linker_writes_evidence.py.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from backend.domain.enums import MatchStatus, ReasonCode
from backend.services.artist_matching_service import ArtistMatchingRepos
from backend.services.linker_service import LinkerInputs
from backend.services.matching_progress import NO_PROGRESS, MatchingProgress
from backend.tasks.artist_matching_tasks import artist_matching_task

TASKS = "backend.tasks.artist_matching_tasks"
DEFERRED = uuid4()  # a name an older run left deferred
RESETS: list[tuple[str, list[object]]] = []
PLAYLIST_ASKS: list[list[object]] = []


class _FakeConn:
    def __enter__(self) -> _FakeConn:
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False

    def commit(self) -> None:
        pass


class _Repo:
    """A repository double that remembers its connection."""

    def __init__(self, conn: object) -> None:
        self.conn = conn


class _FakeBroadcastArtistRepo(_Repo):
    def get_all_for_playlist(self, playlist_id: object) -> list[object]:
        return [
            SimpleNamespace(
                id=DEFERRED,
                match_status=MatchStatus.NEEDS_REVIEW,
                reason_code=ReasonCode.DEFERRED_RETRY,
                normalized_name="an older run's name",
            )
        ]

    def reset_deferred_by_ids(self, artist_ids: list[object]) -> int:
        RESETS.append(("names", list(artist_ids)))
        return len(artist_ids)

    def get_by_ids(self, artist_ids: list[object]) -> list[object]:
        # Read back after the stage: the double stage matched nothing, so the name is pending.
        return [
            SimpleNamespace(
                id=artist_id, match_status=MatchStatus.PENDING, normalized_name="a name"
            )
            for artist_id in artist_ids
        ]


class _FakeTrackIdentityRepo(_Repo):
    def reset_deferred_by_artist_ids(self, artist_ids: list[object]) -> int:
        RESETS.append(("lines", list(artist_ids)))
        return len(artist_ids)

    def playlists_with_pending_songs(self, artist_ids: list[object]) -> set[object]:
        PLAYLIST_ASKS.append(list(artist_ids))
        return set()


class _FakePlaceholders(_Repo):
    def listed(self, normalized_names: object) -> set[str]:
        return set()


class _FakeArtistRepo(_Repo):
    pass


class _FakeLinkRepo(_Repo):
    pass


class _FakeEvidence(_Repo):
    pass


class _FakeCache(_Repo):
    pass


class _FakeDecisions(_Repo):
    pass


class _FakeAliases(_Repo):
    pass


DOUBLES = {
    "PgBroadcastArtistRepository": _FakeBroadcastArtistRepo,
    "PgBroadcastTrackIdentityRepository": _FakeTrackIdentityRepo,
    "PgLogNamePlaceholderRepository": _FakePlaceholders,
    "PgArtistRepository": _FakeArtistRepo,
    "PgLogNameLinkRepository": _FakeLinkRepo,
    "PgLinkEvidenceRepository": _FakeEvidence,
    "PgMusicBrainzCacheRepository": _FakeCache,
    "PgLinkerDecisionRepository": _FakeDecisions,
    "PgArtistNameRepository": _FakeAliases,
}


def test_artist_matching_task_wires_repos_and_the_linker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each Pg*Repository lands in its ``ArtistMatchingRepos`` field or ``LinkerInputs``
    port, and the linker's name width is the setting's (33, distinct from the default).
    Before the stage runs, the name an older run deferred and its lines are reset (D8)."""
    RESETS.clear()
    PLAYLIST_ASKS.clear()
    fake_settings = SimpleNamespace(
        database_url="postgresql://unused/unused",
        strong_match_threshold=71,
        broadcast_name_max_len=33,
    )
    monkeypatch.setattr(f"{TASKS}.get_settings", lambda: fake_settings)
    monkeypatch.setattr(f"{TASKS}.connect_sync", lambda *args, **kwargs: _FakeConn())
    for name, double in DOUBLES.items():
        monkeypatch.setattr(f"{TASKS}.{name}", double)
    # Fire-and-forget enqueue at the end of the task: a no-op, so this test never touches the
    # Huey SQLite queue.
    monkeypatch.setattr(
        "backend.tasks.identity_matching_tasks.identity_matching_task",
        lambda playlist_id: None,
    )

    captured: dict[str, Any] = {}

    def _fake_match_artists_for_playlist(
        *,
        playlist_id: object,
        repos: ArtistMatchingRepos,
        progress: MatchingProgress,
    ) -> None:
        captured["playlist_id"] = playlist_id
        captured["repos"] = repos
        captured["progress"] = progress
        captured["resets_before"] = list(RESETS)  # what was reset when the stage started

    monkeypatch.setattr(f"{TASKS}.match_artists_for_playlist", _fake_match_artists_for_playlist)

    playlist_id = uuid4()
    artist_matching_task.call_local(str(playlist_id))

    assert captured["playlist_id"] == playlist_id
    # No run id (an upload's matching): the service gets the no-op observer.
    assert captured["progress"] is NO_PROGRESS

    repos = captured["repos"]
    assert isinstance(repos, ArtistMatchingRepos)
    assert isinstance(repos.broadcast_artist_repo, _FakeBroadcastArtistRepo)
    assert isinstance(repos.artist_repo, _FakeArtistRepo)
    assert isinstance(repos.link_repo, _FakeLinkRepo)
    assert isinstance(repos.placeholders, _FakePlaceholders)
    # D13: the stage rewinds songs through the task's track-identity repository.
    assert isinstance(repos.song_rewind, _FakeTrackIdentityRepo)

    linker = repos.linker
    assert isinstance(linker, LinkerInputs)
    assert isinstance(linker.evidence, _FakeEvidence)
    assert isinstance(linker.cache, _FakeCache)
    assert isinstance(linker.decisions, _FakeDecisions)
    assert isinstance(linker.aliases, _FakeAliases)
    assert linker.thresholds.name_max_len == 33
    assert linker.run_id is None
    # Both resets ran, names before lines, and both before the stage started (D8).
    assert RESETS == [("names", [DEFERRED]), ("lines", [DEFERRED])]
    assert captured["resets_before"] == RESETS
    # No name of the start set was matched, so no other playlist was asked for (D13).
    assert PLAYLIST_ASKS == []
