"""The world of the re-check after a click (artist model phase 4.4 PR 1; SPEC S0, S1b, E5, E7).

``ClickWorld`` is the PR 2a candidate world on PostgreSQL (``PgCandidateWorld``) with two acts, the
band and the singer, the curator's clicks made through the real routes, and the matching queue
in memory, worked off one task at a time as its one worker does (AUD-R017).

The old links reach the band's files only, or, before an unmerge, the singer's too. Every song's
result on the old links is undecided (needs_review or auto_rejected), because a re-check never
touches a match (AUD-R022 D2).

Title scores used here (today's scorer), for the broadcast title "Poison": "Poison" 100,
"Poison Ivy" 75, "Poison Arrow" 66.7 (56 to 94 on a link-only file goes to review).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow

from backend.db.repositories.broadcast_track_identities import PgBroadcastTrackIdentityRepository
from backend.domain.catalog import Artist
from backend.domain.enums import MatchStatus
from backend.services.normalization import normalize_artist
from backend.tasks.huey_app import huey
from tests.candidate_seed_pg import PgCandidateWorld

type Conn = psycopg.Connection[DictRow]
type Queued = tuple[str, tuple[object, ...]]

JOB = "recheck_linked_songs_task"
MATCHING = "identity_matching_task"

BAND = "0d000000-0000-4000-8000-0000000000b1"
SINGER = "0d000000-0000-4000-8000-0000000000c1"

ARTISTS = "/api/v1/library/artists"
NAMES = "/api/v1/matching/artists"

UNDECIDED = (MatchStatus.PENDING, MatchStatus.NEEDS_REVIEW, MatchStatus.AUTO_REJECTED)


def the_job() -> Any:
    """The re-check job's Huey task; a plain failure, not an ImportError, while it is missing."""
    # Here, after the Huey app: importing this module first is a circular import.
    from backend.tasks import matching_recheck_tasks

    task = getattr(matching_recheck_tasks, JOB, None)
    assert task is not None, f"backend.tasks.matching_recheck_tasks has no {JOB}"
    return task


# --- the queue ------------------------------------------------------------------------------------


def queued() -> list[Queued]:
    """Each waiting task, next first: its name and its arguments."""
    return [(task.name, tuple(task.args)) for task in huey.pending()]


def queued_jobs() -> list[Queued]:
    return [entry for entry in queued() if entry[0] == JOB]


def names_of(job: Queued) -> set[UUID]:
    """The log names a queued job re-checks, whatever their order."""
    (names,) = job[1]
    assert isinstance(names, list)
    return {UUID(name) for name in names}


def drain(*, leaving_out: Collection[str] = ()) -> list[str]:
    """Work the queue off as its one worker does, one task at a time, the tasks they queue
    included; the names of the tasks run. A task named in *leaving_out* is dropped unrun, as
    when the queue lost it. A task's own error is raised here, not swallowed as Huey does."""
    ran: list[str] = []
    for _ in range(50):
        task = huey.dequeue()
        if task is None:
            return ran
        if task.name in leaving_out:
            continue
        task.execute()
        ran.append(task.name)
    raise AssertionError(f"the queue never emptied; ran {ran}")


@contextmanager
def queue_refusing(name: str, error: Exception | None = None) -> Iterator[list[str]]:
    """The queue refuses the task *name* with *error* (by default its storage's own), and takes
    every other; yields the name of each task sent to it, refused or not, in order."""
    sent: list[str] = []
    enqueue = huey.enqueue

    def refusing(task: Any) -> Any:
        sent.append(task.name)
        if task.name == name:
            raise error or sqlite3.OperationalError("database is locked")
        return enqueue(task)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(huey, "enqueue", refusing)
        yield sent


@contextmanager
def seen_at_enqueue(name: str, read: Callable[[], object]) -> Iterator[list[object]]:
    """What *read* gives (on the test's own connection) each time the task *name* is queued:
    only what is committed by then."""
    seen: list[object] = []
    enqueue = huey.enqueue

    def reading(task: Any) -> Any:
        if task.name == name:
            seen.append(read())
        return enqueue(task)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(huey, "enqueue", reading)
        yield seen


# --- a click while a run is going -----------------------------------------------------------------


@contextmanager
def click_during_the_next_run(click: Callable[[], None], *, after_a_write: bool) -> Iterator[None]:
    """Make *click* once, from inside the next matching run: when the run has decided its first
    song on the links it read and is about to write it, or, with *after_a_write*, just after
    that write, which the run has not committed."""
    write = PgBroadcastTrackIdentityRepository.update_match_status_if_pending
    clicked: list[bool] = []

    def click_once() -> None:
        if not clicked:
            clicked.append(True)
            click()

    def writing(self: PgBroadcastTrackIdentityRepository, *args: Any, **kwargs: Any) -> bool:
        if not after_a_write:
            click_once()
        wrote = write(self, *args, **kwargs)
        if after_a_write:
            assert wrote, "the run's first write was refused, so the click came too early"
            click_once()
        return wrote

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(PgBroadcastTrackIdentityRepository, "update_match_status_if_pending", writing)
        yield
    assert clicked, "the run wrote no song, so the click was never made"


# --- the world ------------------------------------------------------------------------------------


class ClickWorld(PgCandidateWorld):
    def __init__(self, conn: Conn, client: TestClient) -> None:
        super().__init__(conn)
        self.client = client
        self.band = self.artist("the band", BAND)
        self.singer = self.artist("the singer", SINGER)

    # --- the curator's clicks, through the routes ----------------------------------------------

    def post_merge(self, artist_id: str, primary_id: str) -> httpx.Response:
        return self.client.post(f"{ARTISTS}/{artist_id}/merge", json={"primary_id": primary_id})

    def delete_merge(self, artist_id: str) -> httpx.Response:
        return self.client.delete(f"{ARTISTS}/{artist_id}/merge")

    def click_merge(self, artist: Artist, into: Artist) -> None:
        response = self.post_merge(artist.id, into.id)
        assert response.status_code == 204, response.text

    def click_unmerge(self, artist: Artist) -> None:
        response = self.delete_merge(artist.id)
        assert response.status_code == 204, response.text

    def click_link(self, name_id: UUID, artist: Artist) -> None:
        response = self.client.post(
            f"{NAMES}/{name_id}/resolve",
            json={"match_status": "manual_matched", "target_artist_id": artist.mbid},
        )
        assert response.status_code == 200, response.text

    def click_reject(self, name_id: UUID) -> None:
        response = self.client.post(
            f"{NAMES}/{name_id}/resolve", json={"match_status": "manual_rejected"}
        )
        assert response.status_code == 200, response.text

    def click_unmatch(self, name_id: UUID) -> None:
        response = self.client.post(f"{NAMES}/{name_id}/unmatch")
        assert response.status_code == 200, response.text

    # --- seeding -------------------------------------------------------------------------------

    def file_of(self, act: Artist, title: str) -> UUID:
        """A file of *title* tagged with *act*'s MBID, under a name no log name has."""
        return self.file(f"{act.name} (files)", title, mbid=act.mbid)

    def line(self, name_id: UUID, title: str, status: MatchStatus) -> UUID:
        """The name's line of *title* in *status*, decided earlier, with no match row."""
        song_id = self.song(name_id, title)
        self.conn.execute(
            "UPDATE track_identities SET match_status = %s WHERE id = %s", (status.value, song_id)
        )
        return song_id

    def show(self, song_id: UUID, file_id: UUID, *, confidence: float = 75.0) -> None:
        """The line's match row: its match, or its suggestion in review."""
        self.conn.execute(
            """INSERT INTO matches (id, identity_id, library_file_id, match_tier,
                                    confidence_score, target_type)
               VALUES (%s, %s, %s, 'local_file_fuzzy', %s, 'library_file')""",
            (uuid4(), song_id, file_id, confidence),
        )

    @contextmanager
    def listed(self, spelling: str) -> Iterator[None]:
        """The log name is on the not-an-artist list, and off it afterwards: the migrations fill
        that table, so no test empties it."""
        listed = {"name": normalize_artist(spelling)}
        self.conn.execute(
            """INSERT INTO log_name_placeholders (normalized_name, added_by)
               VALUES (%(name)s, 'curator')""",
            listed,
        )
        try:
            yield
        finally:
            self.conn.execute(
                "DELETE FROM log_name_placeholders WHERE normalized_name = %(name)s", listed
            )

    def another_playlist(self, *songs: UUID) -> UUID:
        """A second playlist that plays *songs*."""
        row = self.conn.execute(
            """INSERT INTO playlists (name, content_hash, station_id)
               SELECT 'another.csv', %s, station_id FROM playlists WHERE id = %s RETURNING id""",
            (uuid4().hex, self.playlist_id),
        ).fetchone()
        assert row is not None
        playlist_id = UUID(str(row["id"]))
        for song_id in songs:
            self.play(song_id, playlist_id)
        return playlist_id

    def play(self, song_id: UUID, playlist_id: UUID) -> None:
        self.conn.execute(
            """INSERT INTO play_events (identity_id, playlist_id, played_at)
               VALUES (%s, %s, '2026-11-02T08:00:00Z')""",
            (song_id, playlist_id),
        )

    def unplay(self, song_id: UUID) -> None:
        """No playlist plays the line any more."""
        self.conn.execute("DELETE FROM play_events WHERE identity_id = %s", (song_id,))

    # --- reading -------------------------------------------------------------------------------

    def status(self, song_id: UUID) -> MatchStatus:
        return self.outcome(song_id)[0]

    def name_status(self, name_id: UUID) -> MatchStatus:
        row = self.conn.execute(
            "SELECT match_status FROM broadcast_artists WHERE id = %s", (name_id,)
        ).fetchone()
        assert row is not None
        return MatchStatus(row["match_status"])

    def primary_of(self, artist: Artist) -> str | None:
        """The artist the merge table says *artist* is merged into, as committed."""
        row = self.conn.execute(
            "SELECT primary_id FROM artist_merges WHERE artist_id = %s", (artist.id,)
        ).fetchone()
        return None if row is None else str(row["primary_id"])

    def snapshot(self, *songs: UUID) -> list[dict[str, Any]]:
        """Each line's whole row, with its match row's: everything a re-check could change."""
        return self.conn.execute(
            """SELECT ti.id, ti.match_status, ti.match_tier, ti.reason_code, ti.reason_detail,
                      ti.rejected_file_ids, m.id AS match_id, m.library_file_id, m.confidence_score
                 FROM track_identities ti LEFT JOIN matches m ON m.identity_id = ti.id
                WHERE ti.id = ANY(%s) ORDER BY ti.id, m.id""",
            (list(songs),),
        ).fetchall()
