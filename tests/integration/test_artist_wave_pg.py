"""The targeted re-check follows artists, on PostgreSQL (artist model phase 4.4 PR 1; SPEC S1, C28;
AUD-R040, AUD-R123).

Changed files (indexed, or gone missing, since the last re-check), and artists newly identified by
a lookup since then, lead to the artists the files credit (tags and performance credits), to those
artists' merge groups, and to every log name with an active link into them, whatever the name's
spelling. A file that stopped crediting an act brings back the songs in review that show it, or
another copy of its song. Each test runs the re-check task itself and reads which songs went back
to pending; its hand-offs land in memory.

No name here is spelled as a changed file's artist, unless a test says so: that is the re-check's
older way in, which stays. The names of the tests that hold before the wave exists say "guard".
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import replace
from uuid import UUID, uuid4

import psycopg
import pytest
from huey.storage import MemoryStorage  # type: ignore[import-untyped]
from psycopg.rows import DictRow, dict_row

from backend.config import get_settings
from backend.domain.catalog import Artist
from backend.domain.enums import LogNameLinkState, MatchStatus
from backend.tasks import identity_matching_tasks
from backend.tasks.huey_app import huey
from backend.tasks.matching_recheck_tasks import rematch_undecided_task
from tests.candidate_seed_pg import PgCandidateWorld
from tests.song_candidate_cases import CANDIDATE_CASES, NAME
from tests.song_candidate_world_pg import build_case_world

type Conn = psycopg.Connection[DictRow]

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _on_the_test_db(migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The tasks on the test database, their hand-offs in memory."""
    monkeypatch.setattr(huey, "storage", MemoryStorage(huey.name))
    monkeypatch.setenv("DATABASE_URL", migrated_db)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row, autocommit=True) as connection:
        yield connection


def _last_recheck_an_hour_ago(conn: Conn) -> None:
    """The watermark: the newest completed re-check started an hour ago."""
    conn.execute(
        """INSERT INTO progress_tracking
               (task_id, task_type, status, progress_data, started_at, updated_at)
           VALUES (%s, 'matching_recheck', 'completed', '{}',
                   now() - interval '1 hour', now() - interval '1 hour')""",
        (uuid4().hex,),
    )


def _unchanged(conn: Conn, *files: UUID) -> None:
    """These files were indexed, or went missing, before the last re-check."""
    conn.execute(
        """UPDATE library_files
              SET indexed_at = now() - interval '1 day',
                  missing_since = CASE WHEN missing_since IS NOT NULL
                                       THEN now() - interval '1 day' END
            WHERE id = ANY(%s)""",
        (list(files),),
    )


def _status(conn: Conn, song_id: UUID) -> MatchStatus:
    row = conn.execute(
        "SELECT match_status FROM track_identities WHERE id = %s", (song_id,)
    ).fetchone()
    assert row is not None
    return MatchStatus(row["match_status"])


class WaveWorld(PgCandidateWorld):
    def act(self, label: str, *, mbid: bool = True) -> Artist:
        return self.artist(label, str(uuid4()) if mbid else None)

    def linked_name(
        self, spelling: str, act: Artist, state: LogNameLinkState = LogNameLinkState.ACTIVE
    ) -> UUID:
        name_id = self.name(spelling)
        self.link(name_id, act, state=state)
        return name_id

    def line(self, name_id: UUID, title: str = "Poison", status: str = "needs_review") -> UUID:
        song_id = self.song(name_id, title)
        self.conn.execute(
            "UPDATE track_identities SET match_status = %s WHERE id = %s", (status, song_id)
        )
        return song_id

    def show(self, song_id: UUID, file_id: UUID) -> None:
        self.conn.execute(
            """INSERT INTO matches (id, identity_id, library_file_id, match_tier,
                                    confidence_score, target_type)
               VALUES (%s, %s, %s, 'local_file_fuzzy', 75, 'library_file')""",
            (uuid4(), song_id, file_id),
        )

    def credited_file(self, act: Artist) -> UUID:
        """A new file, tagged with no MBID, of a work whose performance credits *act*."""
        work = f"work-{uuid4().hex[:8]}"
        self.credit(work, act)
        return self.file("someone", work=work)

    def recheck(self) -> None:
        """The re-check a library change ends in, an hour after the last one."""
        _last_recheck_an_hour_ago(self.conn)
        rematch_undecided_task.call_local("changed")


@pytest.fixture
def world(conn: Conn) -> WaveWorld:
    return WaveWorld(conn)


# --- Row 9: each way from a change to a name ------------------------------------------------------
# Each takes the world and gives the act the name is linked to, having made the change.


def _artist_tag(world: WaveWorld) -> Artist:
    act = world.act("the act")
    world.file("someone", mbid=act.mbid)
    return act


def _album_artist_tag(world: WaveWorld) -> Artist:
    act = world.act("the act")
    world.file("someone", album_mbid=act.mbid)
    return act


def _credit(world: WaveWorld) -> Artist:
    act = world.act("the act")
    world.credited_file(act)
    return act


def _credit_of_an_act_without_an_mbid(world: WaveWorld) -> Artist:
    act = world.act("the act", mbid=False)
    world.credited_file(act)
    return act


def _credit_by_mbid_alone(world: WaveWorld) -> Artist:
    act = world.act("the act")
    world.credited_file(act)
    world.conn.execute(
        "UPDATE performance_credits SET artist_id = NULL WHERE artist_id = %s", (act.id,)
    )
    return act


def _goes_missing(world: WaveWorld, file_id: UUID) -> None:
    """Indexed long ago; it left the disk since the last re-check."""
    world.conn.execute(
        """UPDATE library_files SET indexed_at = now() - interval '1 day',
                  file_status = 'missing', missing_since = now() WHERE id = %s""",
        (file_id,),
    )


def _file_gone_missing(world: WaveWorld) -> Artist:
    act = world.act("the act")
    _goes_missing(world, world.file("someone", mbid=act.mbid))
    return act


def _credited_file_gone_missing(world: WaveWorld) -> Artist:
    act = world.act("the act")
    _goes_missing(world, world.credited_file(act))
    return act


def _the_groups_root_changed(world: WaveWorld) -> Artist:
    act, root = world.act("the act"), world.act("the root")
    world.merge(act, into=root)
    world.file("someone", mbid=root.mbid)
    return act


def _a_member_changed(world: WaveWorld) -> Artist:
    act, member = world.act("the act"), world.act("the member")
    world.merge(member, into=act)
    world.file("someone", mbid=member.mbid)
    return act


def _a_fellow_member_of_a_chain_changed(world: WaveWorld) -> Artist:
    """The act into the root; the fellow into a middle act, itself merged into the root."""
    act, root = world.act("the act"), world.act("the root")
    middle, fellow = world.act("the middle"), world.act("the fellow")
    world.merge(act, into=root)
    world.merge(fellow, into=middle)
    world.merge(middle, into=root)
    world.credited_file(fellow)
    return act


def _identify(world: WaveWorld, act: Artist, *, ago: str = "0 days") -> None:
    world.conn.execute(
        """UPDATE artists SET mb_lookup_at = now() - %s::interval, mb_lookup_outcome = 'linked'
            WHERE id = %s""",
        (ago, act.id),
    )


def _a_member_newly_identified(world: WaveWorld) -> Artist:
    act, member = world.act("the act"), world.act("the member")
    world.merge(member, into=act)
    _identify(world, member)
    return act


WAYS: dict[str, Callable[[WaveWorld], Artist]] = {
    "artist_tag": _artist_tag,
    "album_artist_tag": _album_artist_tag,
    "credit": _credit,
    "credit_of_an_act_without_an_mbid": _credit_of_an_act_without_an_mbid,
    "credit_by_mbid_alone": _credit_by_mbid_alone,
    "file_gone_missing": _file_gone_missing,
    "credited_file_gone_missing": _credited_file_gone_missing,
    "the_groups_root_changed": _the_groups_root_changed,
    "a_member_changed": _a_member_changed,
    "a_fellow_member_of_a_chain_changed": _a_fellow_member_of_a_chain_changed,
    "a_member_newly_identified": _a_member_newly_identified,
}


@pytest.mark.parametrize("way", WAYS)
def test_a_change_reaches_the_names_linked_to_its_artists(world: WaveWorld, way: str) -> None:
    """The linked name's song is re-checked. The songs of a name linked to an act nothing
    changed for since the last re-check (it was identified, and a file of it went missing,
    before that), and of a name whose link to this act is only suggested, are not."""
    act = WAYS[way](world)
    reached = world.line(world.linked_name("REACHED", act))
    other = world.act("the other")
    gone = world.file("someone", mbid=other.mbid)
    _goes_missing(world, gone)
    _unchanged(world.conn, gone, world.file("someone", mbid=other.mbid))
    _identify(world, other, ago="1 day")
    elsewhere = world.line(world.linked_name("ELSEWHERE", other))
    suggested = world.line(world.linked_name("SUGGESTED", act, LogNameLinkState.SUGGESTED))

    world.recheck()

    assert _status(world.conn, reached) == MatchStatus.PENDING
    assert _status(world.conn, elsewhere) == MatchStatus.NEEDS_REVIEW
    assert _status(world.conn, suggested) == MatchStatus.NEEDS_REVIEW


def test_a_name_linked_to_a_newly_identified_artist_is_reached_guard(world: WaveWorld) -> None:
    """Row 9's plain case. Today's linked-since names cover it already (AUD-R026)."""
    act = world.act("the act")
    _identify(world, act)
    song = world.line(world.linked_name("REACHED", act))

    world.recheck()

    assert _status(world.conn, song) == MatchStatus.PENDING


def test_a_name_no_change_leads_to_is_not_reached_guard(world: WaveWorld) -> None:
    """Row 9's "none of these", with changed files about; and an act looked up without being
    identified leads nowhere."""
    act = world.act("the act")
    world.file("someone", mbid=world.act("the other").mbid)
    world.conn.execute(
        "UPDATE artists SET mb_lookup_at = now(), mb_lookup_outcome = 'ambiguous' WHERE id = %s",
        (act.id,),
    )
    song = world.line(world.linked_name("UNREACHED", act))

    world.recheck()

    assert _status(world.conn, song) == MatchStatus.NEEDS_REVIEW


def test_a_reached_names_undecided_and_hand_rejected_songs_are_rechecked(
    world: WaveWorld,
) -> None:
    """As every re-check does (AUD-R029); a matched song is never re-checked (AUD-R022 D2). So is
    a name's only song, hand-rejected, which keeps its rejected files; and the song of a linked
    name that is itself still in review. Then the playlist is handed to the matching stages."""
    act = _artist_tag(world)
    name = world.linked_name("REACHED", act)
    songs = {
        status: world.line(name, f"Song {status.value}", status.value) for status in MatchStatus
    }
    only_song = world.line(world.linked_name("ONLY REJECTED", act), status="manual_rejected")
    refused_file = world.file("someone else")
    world.conn.execute(
        "UPDATE track_identities SET rejected_file_ids = %s WHERE id = %s",
        ([refused_file], only_song),
    )
    in_review = world.name("NAME IN REVIEW", MatchStatus.NEEDS_REVIEW)
    world.link(in_review, act)
    its_song = world.line(in_review)

    world.recheck()

    matched = {MatchStatus.AUTO_MATCHED, MatchStatus.MANUAL_MATCHED}
    assert {status: _status(world.conn, song) for status, song in songs.items()} == {
        status: status if status in matched else MatchStatus.PENDING for status in MatchStatus
    }
    assert _status(world.conn, only_song) == MatchStatus.PENDING
    row = world.conn.execute(
        "SELECT rejected_file_ids FROM track_identities WHERE id = %s", (only_song,)
    ).fetchone()
    assert row is not None
    assert row["rejected_file_ids"] == [refused_file]
    assert _status(world.conn, its_song) == MatchStatus.PENDING
    assert [(task.name, task.args[0]) for task in huey.pending()] == [
        ("artist_matching_task", str(world.playlist_id))
    ]


# --- The wave follows the one song-candidate rule -------------------------------------------------

_BY_LINK_ONLY = [
    (case, label)
    for case, spec in CANDIDATE_CASES.items()
    for label, file in spec.files.items()
    if spec.expected.get(label) and file.artist_name != NAME
]
_NO_CANDIDATE = [
    (case, label)
    for case, spec in CANDIDATE_CASES.items()
    for label, file in spec.files.items()
    if label not in spec.expected and file.artist_name != NAME
]


def _recheck_with_one_changed_file(url: str, case: str, label: str) -> MatchStatus:
    """The case's log name has a song in review, and only the file *label* changed."""
    with psycopg.connect(url, row_factory=dict_row) as conn:
        world = build_case_world(conn, CANDIDATE_CASES[case])
        _unchanged(conn, *(file for file, name in world.labels.items() if name != label))
        row = conn.execute(
            """INSERT INTO track_identities
                   (broadcast_artist_id, original_title, normalized_title, normalized_signature,
                    match_status)
               VALUES (%s, 'Lovesong', 'lovesong', %s, 'needs_review') RETURNING id""",
            (world.name_id, uuid4().hex),
        ).fetchone()
        assert row is not None
        _last_recheck_an_hour_ago(conn)
        conn.commit()
        rematch_undecided_task.call_local("changed")
        return _status(conn, UUID(str(row["id"])))


@pytest.mark.parametrize(("case", "label"), _BY_LINK_ONLY)
def test_a_changed_file_that_is_a_names_candidate_by_link_reaches_it(
    migrated_db: str, case: str, label: str
) -> None:
    """The candidate rule's own cases (AUD-R121): whatever makes a file a name's candidate through
    a link must also bring the name into the wave when that file changes."""
    assert _recheck_with_one_changed_file(migrated_db, case, label) == MatchStatus.PENDING


@pytest.mark.parametrize(("case", "label"), _NO_CANDIDATE)
def test_a_changed_file_that_is_not_a_names_candidate_leaves_it_guard(
    migrated_db: str, case: str, label: str
) -> None:
    assert _recheck_with_one_changed_file(migrated_db, case, label) == MatchStatus.NEEDS_REVIEW


# --- Row 10: a file that lost its credit ----------------------------------------------------------


class _Retag:
    """BY THE OLD ACT's song in review, reached only through the old act's credit on the work of
    "Poison Ivy", which has two copies. Then one copy is retagged as the new act's, and the work's
    credit moves with it."""

    def __init__(self, world: WaveWorld) -> None:
        self.world = world
        self.old, self.new = world.act("the old act"), world.act("the new act")
        self.work = "work-ivy"
        world.credit(self.work, self.old)
        self.retagged = world.file("the old act (files)", "Poison Ivy", work=self.work)
        self.other_copy = world.file("the old act (files)", "Poison Ivy", work=self.work)
        self.song = world.line(world.linked_name("BY THE OLD ACT", self.old))
        _unchanged(world.conn, self.retagged, self.other_copy)

    def retag(self) -> None:
        (file,) = self.world.files.get_by_ids([self.retagged])
        audio = replace(
            file.audio,
            artist_mbid=self.new.mbid,
            artist_name="the new act",
            normalized_artist_name="the new act",
        )
        self.world.files.upsert(replace(file, audio=audio, file_mtime_ns=2))
        self.world.conn.execute(
            """UPDATE performance_credits SET artist_id = %s, mbid = %s, credited_name = %s
                WHERE artist_id = %s""",
            (self.new.id, self.new.mbid, self.new.name, self.old.id),
        )


@pytest.mark.parametrize("shows", ["the retagged file", "another copy of its song"])
def test_a_file_that_lost_its_credit_brings_back_the_old_acts_song_in_review(
    world: WaveWorld, monkeypatch: pytest.MonkeyPatch, shows: str
) -> None:
    """The old act is credited on nothing that changed, so only the song's own suggestion leads
    back to it. Once re-checked and matched again, the suggestion is gone. A song in review that
    shows a file nothing happened to stays."""
    case = _Retag(world)
    shown = case.retagged if shows == "the retagged file" else case.other_copy
    world.show(case.song, shown)
    unrelated = world.file("someone")
    _unchanged(world.conn, unrelated)
    unmoved = world.line(world.linked_name("UNMOVED", world.act("another")))
    world.show(unmoved, unrelated)

    case.retag()
    world.recheck()

    assert _status(world.conn, case.song) == MatchStatus.PENDING
    assert _status(world.conn, unmoved) == MatchStatus.NEEDS_REVIEW

    monkeypatch.setattr(
        identity_matching_tasks, "MusicBrainzApiClient", lambda *_a, **_k: nullcontext(world.mb)
    )
    identity_matching_tasks.identity_matching_task.call_local(str(world.playlist_id))
    assert _status(world.conn, case.song) == MatchStatus.AUTO_REJECTED
    assert world.shown(case.song) is None
