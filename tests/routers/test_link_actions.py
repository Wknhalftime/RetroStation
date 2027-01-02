"""Unlink and Replace for one performer of a log name (artist model phase 5 PR 2; SPEC S5 to S7a,
E1 to E7; AUD-R128, AUD-R129).

- ``DELETE /matching/artists/{id}/links/{artist_id}`` unlinks one performer. ``{id}`` is the log
  name, ``{artist_id}`` the library artist.
- ``POST …/links/{artist_id}/replace`` unlinks it and links ``target_artist_id`` by hand.
- ``GET …/links/{artist_id}/off-air-preview?target=`` answers, before either, the counts the
  action will answer: ``target`` is Replace's new artist.

The link unlinked becomes ``rejected``. Which songs stay is ``plan_link_change``'s rule
(tests/domain/test_link_change_planner.py); every other song goes back to review with its matches
deleted, never to pending: a matching run that read the old links stores nothing but pending songs.
After the commit the re-check of phase 4.4 is queued, and puts the songs in review in front of a run
that reads the new links. So "in review" is asserted before the queue is worked off.

The routes, the tasks and PostgreSQL are real; the queue is in memory and MusicBrainz is a fake.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from structlog.testing import capture_logs

from backend.domain.catalog import SPECIAL_PURPOSE_MBIDS, Artist
from backend.domain.enums import LogNameLinkOrigin, LogNameLinkState, MatchStatus
from backend.tasks import identity_matching_tasks
from tests.candidate_seed import AUTO
from tests.integration.recheck_click_seed import (
    JOB,
    NAMES,
    click_during_the_next_run,
    drain,
    names_of,
    queue_refusing,
    queued,
    queued_jobs,
    seen_at_enqueue,
)
from tests.routers.artist_view_seed import seed_link
from tests.routers.link_action_seed import (
    IN_REVIEW,
    REJECTED,
    SUGGESTED,
    LinkWorld,
    Pair,
    counts_of,
    link_world,
    queue_in_memory,
    seed_pair,
)

pytestmark = pytest.mark.integration

MANUAL = LogNameLinkOrigin.MANUAL
AUTOMATIC = LogNameLinkOrigin.AUTOMATIC

BRYAN = "0f000000-0000-4000-8000-0000000000b1"
RYAN = "0f000000-0000-4000-8000-0000000000b2"
UNKNOWN = "0f000000-0000-4000-8000-0000000000b9"

# One of the two actions on a performer of a name, for what both must do.
type Act = Callable[[LinkWorld, UUID, str], httpx.Response]


def _unlink(world: LinkWorld, name: UUID, artist_id: str) -> httpx.Response:
    return world.unlink(name, artist_id)


def _replace(world: LinkWorld, name: UUID, artist_id: str) -> httpx.Response:
    return world.replace(name, artist_id, UNKNOWN)


both_actions = pytest.mark.parametrize("act", [_unlink, _replace], ids=["unlink", "replace"])


@pytest.fixture(scope="module")
def app_client(_migrated_db_url: str) -> Iterator[TestClient]:
    with queue_in_memory(_migrated_db_url) as client:
        yield client


@pytest.fixture
def world(app_client: TestClient, migrated_db: str) -> Iterator[LinkWorld]:
    with link_world(app_client, migrated_db) as built:
        yield built


def _ok(response: httpx.Response) -> dict[str, object]:
    assert response.status_code == 200, response.text
    body: dict[str, object] = response.json()
    return body


# --- Unlink one of two (E3) -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("left", "status"), [(MANUAL, "manual_matched"), (AUTOMATIC, "auto_matched")]
)
def test_unlink_one_of_two(world: LinkWorld, left: LogNameLinkOrigin, status: str) -> None:
    """The name stays matched, by hand if a manual link is left. The other performer's songs stay
    on air with their matches, and every other song is in review with none."""
    pair = seed_pair(world, nellys=left)
    kept = world.snapshot(*pair.stays.values())

    body = _ok(world.unlink(pair.name, pair.edge.id))

    assert world.links(pair.name) == {
        pair.nelly.id: ("active", left.value),
        pair.edge.id: ("rejected", "manual"),
    }
    assert world.name_row(pair.name) == {"match_status": status, "reason_code": None}
    assert body["match_status"] == status
    assert world.snapshot(*pair.stays.values()) == kept
    assert {k: world.song_row(s) for k, s in pair.goes.items()} == dict.fromkeys(
        pair.goes, IN_REVIEW
    )
    assert [r["match_id"] for r in world.snapshot(*pair.goes.values())] == [None] * len(pair.goes)


def test_the_preview_counts_what_unlink_then_does_and_writes_nothing(world: LinkWorld) -> None:
    pair = seed_pair(world)
    before = world.everything()

    preview = _ok(world.preview(pair.name, pair.edge.id))

    assert world.everything() == before
    assert queued() == []
    assert counts_of(preview) == Pair.COUNTS
    assert _ok(world.unlink(pair.name, pair.edge.id))["cascade"] == preview


@pytest.mark.parametrize("linked_is", ["merged into the credited", "merged onto by the credited"])
def test_merges_are_followed_on_both_sides(world: LinkWorld, linked_is: str) -> None:
    """The name links one artist of a merge and the file credits the other."""
    main, member, edge = (
        world.artist(label, str(uuid4())) for label in ("Nelly", "Old Nelly", "Jagged Edge")
    )
    world.merge(member, into=main)
    linked, credited = (member, main) if linked_is.startswith("merged into") else (main, member)
    name = world.name("JAGGED EDGE/NELLY", MatchStatus.MANUAL_MATCHED)
    for artist in (linked, edge):
        world.link(name, artist, origin=MANUAL)
    song = world.on_air(name, "Hot in Herre", credit=[credited], plays=4)
    before = world.snapshot(song)

    assert counts_of(_ok(world.preview(name, edge.id))) == (0, 0, 0, 0, 1)
    _ok(world.unlink(name, edge.id))

    assert world.snapshot(song) == before


# --- RYAN ADAMS (the point of the PR) -------------------------------------------------------------


class _RyanAdams:
    """RYAN ADAMS, linked by the matcher to Bryan Adams. Two songs are on air from files under the
    name's own spelling, one from a file credited to Ryan under another, and one from a Bryan
    Adams file, though Ryan has that title too."""

    def __init__(self, world: LinkWorld) -> None:
        self.world = world
        self.bryan = world.artist("Bryan Adams", BRYAN)
        self.ryan = world.artist("Ryan Adams", RYAN)
        self.name = world.name("RYAN ADAMS", MatchStatus.AUTO_MATCHED)
        world.link(self.name, self.bryan)
        self.right = [
            world.on_air(self.name, "New York, New York", under="Ryan Adams", plays=9),
            world.on_air(self.name, "When the Stars Go Blue", under="Ryan Adams", plays=8),
            world.on_air(self.name, "Let It Ride", credit=[self.ryan], plays=7),
        ]
        self.wrong = world.on_air(self.name, "So Alive", credit=[self.bryan], plays=2, others=False)
        self.right_file = world.file_of(self.ryan, "So Alive")


def test_replace_moves_ryan_adams_and_no_right_song_goes_off_air(world: LinkWorld) -> None:
    case = _RyanAdams(world)
    kept = world.snapshot(*case.right)

    preview = _ok(world.preview(case.name, case.bryan.id, RYAN))
    body = _ok(world.replace(case.name, case.bryan.id, RYAN))

    assert counts_of(preview) == (1, 2, 0, 2, 1)
    assert body["cascade"] == preview
    assert body["match_status"] == "manual_matched"
    assert world.links(case.name) == {
        case.bryan.id: ("rejected", "automatic"),
        case.ryan.id: ("active", "manual"),
    }
    assert world.name_row(case.name) == {"match_status": "manual_matched", "reason_code": None}
    assert world.snapshot(*case.right) == kept
    assert world.song_row(case.wrong) == IN_REVIEW

    drain()

    assert (world.outcome(case.wrong), world.shown(case.wrong)) == (AUTO, case.right_file)
    assert world.snapshot(*case.right) == kept


def test_the_recheck_is_queued_once_after_the_commit(world: LinkWorld) -> None:
    case = _RyanAdams(world)

    with seen_at_enqueue(
        JOB, lambda: (world.links(case.name), world.song_row(case.wrong))
    ) as committed:
        _ok(world.replace(case.name, case.bryan.id, RYAN))

    assert [names_of(job) for job in queued_jobs()] == [{case.name}]
    assert committed == [
        (
            {
                case.bryan.id: ("rejected", "automatic"),
                case.ryan.id: ("active", "manual"),
            },
            IN_REVIEW,
        )
    ]


def test_unlink_queues_the_recheck_once_after_the_commit(world: LinkWorld) -> None:
    pair = seed_pair(world)

    with seen_at_enqueue(JOB, lambda: world.links(pair.name)[pair.edge.id][0]) as committed:
        _ok(world.unlink(pair.name, pair.edge.id))

    assert [names_of(job) for job in queued_jobs()] == [{pair.name}]
    assert committed == ["rejected"]


def test_a_preview_of_an_artist_the_library_does_not_hold_makes_none(world: LinkWorld) -> None:
    """Replace's target is a MusicBrainz pick nobody has linked before. A file already credits it
    by its MBID alone: that song stays, and the preview says so without making the artist."""
    bryan = world.artist("Bryan Adams", BRYAN)
    name = world.name("RYAN ADAMS", MatchStatus.AUTO_MATCHED)
    world.link(name, bryan)
    song = world.on_air(name, "Let It Ride", by_mbid=[RYAN], plays=6)
    world.on_air(name, "So Alive", credit=[bryan], plays=2)
    before, kept = world.everything(), world.snapshot(song)

    preview = _ok(world.preview(name, bryan.id, RYAN))

    assert world.everything() == before
    assert counts_of(preview) == (1, 2, 0, 0, 1)
    assert _ok(world.replace(name, bryan.id, RYAN))["cascade"] == preview
    assert world.snapshot(song) == kept


# --- Edge cases -----------------------------------------------------------------------------------


def test_replace_to_rejected(world: LinkWorld) -> None:
    """E1: Lance wins over an earlier rejection of the pair."""
    pair = seed_pair(world)
    other = world.artist("Ashanti", str(uuid4()))
    world.link(pair.name, other, state=REJECTED)

    _ok(world.replace(pair.name, pair.edge.id, other.id))

    assert world.links(pair.name) == {
        pair.nelly.id: ("active", "manual"),
        pair.edge.id: ("rejected", "manual"),
        other.id: ("active", "manual"),
    }


def test_replace_to_linked(world: LinkWorld) -> None:
    """E6: the old link goes, and the other, here the matcher's, becomes manual."""
    pair = seed_pair(world, nellys=AUTOMATIC)

    _ok(world.replace(pair.name, pair.edge.id, pair.nelly.id))

    assert world.links(pair.name) == {
        pair.nelly.id: ("active", "manual"),
        pair.edge.id: ("rejected", "manual"),
    }
    assert world.name_row(pair.name)["match_status"] == "manual_matched"


@pytest.mark.parametrize(
    ("suggested", "reason"), [(False, "USER_UNMATCHED"), (True, "LINK_SUGGESTED")]
)
def test_unlink_last(world: LinkWorld, suggested: bool, reason: str) -> None:
    """E2: the name goes to review and is in the default list. A twin with the same songs is
    unmatched: the same songs change, in the same way."""
    band = world.artist("The Band", str(uuid4()))
    other = world.artist("Another Band", str(uuid4()))
    songs: dict[str, dict[str, UUID]] = {}
    names = {spelling: world.name(spelling) for spelling in ("THE ACT", "THE TWIN")}
    for spelling, name in names.items():
        world.link(name, band)
        songs[spelling] = {
            "credited": world.on_air(name, "One", credit=[band]),
            "own spelling": world.on_air(name, "Two", under=spelling.title()),
            "by hand": world.on_air(name, "Three", status=MatchStatus.MANUAL_MATCHED),
            "rejected by hand": world.line(name, "Four", MatchStatus.MANUAL_REJECTED),
            "in review": world.on_air(name, "Five", status=MatchStatus.NEEDS_REVIEW),
            "rejected": world.line(name, "Six", MatchStatus.AUTO_REJECTED),
            "pending": world.line(name, "Seven", MatchStatus.PENDING),
        }
    if suggested:
        world.link(names["THE ACT"], other, state=SUGGESTED, strength=70)

    world.click_unmatch(names["THE TWIN"])
    body = _ok(world.unlink(names["THE ACT"], band.id))

    def after(spelling: str) -> dict[str, tuple[object, bool]]:
        return {
            kind: (world.song_row(song), world.shown(song) is not None)
            for kind, song in songs[spelling].items()
        }

    assert body["match_status"] == "needs_review"
    assert world.name_row(names["THE ACT"]) == {
        "match_status": "needs_review",
        "reason_code": reason,
    }
    assert after("THE ACT") == after("THE TWIN")
    queue = _ok(world.client.get(f"{NAMES.rsplit('/', 1)[0]}/queue"))
    items = queue["items"]
    assert isinstance(items, list)
    assert str(names["THE ACT"]) in [item["id"] for item in items]


@pytest.mark.parametrize("held", ["rejected", "suggested", "none"])
@both_actions
def test_a_link_no_longer_active_is_refused(world: LinkWorld, act: Act, held: str) -> None:
    """E4: a second click. Nothing is written, and the preview refuses it too."""
    pair = seed_pair(world)
    other = world.artist("Ashanti", str(uuid4()))
    if held != "none":
        world.link(pair.name, other, state=LogNameLinkState(held))
    before = world.everything()

    assert act(world, pair.name, other.id).status_code == 409
    assert world.preview(pair.name, other.id).status_code == 409
    assert world.everything() == before
    assert queued() == []


def test_a_second_unlink_of_the_same_link_is_refused(world: LinkWorld) -> None:
    pair = seed_pair(world)
    _ok(world.unlink(pair.name, pair.edge.id))
    before, jobs = world.everything(), queued()

    assert world.unlink(pair.name, pair.edge.id).status_code == 409
    assert (world.everything(), queued()) == (before, jobs)


@both_actions
def test_a_log_name_that_does_not_exist_is_404(world: LinkWorld, act: Act) -> None:
    """The routes' own 404, not the one of a route that isn't there ("Not Found")."""
    artist = world.artist("Nelly", str(uuid4()))

    for answer in (act(world, uuid4(), artist.id), world.preview(uuid4(), artist.id)):
        assert answer.status_code == 404
        assert answer.json()["detail"] != "Not Found"


@pytest.mark.parametrize("target", ["same id", "same MBID", "placeholder", "blank"])
def test_replace_refused(world: LinkWorld, target: str) -> None:
    """E5, before anything is written: no stub, no link, no song. The preview refuses it too."""
    pair = seed_pair(world)
    assert pair.edge.mbid is not None
    named = {
        "same id": pair.edge.id,
        "same MBID": pair.edge.mbid,
        "placeholder": min(SPECIAL_PURPOSE_MBIDS),
        "blank": " ",
    }[target]
    before = world.everything()

    assert world.replace(pair.name, pair.edge.id, named).status_code == 422
    assert world.preview(pair.name, pair.edge.id, named).status_code == 422
    assert world.everything() == before
    assert queued() == []


# --- Two at once (E4) -----------------------------------------------------------------------------


def _wait_until_it_waits_for(
    holder_pid: int, watch: psycopg.Connection[object], act: threading.Thread
) -> None:
    """Return once a backend waits on a lock *holder_pid* holds; fail if the request ends first,
    or if none waits before the test database's 5 s lock_timeout."""
    deadline = time.monotonic() + 4.0
    while time.monotonic() < deadline:
        waiting = watch.execute(
            "SELECT 1 FROM pg_stat_activity WHERE %s = ANY(pg_blocking_pids(pid))", (holder_pid,)
        ).fetchone()
        if waiting is not None:
            return
        if not act.is_alive():
            pytest.fail("the request ended without waiting for the other transaction")
        time.sleep(0.01)
    pytest.fail("the request never waited for the other transaction")


@both_actions
def test_concurrent(world: LinkWorld, migrated_db: str, act: Act) -> None:
    """The first action holds the name, has unlinked the performer and has not committed. The
    second waits for it, then finds the link gone: 409, and nothing of its own is written."""
    pair = seed_pair(world)
    answers: list[httpx.Response] = []
    with psycopg.connect(migrated_db, row_factory=dict_row) as first:
        first.execute("SELECT 1 FROM broadcast_artists WHERE id = %s FOR UPDATE", (pair.name,))
        first.execute(
            """UPDATE log_name_links SET state = 'rejected'
                WHERE broadcast_artist_id = %s AND artist_id = %s""",
            (pair.name, pair.edge.id),
        )
        second = threading.Thread(
            target=lambda: answers.append(act(world, pair.name, pair.edge.id))
        )
        second.start()
        try:
            _wait_until_it_waits_for(first.info.backend_pid, world.conn, second)
        finally:
            first.commit()
            second.join(timeout=10)
    assert [answer.status_code for answer in answers] == [409]

    assert world.links(pair.name) == {
        pair.nelly.id: ("active", "manual"),
        pair.edge.id: ("rejected", "manual"),
    }
    assert world.status(pair.goes["edges"]) == MatchStatus.AUTO_MATCHED
    assert (
        world.conn.execute("SELECT 1 FROM artists WHERE mbid = %s", (UNKNOWN,)).fetchone() is None
    )
    assert queued() == []


@both_actions
def test_a_song_matched_by_hand_during_the_click_stays(
    world: LinkWorld, migrated_db: str, act: Act
) -> None:
    """The song is being matched by hand, not yet committed, when its performer goes. The action
    waits for that decision before it plans, so the song keeps its file."""
    pair = seed_pair(world)
    song = pair.goes["edges"]
    file_id = world.shown(song)
    answers: list[httpx.Response] = []
    with psycopg.connect(migrated_db, row_factory=dict_row) as by_hand:
        by_hand.execute(
            "UPDATE track_identities SET match_status = 'manual_matched' WHERE id = %s", (song,)
        )
        click = threading.Thread(target=lambda: answers.append(act(world, pair.name, pair.edge.id)))
        click.start()
        try:
            _wait_until_it_waits_for(by_hand.info.backend_pid, world.conn, click)
        finally:
            by_hand.commit()
            click.join(timeout=10)
    assert [answer.status_code for answer in answers] == [200]

    assert (world.status(song), world.shown(song)) == (MatchStatus.MANUAL_MATCHED, file_id)


@both_actions
def test_a_run_that_read_the_old_links_stores_nothing_after_the_click(
    world: LinkWorld, act: Act
) -> None:
    """The run has decided the song on the band's link and is about to write it when the band is
    unlinked. The song waits in review, and the re-check finds the singer's file."""
    name = world.name("ALICE", MatchStatus.MANUAL_MATCHED)
    for artist in (world.band, world.singer):
        world.link(name, artist, origin=MANUAL)
    song = world.song(name, "Poison")
    world.file_of(world.band, "Poison")

    def click() -> None:
        _ok(act(world, name, world.band.id))

    with click_during_the_next_run(click, after_a_write=False):
        identity_matching_tasks.identity_matching_task.call_local(str(world.playlist_id))

    assert world.song_row(song) == IN_REVIEW
    assert world.shown(song) is None

    singers = world.file_of(world.singer, "Poison")
    drain()

    assert (world.outcome(song), world.shown(song)) == (AUTO, singers)


# --- The queue is down (E7) -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [sqlite3.OperationalError("database is locked"), RuntimeError("no queue")],
    ids=["storage", "any-other"],
)
@both_actions
def test_enqueue_fails(world: LinkWorld, act: Act, error: Exception) -> None:
    """The action still answers 200, and its songs wait in review."""
    pair = seed_pair(world)

    with capture_logs() as logs, queue_refusing(JOB, error) as sent:
        _ok(act(world, pair.name, pair.edge.id))

    assert sent.count(JOB) == 1
    assert [entry for entry in logs if entry["log_level"] == "warning"], logs
    assert world.links(pair.name)[pair.edge.id] == ("rejected", "manual")
    assert world.song_row(pair.goes["edges"]) == IN_REVIEW


# --- Songs rejected by hand (S6) ------------------------------------------------------------------


def _add_singer(world: LinkWorld, name: UUID) -> httpx.Response:
    return world.add(name, world.singer.id)


def _replace_band_with_singer(world: LinkWorld, name: UUID) -> httpx.Response:
    return world.replace(name, world.band.id, world.singer.id)


@pytest.mark.parametrize("click", [_add_singer, _replace_band_with_singer], ids=["add", "replace"])
def test_hand_rejected_songs_stay(
    world: LinkWorld, click: Callable[[LinkWorld, UUID], httpx.Response]
) -> None:
    """The new performer has the right file of both songs. The one the matcher rejected gets it;
    the one rejected by hand stays rejected, its match rows too, until Re-run Matching."""
    name = world.name("ALICE", MatchStatus.AUTO_MATCHED)
    world.link(name, world.band)
    by_hand = world.line(name, "Poison", MatchStatus.MANUAL_REJECTED)
    by_matcher = world.line(name, "Elected", MatchStatus.AUTO_REJECTED)
    world.show(by_hand, world.file_of(world.band, "Poison Arrow"), confidence=60.0)
    files = {
        song: world.file_of(world.singer, t)
        for song, t in ((by_hand, "Poison"), (by_matcher, "Elected"))
    }
    before = world.snapshot(by_hand)

    _ok(click(world, name))
    assert world.snapshot(by_hand) == before
    drain()

    assert world.snapshot(by_hand) == before
    assert (world.outcome(by_matcher), world.shown(by_matcher)) == (AUTO, files[by_matcher])

    assert world.client.post("/api/v1/matching/run").status_code == 202
    drain()

    assert (world.outcome(by_hand), world.shown(by_hand)) == (AUTO, files[by_hand])


# --- The new performer's name (S7a) ---------------------------------------------------------------


def _add_unknown(world: LinkWorld, pair: Pair, target_name: str | None) -> httpx.Response:
    return world.add(pair.name, UNKNOWN, target_name=target_name)


def _replace_with_unknown(world: LinkWorld, pair: Pair, target_name: str | None) -> httpx.Response:
    return world.replace(pair.name, pair.edge.id, UNKNOWN, target_name=target_name)


type Link = Callable[[LinkWorld, Pair, str | None], httpx.Response]
both_links = pytest.mark.parametrize(
    "link", [_add_unknown, _replace_with_unknown], ids=["add", "replace"]
)


def _stub(world: LinkWorld) -> Artist:
    row = world.conn.execute("SELECT id, name FROM artists WHERE mbid = %s", (UNKNOWN,)).fetchone()
    assert row is not None
    return Artist(id=row["id"], name=row["name"], sort_name=row["name"], mbid=UNKNOWN)


def _shown_names(world: LinkWorld, pair: Pair, artist_id: str) -> tuple[object, object]:
    """The artist's name in the log name's detail and in the By artist groups."""
    links = _ok(world.client.get(f"{NAMES}/{pair.name}"))["links"]
    groups = _ok(world.client.get(f"{NAMES.rsplit('/', 1)[0]}/artist-groups"))["groups"]
    assert isinstance(links, list)
    assert isinstance(groups, list)
    (in_detail,) = [link["name"] for link in links if link["artist_id"] == artist_id]
    (in_groups,) = [group["name"] for group in groups if group["artist_id"] == artist_id]
    return in_detail, in_groups


@both_links
def test_new_performer_shows_its_name(world: LinkWorld, link: Link) -> None:
    """Picked from MusicBrainz, a performer the library doesn't hold shows the name picked, trimmed.
    Its own name is still enrichment's to write: naming it here would make it a matching candidate
    and could ask about two acts of one name, and the library already has one of this name."""
    pair = seed_pair(world)
    world.artist("Murphy Lee", None)

    _ok(link(world, pair, "  Murphy Lee  "))

    stub = _stub(world)
    assert _shown_names(world, pair, stub.id) == ("Murphy Lee", "Murphy Lee")
    assert stub.name == UNKNOWN
    assert world.conn.execute("SELECT reason FROM library_suggestions").fetchall() == []


@pytest.mark.parametrize("target_name", [None, "", "   "], ids=["not sent", "empty", "blank"])
@both_links
def test_a_performer_with_no_name_sent_has_none(
    world: LinkWorld, link: Link, target_name: str | None
) -> None:
    pair = seed_pair(world)

    _ok(link(world, pair, target_name))

    assert _shown_names(world, pair, _stub(world).id) == (None, None)


@pytest.mark.parametrize(
    ("state", "origin"),
    [("active", "manual"), ("active", "automatic"), ("suggested", "automatic")],
    ids=["by hand", "automatic", "suggested"],
)
def test_a_later_click_without_a_name_keeps_the_stored_one(
    world: LinkWorld, state: str, origin: str
) -> None:
    """The link holds the name picked, or the one the matcher found. A hand link to the same artist
    that sends none, as a click that the matcher is right does, makes it manual and keeps it."""
    pair = seed_pair(world)
    stub = world.artist(UNKNOWN, UNKNOWN)
    held = {"target_name": "Murphy Lee"}
    seed_link(world.conn, pair.name, stub.id, state=state, origin=origin, evidence=held)

    _ok(world.add(pair.name, stub.id))

    assert world.links(pair.name)[stub.id] == ("active", "manual")
    assert _shown_names(world, pair, stub.id) == ("Murphy Lee", "Murphy Lee")


@both_links
def test_a_name_far_too_long_is_refused(world: LinkWorld, link: Link) -> None:
    pair = seed_pair(world)
    before = world.everything()

    assert link(world, pair, "x" * 5000).status_code == 422
    assert world.everything() == before


def test_the_name_sent_never_hides_the_artists_own(world: LinkWorld) -> None:
    pair = seed_pair(world)
    known = world.artist("Murphy Lee", UNKNOWN)

    _ok(world.replace(pair.name, pair.edge.id, UNKNOWN, target_name="MURPHY LEE (typo)"))

    assert _shown_names(world, pair, known.id) == ("Murphy Lee", "Murphy Lee")
