"""``embedding_task`` with a fake model, fake repositories and a fake connection (issue #314).

What it must do: embed the playlist's artists and songs that have no vector yet, give each row
its own vector, commit once, and report any failure as a FAILED run and an ERROR log before
re-raising it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import TracebackType
from typing import Self
from uuid import UUID, uuid4

import numpy as np
import pytest

from backend.domain.broadcast import BroadcastArtist, BroadcastTrackIdentity
from backend.domain.enums import LogCategory, LogLevel, TaskStatus, TaskType
from backend.services import embedding_service
from backend.tasks import _error_boundary, embedding_tasks
from tests.fakes.broadcast_artists import FakeBroadcastArtistRepository
from tests.fakes.broadcast_track_identities import FakeBroadcastTrackIdentityRepository
from tests.fakes.system_logs import FakeSystemLogRepository
from tests.fakes.task_progress import FakeTaskProgressRepository

PLAYLIST = UUID("00000000-0000-4000-8000-000000000314")


class Connection:
    """A psycopg connection's transaction: ``with`` commits, or rolls back on an error."""

    def __init__(self, events: list[str]) -> None:
        self._events = events

    def commit(self) -> None:
        self._events.append("commit")

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        failed: type[BaseException] | None,
        _error: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self._events.append("commit" if failed is None else "rollback")
        self._events.append("close")


class Artists(FakeBroadcastArtistRepository):
    """The artist fake; writes are recorded beside the commits, and one can be refused."""

    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self._events = events
        self.refuse: UUID | None = None

    def update_embedding(self, artist_id: UUID, embedding: list[float]) -> None:
        if artist_id == self.refuse:
            raise RuntimeError("the artist write was refused")
        super().update_embedding(artist_id, embedding)
        self._events.append("artist")


class Songs(FakeBroadcastTrackIdentityRepository):
    """The song fake; writes are recorded beside the commits."""

    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self._events = events

    def update_embedding(self, identity_id: UUID, embedding: list[float]) -> None:
        super().update_embedding(identity_id, embedding)
        self._events.append("song")


class Model:
    """Each text's vector is its length and first letter, so a swapped vector is visible."""

    def __init__(self) -> None:
        self.batches: list[list[str]] = []
        self.error: Exception | None = None

    def encode(self, texts: list[str], *, normalize_embeddings: bool) -> np.ndarray:
        assert normalize_embeddings
        if self.error is not None:
            raise self.error
        self.batches.append(list(texts))
        return np.array([vector_of(text) for text in texts], dtype=np.float32)


def vector_of(text: str) -> list[float]:
    return [float(len(text)), float(ord(text[0]))]


@dataclass
class Rig:
    events: list[str] = field(default_factory=list)
    model: Model = field(default_factory=Model)
    progress: FakeTaskProgressRepository = field(default_factory=FakeTaskProgressRepository)
    logs: FakeSystemLogRepository = field(default_factory=FakeSystemLogRepository)
    artists: Artists = field(init=False)
    songs: Songs = field(init=False)

    def __post_init__(self) -> None:
        self.artists = Artists(self.events)
        self.songs = Songs(self.events)

    def add_artist(self, name: str, *, playlist: UUID = PLAYLIST) -> UUID:
        artist = BroadcastArtist(id=uuid4(), original_name=name.title(), normalized_name=name)
        self.artists.upsert(artist)
        self.artists.register_playlist_artist(playlist, artist.id)
        return artist.id

    def add_song(self, title: str) -> UUID:
        song = BroadcastTrackIdentity(
            id=uuid4(),
            broadcast_artist_id=uuid4(),
            original_title=title.title(),
            normalized_title=title,
            normalized_signature=f"someone|{title}",
        )
        self.songs.upsert(song)
        self.songs.register_playlist_identity(PLAYLIST, song.id)
        return song.id

    def artist_vector(self, artist_id: UUID) -> list[float] | None:
        artist = self.artists.get_by_id(artist_id)
        assert artist is not None
        return artist.embedding

    def song_vector(self, song_id: UUID) -> list[float] | None:
        song = self.songs.get_by_id(song_id)
        assert song is not None
        return song.embedding

    def run(self, playlist_id: str = str(PLAYLIST)) -> None:
        embedding_tasks.embedding_task.call_local(playlist_id)

    def assert_reported(self, error: str) -> None:
        """One FAILED run and one ERROR log, on the same trace, both naming ``error``."""
        [run] = self.progress.received_upserts
        assert (run.task_type, run.status) == (TaskType.LIBRARY_ENRICHMENT, TaskStatus.FAILED)
        assert run.progress_data == {"error": error}
        assert run.completed_at is not None
        [log] = self.logs.all
        assert (log.category, log.level) == (LogCategory.ENRICHMENT, LogLevel.ERROR)
        assert log.message == "library_enrichment_failed"
        assert log.trace_id == run.task_id
        assert log.details is not None
        assert log.details["error"] == error
        assert error in log.details["traceback"]


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Rig:
    rig = Rig()
    monkeypatch.setattr(embedding_service, "_model", rig.model)
    monkeypatch.setattr(embedding_tasks, "connect_sync", lambda _url: Connection(rig.events))
    monkeypatch.setattr(embedding_tasks, "PgBroadcastArtistRepository", lambda _conn: rig.artists)
    monkeypatch.setattr(
        embedding_tasks, "PgBroadcastTrackIdentityRepository", lambda _conn: rig.songs
    )
    monkeypatch.setattr(_error_boundary, "connect_sync", lambda _url, *, autocommit: Connection([]))
    monkeypatch.setattr(_error_boundary, "PgTaskProgressRepository", lambda _conn: rig.progress)
    monkeypatch.setattr(_error_boundary, "PgSystemLogRepository", lambda _conn: rig.logs)
    return rig


def test_artists_and_songs_each_get_their_own_vector_before_the_commit(rig: Rig) -> None:
    prince, abba = rig.add_artist("prince"), rig.add_artist("abba")
    kiss, fernando = rig.add_song("kiss"), rig.add_song("fernando")

    rig.run()

    assert rig.artist_vector(prince) == vector_of("prince")
    assert rig.artist_vector(abba) == vector_of("abba")
    assert rig.song_vector(kiss) == vector_of("kiss")
    assert rig.song_vector(fernando) == vector_of("fernando")
    assert rig.events[:5] == ["artist", "artist", "song", "song", "commit"]
    assert rig.events[-1] == "close"
    assert "rollback" not in rig.events


def test_artists_alone_are_embedded(rig: Rig) -> None:
    prince = rig.add_artist("prince")
    rig.run()
    assert rig.artist_vector(prince) == vector_of("prince")
    assert rig.model.batches == [["prince"]]


def test_songs_alone_are_embedded(rig: Rig) -> None:
    kiss = rig.add_song("kiss")
    rig.run()
    assert rig.song_vector(kiss) == vector_of("kiss")
    assert rig.model.batches == [["kiss"]]


def test_a_playlist_with_nothing_new_uses_no_model_and_writes_nothing(rig: Rig) -> None:
    elsewhere = rig.add_artist("prince", playlist=uuid4())
    embedded = rig.add_artist("abba")
    rig.artists.update_embedding(embedded, [1.0, 2.0])
    rig.events.clear()

    rig.run()

    assert rig.model.batches == []
    assert "artist" not in rig.events and "song" not in rig.events
    assert rig.artist_vector(elsewhere) is None
    assert rig.artist_vector(embedded) == [1.0, 2.0]


def test_a_successful_run_reports_no_failure(rig: Rig) -> None:
    rig.add_artist("prince")
    rig.run()
    assert rig.progress.received_upserts == []
    assert rig.logs.all == []


def test_a_malformed_playlist_id_is_reported_before_any_connection(rig: Rig) -> None:
    with pytest.raises(ValueError, match="badly formed"):
        rig.run("not-a-playlist")
    rig.assert_reported("badly formed hexadecimal UUID string")
    assert rig.events == []


def test_a_model_failure_is_reported_and_commits_nothing(rig: Rig) -> None:
    prince = rig.add_artist("prince")
    rig.model.error = RuntimeError("out of memory")

    with pytest.raises(RuntimeError, match="out of memory"):
        rig.run()

    rig.assert_reported("out of memory")
    assert rig.events == ["rollback", "close"]
    assert rig.artist_vector(prince) is None


def test_a_refused_write_rolls_the_run_back_and_is_reported(rig: Rig) -> None:
    rig.add_artist("prince")
    rig.artists.refuse = rig.add_artist("abba")
    rig.add_song("kiss")

    with pytest.raises(RuntimeError, match="refused"):
        rig.run()

    rig.assert_reported("the artist write was refused")
    assert rig.events == ["artist", "rollback", "close"]
    assert rig.model.batches == [["prince", "abba"]], "the songs are never reached"
