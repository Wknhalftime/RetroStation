"""PostgreSQL adapter for song matching's performance reads (artist model phase 4.3 PR 2b,
SPEC S3, D6, D18; AUD-R122).

A work's performances and the merge primaries are read as Credit picks reads them
(``PgCreditPickRepository``); song matching replaces the work's default with its main-copy pick
(SPEC D19), from the master and the work's own files read here. Delegated reads raise their own
subdomain's ``StorageUnavailableError``. Its ``__init__`` only stores the connection, as
``PgSongCandidateRepository``'s does.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

import psycopg
from psycopg.rows import DictRow

from backend.db.repositories._pg_utils import translate_lost_connection
from backend.db.repositories.credit_picks import PgCreditPickRepository
from backend.db.repositories.library_files import PgLibraryFileRepository
from backend.db.repositories.song_masters import PgSongMasterRepository
from backend.domain.credit_picks import WorkCredits
from backend.domain.curation import SongMaster
from backend.domain.library import PERFORMANCES_BUILT_SETTING, LibraryFile
from backend.domain.matching import MatchingStorageError
from backend.repositories.song_performances import SongPerformanceRepository

_FILE_WORK = """
SELECT COALESCE(f.work_id, r.work_id) AS work_id
  FROM library_files f
  LEFT JOIN recordings r ON r.id = f.recording_id
 WHERE f.id = %s
"""


@translate_lost_connection(MatchingStorageError)
class PgSongPerformanceRepository(SongPerformanceRepository):
    def __init__(self, conn: psycopg.Connection[DictRow]) -> None:
        self._conn = conn

    def performances_built(self) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM user_settings WHERE key = %s", (PERFORMANCES_BUILT_SETTING,)
        ).fetchone()
        return row is not None

    def work_of_file(self, file_id: UUID) -> WorkCredits | None:
        row = self._conn.execute(_FILE_WORK, (file_id,)).fetchone()
        if row is None:
            return None
        work_id = row["work_id"]
        if work_id is None:
            return None
        return PgCreditPickRepository(self._conn).work_credits([str(work_id)]).get(str(work_id))

    def master_of(self, work_id: str) -> SongMaster | None:
        return PgSongMasterRepository(self._conn).get_by_work(work_id)

    def work_files(self, work_id: str) -> list[LibraryFile]:
        return PgLibraryFileRepository(self._conn).get_by_work(work_id)

    def performance_of_file(self, file_id: UUID) -> UUID | None:
        row = self._conn.execute(
            "SELECT performance_id FROM library_files WHERE id = %s", (file_id,)
        ).fetchone()
        if row is None or row["performance_id"] is None:
            return None
        return UUID(str(row["performance_id"]))

    def primaries(self, artist_ids: Iterable[str]) -> dict[str, str]:
        return PgCreditPickRepository(self._conn).primaries(artist_ids)
