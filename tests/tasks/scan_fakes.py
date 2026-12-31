"""The connection and repository stand-ins the library scan task tests share (issue #313)."""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from typing import Self

from tests.fakes.artists import FakeArtistRepository
from tests.fakes.library_files import FakeLibraryFileRepository
from tests.fakes.library_folders import FakeLibraryFolderRepository
from tests.fakes.library_quarantine import FakeLibraryQuarantineRepository
from tests.fakes.matches import FakeMatchRepository
from tests.fakes.recordings import FakeRecordingRepository
from tests.fakes.song_masters import FakeSongMasterRepository
from tests.fakes.works import FakeWorkRepository


class Connection:
    """The parts of a psycopg connection the tasks use; the watcher's advisory lock answers
    ``lock_row``. It holds no data, so commit, rollback and transaction do nothing: what they
    mean is tested on PostgreSQL."""

    def __init__(self) -> None:
        self.closed = False
        self.lock_row: dict[str, bool] | None = {"acquired": True}

    def execute(self, _query: str, _params: tuple[str, ...]) -> Self:
        return self

    def fetchone(self) -> dict[str, bool] | None:
        return self.lock_row

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def transaction(self) -> AbstractContextManager[None]:
        return nullcontext()

    def close(self) -> None:
        self.closed = True


@dataclass
class Repos:
    """What the tasks read from ``RepositoryFactory``."""

    library_files: FakeLibraryFileRepository = field(default_factory=FakeLibraryFileRepository)
    library_folders: FakeLibraryFolderRepository = field(
        default_factory=FakeLibraryFolderRepository
    )
    library_quarantine: FakeLibraryQuarantineRepository = field(
        default_factory=FakeLibraryQuarantineRepository
    )
    artists: FakeArtistRepository = field(default_factory=FakeArtistRepository)
    works: FakeWorkRepository = field(default_factory=FakeWorkRepository)
    recordings: FakeRecordingRepository = field(default_factory=FakeRecordingRepository)
    song_masters: FakeSongMasterRepository = field(default_factory=FakeSongMasterRepository)
    matches: FakeMatchRepository = field(default_factory=FakeMatchRepository)
