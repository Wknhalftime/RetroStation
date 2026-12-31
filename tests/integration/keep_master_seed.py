"""A work's main copy (its song master) around song matching (artist model phase 4.3 PR 2b
follow-up; SPEC D19; Lance, 2026-12-30: "Keep the main copy").

The PR 2a candidate world (``PgCandidateWorld``) with one work, "Poison", whose files, recordings,
performances and master a test sets up, and readers for what a line plays afterwards. Every file
is a "Poison" file of that work; scores differ only by format (FLAC 10 above MP3 3 under the
master rules), so no case rests on a tie broken by random file ids.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import DictRow

from backend.domain.catalog import Artist
from backend.domain.enums import MatchStatus, VersionType
from tests.candidate_seed_pg import PgCandidateWorld
from tests.integration import credit_picks_seed as seed

type Conn = psycopg.Connection[DictRow]

_VERSIONS = (VersionType.ORIGINAL, VersionType.REMASTER, VersionType.LIVE)

WORK = "work-poison"
ELSEWHERE = "work-elsewhere"
ALICE = "ALICE"
CAROL = "CAROL"
DAVE = "DAVE"


class MasterWorld(PgCandidateWorld):
    """The world of one work and the acts Alice (the line's) and Carol (another act's)."""

    def __init__(self, conn: Conn) -> None:
        super().__init__(conn)
        self.alice = self.artist("alice", "0c000000-0000-4000-8000-0000000000a1")
        self.carol = self.artist("carol", "0c000000-0000-4000-8000-0000000000c1")
        self.work = WORK
        self._work(WORK)
        self._recordings = 0
        self._elsewhere = False

    # --- building -------------------------------------------------------------------------------

    def linked_name(self, *artists: Artist, spelling: str = ALICE) -> UUID:
        """A matched log name with an active link to each of *artists*."""
        name_id = self.name(spelling)
        for artist in artists:
            self.link(name_id, artist)
        return name_id

    def copy(
        self,
        artist_name: str,
        *,
        fmt: str = "flac",
        through_recording: bool = False,
        missing: bool = False,
    ) -> UUID:
        """A "Poison" file of the work under *artist_name* in *fmt*. With *through_recording*,
        the file also sits on a recording of the work (``recordings.work_id``), the route
        today's post-run master recalculation reads files by."""
        file_id = self.file(artist_name, work=self.work, missing=missing)
        self.conn.execute("UPDATE library_files SET format = %s WHERE id = %s", (fmt, file_id))
        if through_recording:
            # One recording per (work, version type) is allowed, so each takes the next type.
            version = _VERSIONS[self._recordings]
            self._recordings += 1
            recording_id = f"recording-{uuid4().hex}"
            self.conn.execute(
                """INSERT INTO recordings (id, title, work_id, version_type)
                   VALUES (%s, 'poison', %s, %s)""",
                (recording_id, self.work, version.value),
            )
            self.conn.execute(
                "UPDATE library_files SET recording_id = %s WHERE id = %s",
                (recording_id, file_id),
            )
        return file_id

    def elsewhere(self, artist_name: str) -> UUID:
        """A present "Poison" file of another work, "work-elsewhere"."""
        if not self._elsewhere:
            self._work(ELSEWHERE)
            self._elsewhere = True
        return self.file(artist_name, work=ELSEWHERE)

    def perform(self, *credit: Artist, files: list[UUID]) -> UUID:
        """A performance of the work holding *files*, credited to *credit*."""
        return seed.performance(self.conn, self.work, files, credit=[a.id for a in credit])

    def set_master(self, file_id: UUID, *, manual: bool = False) -> None:
        seed.master(self.conn, self.work, file_id)
        if manual:
            self.conn.execute(
                "UPDATE song_masters SET selection_method = 'manual' WHERE work_id = %s",
                (self.work,),
            )

    def matched_line(self, spelling: str, file_id: UUID) -> UUID:
        """A line already auto-matched to *file_id* (before this run), with one play."""
        song_id = self.song(self.name(spelling, MatchStatus.PENDING))
        self.conn.execute(
            "UPDATE track_identities SET match_status = 'auto_matched' WHERE id = %s", (song_id,)
        )
        seed.also_match(self.conn, song_id, file_id, confidence=100.0)
        return song_id

    # --- reading --------------------------------------------------------------------------------

    def master(self) -> tuple[UUID, str] | None:
        """The work's master: its file and how it was selected; None with no master."""
        row = self.conn.execute(
            "SELECT preferred_file_id, selection_method FROM song_masters WHERE work_id = %s",
            (self.work,),
        ).fetchone()
        if row is None:
            return None
        return UUID(str(row["preferred_file_id"])), str(row["selection_method"])

    def plays(self, song_id: UUID) -> set[tuple[UUID | None, str | None]]:
        """(file, source) of each play of the line, as the air-play view resolves it."""
        return seed.resolved(self.conn, song_id)

    def stored(self, song_id: UUID) -> set[UUID | None]:
        return seed.stored(self.conn, song_id)

    def mark_built(self) -> None:
        seed.mark_built(self.conn)


def dry_run_entry(sections: dict[str, Any], song_id: UUID) -> dict[str, Any]:
    """The matching dry run's entry for the line."""
    entry: dict[str, Any] = sections["identity-stage"][str(song_id)]
    return entry
