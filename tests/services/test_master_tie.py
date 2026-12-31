"""A song's main copy never changes between equally good files.

The automatic pick scores a song's present files. When the best score is shared, the file that is
the main copy now keeps the place, whatever order the files are read in; when none of the tied
files is, the lower file id wins, as it does for a performance's preferred copy (3a S5). The same
rule holds in the three places that pick: a merge (``merge_works``), the matching run
(``recalculate_song_masters``) and the move of a file between works
(``reselect_master_from_files``). The matching run never replaces a present main copy at all,
even with better files (D19, Lance 2026-12-30: "Keep the main copy").
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import permutations
from uuid import UUID, uuid4

import pytest

from backend.domain.catalog import Recording, Work
from backend.domain.curation import SongMaster
from backend.domain.enums import SelectionMethod
from backend.domain.library import AudioMetadata, LibraryFile
from backend.services.master_selection_service import (
    recalculate_song_masters,
    reselect_master_from_files,
)
from backend.services.work_curation_service import WorkCurationRepos, merge_works
from tests.fakes.artist_merges import FakeArtistMergeRepository
from tests.fakes.artists import FakeArtistRepository
from tests.fakes.format_overrides import FakeFormatOverrideRepository
from tests.fakes.library_files import FakeLibraryFileRepository
from tests.fakes.log_name_links import FakeLogNameLinkRepository
from tests.fakes.matches import FakeMatchRepository
from tests.fakes.recordings import FakeRecordingRepository
from tests.fakes.song_masters import FakeSongMasterRepository
from tests.fakes.work_curation import FakeWorkCurationRepository
from tests.fakes.works import FakeWorkRepository

TARGET, SOURCE = "work-target", "work-source"
LOW, MIDDLE, HIGH = (UUID(int=n) for n in (1, 2, 3))
ORDERS = list(permutations((LOW, MIDDLE, HIGH)))
"""Every order the three files can be read in."""


@dataclass
class Song:
    """The target and source works on the fakes, which list files in the order they were added."""

    files: FakeLibraryFileRepository = field(default_factory=FakeLibraryFileRepository)
    masters: FakeSongMasterRepository = field(default_factory=FakeSongMasterRepository)
    works: FakeWorkRepository = field(default_factory=FakeWorkRepository)
    recordings: FakeRecordingRepository = field(default_factory=FakeRecordingRepository)

    def __post_init__(self) -> None:
        for work_id in (TARGET, SOURCE):
            self.works.upsert(Work(id=work_id, title="Always"))
        self.recordings.upsert(Recording(id="rec-1", title="Always", work_id=TARGET))

    def add(self, file_id: UUID, work_id: str = TARGET, *, fmt: str = "flac") -> None:
        self.files.upsert(
            LibraryFile(
                id=file_id,
                file_path=f"/m/{file_id}.{fmt}",
                format=fmt,
                work_id=work_id,
                recording_id="rec-1",
                audio=AudioMetadata(bitrate=900, duration_ms=200_000),
            )
        )

    def set_master(self, file_id: UUID) -> None:
        self.masters.upsert(
            SongMaster(
                id=uuid4(),
                work_id=TARGET,
                preferred_file_id=file_id,
                selection_method=SelectionMethod.AUTO,
            )
        )

    def master(self) -> UUID:
        found = self.masters.get_by_work(TARGET)
        assert found is not None
        assert found.selection_method == SelectionMethod.AUTO
        return found.preferred_file_id


def merged(song: Song) -> None:
    artists = FakeArtistRepository()
    overrides = FakeFormatOverrideRepository()
    curation = FakeWorkCurationRepository(
        works=song.works,
        files=song.files,
        recordings=song.recordings,
        song_masters=song.masters,
        overrides=overrides,
        artists=artists,
    )
    merge_works(
        TARGET,
        [SOURCE],
        WorkCurationRepos(
            curation=curation,
            works=song.works,
            files=song.files,
            recordings=song.recordings,
            song_masters=song.masters,
            overrides=overrides,
            matches=FakeMatchRepository(),
            artists=artists,
            links=FakeLogNameLinkRepository(),
            merges=FakeArtistMergeRepository(),
        ),
    )


def matched(song: Song) -> None:
    recalculate_song_masters([TARGET], song.masters, song.recordings, song.files)


def moved(song: Song) -> None:
    reselect_master_from_files(TARGET, song.masters, song.files)


PICKS = pytest.mark.parametrize("pick", [merged, matched, moved])
Pick = Callable[[Song], None]


@PICKS
@pytest.mark.parametrize("current", [LOW, MIDDLE, HIGH], ids=["low", "middle", "high"])
def test_a_tie_keeps_the_current_main_copy_in_any_order(pick: Pick, current: UUID) -> None:
    for order in ORDERS:
        song = Song()
        for file_id in order:
            in_source = pick is merged and file_id != current
            song.add(file_id, SOURCE if in_source else TARGET)
        song.set_master(current)

        pick(song)

        assert song.master() == current, order


@pytest.mark.parametrize("pick", [merged, moved])
def test_a_tie_the_main_copy_is_not_in_goes_to_the_lower_file_id(pick: Pick) -> None:
    """The main copy is an mp3; two equally good flacs beat it."""
    for order in ORDERS:
        song = Song()
        for file_id in order:
            song.add(
                file_id,
                SOURCE if pick is merged and file_id != HIGH else TARGET,
                fmt="mp3" if file_id == HIGH else "flac",
            )
        song.set_master(HIGH)

        pick(song)

        assert song.master() == LOW, order


def test_matching_keeps_a_present_main_copy_better_files_beat() -> None:
    """D19 ("Keep the main copy"): matching never replaces a present main copy, so the mp3
    stays though two equally good flacs beat it."""
    for order in ORDERS:
        song = Song()
        for file_id in order:
            song.add(file_id, TARGET, fmt="mp3" if file_id == HIGH else "flac")
        song.set_master(HIGH)

        matched(song)

        assert song.master() == HIGH, order


@PICKS
def test_a_song_with_no_main_copy_takes_the_lower_file_id(pick: Pick) -> None:
    for order in ORDERS:
        song = Song()
        for file_id in order:
            song.add(file_id, SOURCE if pick is merged and file_id != MIDDLE else TARGET)

        pick(song)

        assert song.master() == LOW, order
