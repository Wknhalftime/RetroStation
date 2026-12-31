"""A new automatic match stores its credit's performance (artist model phase 4.3 PR 2b; SPEC S3,
E3, E5, D6, D18; design C47, C57, C65, M21, M28; AUD-R122).

The identity stage runs through ``match_identities_for_playlist`` with the Pg repositories the
identity task builds, ``PgSongPerformanceRepository`` among them, in title-scoring trial mode
(AUD-R100), as the task always runs. Every song is "Poison" and every file a same-name "Poison",
so each line auto-matches on its title and the cases differ only in the matched work's
performances, its master and the log name's links.

- ``credit`` / ``shared_artist``: stored at once, with a preferred copy (D18 ask 7).
- ``default``: nothing stored (M28).
- ``no_performer``: needs_review / NO_PERFORMANCE_BY_PERFORMER, the file still shown (D6).
- E3 (``test_cover_never_crosses``): a cover work's other act never plays for the line.
- A tie, or a title naming a version (C57), stores nothing; the default decides between the
  normal path and review (D18 ask 8). A version line stays for 3a's Version lines list, which
  its existing writer (``propose_all``) fills (D6), here checked by running it.
- No work, or a work with no performances: review; no master: one is picked first (D19).
- A name with no active link (E5), and any line before ``library.performances_built``: as
  before.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import psycopg
import pytest
from psycopg.rows import DictRow, dict_row

from backend.db.repositories.artists import PgArtistRepository
from backend.db.repositories.broadcast_artists import PgBroadcastArtistRepository
from backend.db.repositories.broadcast_track_identities import PgBroadcastTrackIdentityRepository
from backend.db.repositories.credit_picks import PgCreditPickRepository
from backend.db.repositories.log_name_links import PgLogNameLinkRepository
from backend.db.repositories.log_name_placeholders import PgLogNamePlaceholderRepository
from backend.db.repositories.matches import PgMatchRepository
from backend.db.repositories.performances import PgPerformanceRepository
from backend.db.repositories.song_candidates import PgSongCandidateRepository
from backend.db.repositories.song_performances import PgSongPerformanceRepository
from backend.domain.catalog import Artist
from backend.domain.credit_picks import ProposalKind
from backend.domain.enums import MatchStatus, ReasonCode
from backend.services.credit_pick_service import propose_all
from backend.services.identity_matching_service import (
    IdentityMatchingRepos,
    SongPerformances,
    match_identities_for_playlist,
)
from backend.services.title_scoring import v11_title_score
from tests.candidate_seed import AUTO, Outcome
from tests.candidate_seed_pg import PgCandidateWorld
from tests.integration import credit_picks_seed as seed

pytestmark = pytest.mark.integration

type Conn = psycopg.Connection[DictRow]

REVIEW: Outcome = (MatchStatus.NEEDS_REVIEW, ReasonCode.NO_PERFORMANCE_BY_PERFORMER)
NAME = "ALICE"


class World(PgCandidateWorld):
    """The PR 2a world with a work's performances and master, run as the task runs."""

    def __init__(self, conn: Conn) -> None:
        super().__init__(conn)
        self.alice = self.artist("alice", "0b000000-0000-4000-8000-0000000000a1")
        self.bob = self.artist("bob", "0b000000-0000-4000-8000-0000000000b1")
        self.carol = self.artist("carol", "0b000000-0000-4000-8000-0000000000c1")
        self.dave = self.artist("dave", "0b000000-0000-4000-8000-0000000000d1")
        self.work = "work-poison"
        self._work(self.work)

    def linked_name(self, *artists: Artist) -> UUID:
        name_id = self.name(NAME)
        for artist in artists:
            self.link(name_id, artist)
        return name_id

    def take(self, *credit: Artist, master: bool = False) -> tuple[UUID, UUID]:
        """A same-name "Poison" file of the work and its own performance credited to *credit*;
        with *master*, the work's master (so its performance is the default)."""
        file_id = self.file(NAME, work=self.work)
        performance_id = seed.performance(
            self.conn, self.work, [file_id], credit=[a.id for a in credit]
        )
        if master:
            seed.master(self.conn, self.work, file_id)
        return file_id, performance_id

    def run_as_task(self) -> None:
        repos = IdentityMatchingRepos(
            track_identity_repo=PgBroadcastTrackIdentityRepository(self.conn),
            broadcast_artist_repo=PgBroadcastArtistRepository(self.conn),
            match_repo=PgMatchRepository(self.conn),
            library_file_repo=self.files,
            catalog_repo=PgArtistRepository(self.conn),
            recording_search_reach=self.files,
            link_repo=PgLogNameLinkRepository(self.conn),
            placeholders=PgLogNamePlaceholderRepository(self.conn),
            song_candidates=PgSongCandidateRepository(self.conn),
            song_performances=SongPerformances(
                PgSongPerformanceRepository(self.conn), PgPerformanceRepository(self.conn)
            ),
        )
        with self.conn.transaction():
            match_identities_for_playlist(
                playlist_id=self.playlist_id,
                repos=repos,
                mb_client=self.mb,
                trial_title_score=v11_title_score,
            )

    def stored(self, song_id: UUID) -> set[UUID | None]:
        return seed.stored(self.conn, song_id)


@pytest.fixture
def world(migrated_db: str) -> Iterator[World]:
    with psycopg.connect(migrated_db, row_factory=dict_row, autocommit=True) as conn:
        built = World(conn)
        seed.mark_built(conn)
        yield built


def test_credit_is_stored_at_once(world: World) -> None:
    """A duet line whose credit names the duet stores it, with a preferred copy (ask 7)."""
    world.take(world.alice, master=True)
    duet_file, duet = world.take(world.alice, world.bob)
    song = world.song(world.linked_name(world.alice, world.bob))

    world.run_as_task()

    assert world.outcome(song) == AUTO
    assert world.stored(song) == {duet}
    assert seed.preferred_of(world.conn, duet) == duet_file


def test_default_stores_nothing(world: World) -> None:
    """The act's own default answers: nothing is stored, Set master keeps moving it (M28)."""
    world.take(world.alice, master=True)
    world.take(world.alice, world.bob)
    song = world.song(world.linked_name(world.alice))

    world.run_as_task()

    assert world.outcome(song) == AUTO
    assert world.stored(song) == {None}


def test_shared_artist_is_stored(world: World) -> None:
    """No performance credits the whole line; one sharing an artist is stored (M21)."""
    world.take(world.carol, master=True)
    _, shared = world.take(world.alice, world.dave)
    song = world.song(world.linked_name(world.alice, world.bob))

    world.run_as_task()

    assert world.outcome(song) == AUTO
    assert world.stored(song) == {shared}


def test_cover_never_crosses(world: World) -> None:
    """E3: a cover work holding two acts' performances, the other act's the default: the line
    takes its own act's performance, never the other's."""
    world.take(world.carol, master=True)
    _, own = world.take(world.alice)
    song = world.song(world.linked_name(world.alice))

    world.run_as_task()

    assert world.outcome(song) == AUTO
    assert world.stored(song) == {own}


def test_no_performer_goes_to_review(world: World) -> None:
    """Only another act's performance: review, the file shown and nothing stored (D6), same-name
    files included."""
    carol_file, _ = world.take(world.carol, master=True)
    song = world.song(world.linked_name(world.alice))

    world.run_as_task()

    assert world.outcome(song) == REVIEW
    assert world.shown(song) == carol_file
    assert world.stored(song) == {None}
    assert world.score(song) == 100.0


def test_tie_with_the_acts_own_default_takes_the_normal_path(world: World) -> None:
    """Two performances tie and the default shares the line's artist: nothing stored, matched."""
    world.take(world.alice, world.dave, master=True)
    world.take(world.alice)
    world.take(world.bob)
    song = world.song(world.linked_name(world.alice, world.bob))

    world.run_as_task()

    assert world.outcome(song) == AUTO
    assert world.stored(song) == {None}


def test_tie_with_another_acts_default_goes_to_review(world: World) -> None:
    """Two performances tie and the default is another act's: review (ask 8)."""
    world.take(world.carol, master=True)
    world.take(world.alice)
    world.take(world.bob)
    song = world.song(world.linked_name(world.alice, world.bob))

    world.run_as_task()

    assert world.outcome(song) == REVIEW
    assert world.stored(song) == {None}


def test_version_line_listed(world: World) -> None:
    """A title naming a version stores nothing even when its credit picks a performance (C57);
    with the act's own default it is matched, and 3a's writer lists it on Version lines."""
    world.take(world.alice, master=True)
    world.take(world.alice, world.bob)
    song = world.song(world.linked_name(world.alice, world.bob), title="Poison (Live)")

    world.run_as_task()

    assert world.outcome(song) == AUTO
    assert world.stored(song) == {None}
    propose_all(PgCreditPickRepository(world.conn))
    proposal = seed.proposal_of(world.conn, song)
    assert proposal is not None and proposal["kind"] == ProposalKind.VERSION_LINE.value


def test_version_line_with_another_acts_default_goes_to_review(world: World) -> None:
    world.take(world.carol, master=True)
    world.take(world.alice)
    song = world.song(world.linked_name(world.alice), title="Poison (Live)")

    world.run_as_task()

    assert world.outcome(song) == REVIEW
    assert world.stored(song) == {None}


def test_a_file_with_no_work_goes_to_review(world: World) -> None:
    """Ask 9: the matched file has no work."""
    file_id = world.file(NAME, work=world.work)
    world.conn.execute("UPDATE library_files SET work_id = NULL WHERE id = %s", (file_id,))
    song = world.song(world.linked_name(world.alice))

    world.run_as_task()

    assert world.outcome(song) == REVIEW
    assert world.shown(song) == file_id


def test_a_work_with_no_performances_goes_to_review(world: World) -> None:
    """Ask 9: the matched file's work has no performances."""
    world.file(NAME, work=world.work)
    song = world.song(world.linked_name(world.alice))

    world.run_as_task()

    assert world.outcome(song) == REVIEW


def test_a_work_with_no_master_answers_from_the_master_picked_first(world: World) -> None:
    """D19 ("Keep the main copy"): a work with no master gets one from its own files before S3
    asks. Carol's FLAC beats the duet's MP3, so the default is Carol's: the duet's credit is
    stored, never Carol's cover (M21)."""
    world.take(world.carol)
    duet_file, duet = world.take(world.alice, world.bob)
    world.conn.execute("UPDATE library_files SET format = 'mp3' WHERE id = %s", (duet_file,))
    song = world.song(world.linked_name(world.alice, world.bob))

    world.run_as_task()

    assert world.outcome(song) == AUTO
    assert world.stored(song) == {duet}


def test_unlinked_name_is_not_asked(world: World) -> None:
    """E5: a name with no active link is matched by name and title as today; no performance is
    asked, so another act's master doesn't send it to review."""
    world.take(world.carol, master=True)
    song = world.song(world.name(NAME, MatchStatus.PENDING))

    world.run_as_task()

    assert world.outcome(song) == AUTO
    assert world.stored(song) == {None}


def test_nothing_is_asked_before_performances_are_built(world: World) -> None:
    """Ask 9: before ``library.performances_built`` is set, S3 isn't asked."""
    world.conn.execute("DELETE FROM user_settings")
    world.take(world.carol, master=True)
    song = world.song(world.linked_name(world.alice))

    world.run_as_task()

    assert world.outcome(song) == AUTO
    assert world.stored(song) == {None}
