from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import structlog

from backend.domain.curation import SongMaster
from backend.domain.enums import FileStatus, SelectionMethod
from backend.domain.library import LibraryFile
from backend.repositories.library_files import LibraryFileRepository
from backend.repositories.recordings import RecordingRepository
from backend.repositories.song_masters import SongMasterRepository

logger = structlog.get_logger()

# Scoring constants per spec Section 5.4
RELEASE_STATUS_SCORE: dict[str, int] = {"promotion": 100, "official": 0}
RELEASE_TYPE_SCORE: dict[str, int] = {
    "album": 80,
    "ep": 70,
    "single": 60,
    "compilation": 40,
    "live": 30,
    "other": 20,
}
FORMAT_BONUS: dict[str, int] = {"flac": 10, "aac": 6, "ogg": 6, "mp3": 3}


def score_file_row(row: dict[str, Any]) -> tuple[int, int, int]:
    """Return (score, bitrate, duration_ms) for a row of stored file columns.

    Used by ``work_curation_service``'s master recalculation, on a
    ``MasterCandidate`` as a dict, rather than on a domain ``LibraryFile``.
    Shares the same scoring constants as :func:`_score_file`.
    """
    score = 0
    rs = row.get("release_status")
    if rs:
        score += RELEASE_STATUS_SCORE.get(rs, 0)
    rt = row.get("release_type")
    if rt:
        score += RELEASE_TYPE_SCORE.get(rt, RELEASE_TYPE_SCORE["other"])
    fmt = (row.get("format") or "").lower()
    score += FORMAT_BONUS.get(fmt, 1)
    return score, row.get("bitrate") or 0, row.get("duration_ms") or 0


def _score_file(lib_file: LibraryFile) -> tuple[int, int, int]:
    """Return (score, bitrate, duration_ms) tuple for sorting.

    Higher is better for all three values.
    """
    score = 0
    if lib_file.audio.release_status is not None:
        score += RELEASE_STATUS_SCORE.get(lib_file.audio.release_status.value, 0)
    if lib_file.audio.release_type is not None:
        score += RELEASE_TYPE_SCORE.get(
            lib_file.audio.release_type.value, RELEASE_TYPE_SCORE["other"]
        )
    fmt = (lib_file.format or "").lower()
    score += FORMAT_BONUS.get(fmt, 1)

    bitrate = lib_file.audio.bitrate or 0
    duration = lib_file.audio.duration_ms or 0
    return score, bitrate, duration


def tie_rank(file_id: UUID, master: SongMaster | None) -> tuple[bool, int]:
    """Sort key that settles equal scores under ``max``: the work's current master first, so it
    never changes between equally good files, then the lower file id."""
    return master is not None and file_id == master.preferred_file_id, -file_id.int


def _best(files: list[LibraryFile], master: SongMaster | None) -> LibraryFile:
    """The best-scoring of *files*; :func:`tie_rank` settles a tie."""
    return max(files, key=lambda f: (_score_file(f), tie_rank(f.id, master)))


def _present(files: list[LibraryFile]) -> list[LibraryFile]:
    """Files on disk: a missing file is never a song master."""
    return [f for f in files if f.file_status == FileStatus.PRESENT]


def matching_pick(existing: SongMaster | None, work_files: list[LibraryFile]) -> LibraryFile | None:
    """The file song matching makes a work's main copy; None when the work keeps the master it
    has, or has no present file to pick (SPEC D19; Lance, 2026-12-30: "Keep the main copy").

    *work_files* are the work's own files (``library_files.work_id``), any status. Matching
    never touches a manual master, and never replaces a master whose file is present and still
    one of the work's. With no master, or an automatic one whose file is missing or outside the
    work, it picks the best-scoring present file of the work (:func:`tie_rank` settles a tie).
    The one rule for the run's pick before S3 answers, the matching dry run's and the write
    after the run: so all three agree.
    """
    present = _present(work_files)
    if existing is not None and existing.selection_method == SelectionMethod.MANUAL:
        return None
    if _holds(existing, present) or not present:
        return None
    return _best(present, existing)


def main_copy_file_id(existing: SongMaster | None, work_files: list[LibraryFile]) -> UUID | None:
    """The work's main copy once matching has decided: its pick, else the master it keeps."""
    picked = matching_pick(existing, work_files)
    if picked is not None:
        return picked.id
    return existing.preferred_file_id if existing is not None else None


def recalculate_song_masters(
    work_ids: list[str],
    song_master_repo: SongMasterRepository,
    recording_repo: RecordingRepository | None = None,
    library_file_repo: LibraryFileRepository | None = None,
) -> None:
    """Store song matching's main-copy pick for each of the given works (SPEC D19).

    Called after a matching run's commit with the works it matched, and after a match by hand.
    Each work's pick is :func:`matching_pick` over its own files (``library_files.work_id``),
    the same rule S3 reads when it is asked: a manual master, or a present master of the work,
    is kept; otherwise the best present file of the work is stored as the automatic master;
    with none, nothing is written.

    ``recording_repo`` is no longer read (files come from the work itself); it stays for the
    callers that pass it. With no ``library_file_repo`` nothing is done.
    """
    if not work_ids:
        return

    if library_file_repo is None:
        logger.info(
            "master_selection_recalculate_skipped",
            work_ids=len(work_ids),
            note="library_file_repo not provided",
        )
        return

    updated = 0
    skipped_manual = 0

    for work_id in work_ids:
        existing = song_master_repo.get_by_work(work_id)
        if existing is not None and existing.selection_method == SelectionMethod.MANUAL:
            skipped_manual += 1
            continue

        best = matching_pick(existing, library_file_repo.get_by_work(work_id))
        if best is None:
            event = "master_selection_kept" if existing else "master_selection_no_files"
            logger.debug(event, work_id=work_id)
            continue

        score_val, _, _ = _score_file(best)
        master = SongMaster(
            id=existing.id if existing else uuid4(),
            work_id=work_id,
            preferred_file_id=best.id,
            selection_method=SelectionMethod.AUTO,
            score=score_val,
        )
        song_master_repo.upsert(master)
        updated += 1
        logger.debug("master_selection_updated", work_id=work_id, score=score_val)

    logger.info(
        "master_selection_recalculate_complete",
        work_ids=len(work_ids),
        updated=updated,
        skipped_manual=skipped_manual,
    )


@dataclass(frozen=True)
class _KeepMaster:
    """Leave the work's master as it is."""


@dataclass(frozen=True)
class _RemoveMaster:
    """The work has no present file and its master points outside it."""


@dataclass(frozen=True)
class _StoreMaster:
    """Store ``master``; ``over_manual`` when it replaces a manual pick no longer valid."""

    master: SongMaster
    over_manual: bool


_MasterDecision = _KeepMaster | _RemoveMaster | _StoreMaster


def _holds(master: SongMaster | None, files: list[LibraryFile]) -> bool:
    """Whether the master's file is one of ``files``."""
    return master is not None and any(f.id == master.preferred_file_id for f in files)


def _pick_from_files(
    work_id: str,
    present: list[LibraryFile],
    manual_file_id: UUID | None,
    existing: SongMaster | None,
) -> SongMaster:
    """The carried manual choice when it is present, else the best-scoring present file."""
    carried = next((f for f in present if f.id == manual_file_id), None)
    chosen = carried if carried is not None else _best(present, existing)
    method = SelectionMethod.MANUAL if carried is not None else SelectionMethod.AUTO
    return SongMaster(
        id=existing.id if existing is not None else uuid4(),
        work_id=work_id,
        preferred_file_id=chosen.id,
        selection_method=method,
        score=_score_file(chosen)[0],
    )


def _decide_master(
    work_id: str,
    existing: SongMaster | None,
    work_files: list[LibraryFile],
    manual_file_id: UUID | None,
) -> _MasterDecision:
    """Decide a work's master from its files (any status) and its current master."""
    present = _present(work_files)
    is_manual = existing is not None and existing.selection_method == SelectionMethod.MANUAL
    if is_manual and _holds(existing, present):
        return _KeepMaster()
    if not present:
        # A2 keeps a master on the work's own file (it may come back); one that now
        # points outside the work cannot stay, and a missing file is never chosen.
        if existing is None or _holds(existing, work_files):
            return _KeepMaster()
        return _RemoveMaster()
    master = _pick_from_files(work_id, present, manual_file_id, existing)
    return _StoreMaster(master=master, over_manual=is_manual)


def _apply_master_decision(
    work_id: str,
    decision: _MasterDecision,
    song_master_repo: SongMasterRepository,
) -> None:
    """Write the decision; only an invalid manual pick is replaced past upsert's guard."""
    if isinstance(decision, _RemoveMaster):
        song_master_repo.delete_by_work(work_id)
    elif isinstance(decision, _StoreMaster) and decision.over_manual:
        song_master_repo.replace(decision.master)
    elif isinstance(decision, _StoreMaster):
        song_master_repo.upsert(decision.master)


def reselect_master_from_files(
    work_id: str,
    song_master_repo: SongMasterRepository,
    library_file_repo: LibraryFileRepository,
    manual_file_id: UUID | None = None,
) -> None:
    """Pick a work's song master from the files attached to it directly.

    Unlike song matching's pick (:func:`matching_pick`, SPEC D19), this re-picks
    the best present file even over a present automatic master. A manual
    master is kept while its file is still a present file of the work; one
    whose file went missing or moved away is replaced by the automatic pick.
    With no present file, the master is kept while it points at a file of the
    work and removed otherwise. ``manual_file_id`` carries a manual choice over
    from a work merged into this one, if that file is attached.
    """
    existing = song_master_repo.get_by_work(work_id)
    work_files = library_file_repo.get_by_work(work_id)
    decision = _decide_master(work_id, existing, work_files, manual_file_id)
    _apply_master_decision(work_id, decision, song_master_repo)
