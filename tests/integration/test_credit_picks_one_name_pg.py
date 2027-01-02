"""Credit picks worked out again for one log name after a click on its performers (artist model
phase 5 PR 2, SPEC S7; AUD-R130, narrowing AUD-R080).

Adding, replacing or unlinking a performer changes the name's credit, so which performance its
songs should play is asked again, for that name's songs only and in the click's own transaction.
Undecided rows of the name can be added, replaced or removed. Decided rows stay, every other
name's rows stay as they are, and nothing is applied. Until performances are built, nothing
happens, as in the full run.

Bon Jovi's "Who Says You Can't Go Home" (``Duet``): the work's default is the solo performance, and
a line whose log name also credits Jennifer Nettles is answered with the duet. Every line here is
matched to the solo file, so the songs stay on air whatever is unlinked but Bon Jovi.

The clicks go through the real routes on PostgreSQL.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.db.repositories.credit_picks import PgCreditPickRepository
from tests.integration import credit_picks_seed as seed
from tests.integration.recheck_click_seed import queued
from tests.routers.link_action_seed import LinkWorld, link_world, queue_in_memory

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def app_client(_migrated_db_url: str) -> Iterator[TestClient]:
    with queue_in_memory(_migrated_db_url) as client:
        yield client


@pytest.fixture
def world(app_client: TestClient, migrated_db: str) -> Iterator[LinkWorld]:
    with link_world(app_client, migrated_db) as built:
        yield built


@dataclass(frozen=True)
class _Click:
    """A click on a name's performers that changes the answer for its song, and how: the name's
    links before it, and the performance proposed before and after (None: no row)."""

    links: Callable[[seed.Duet, str], list[str]]
    send: Callable[[LinkWorld, UUID, seed.Duet, str], httpx.Response]
    before: str | None
    after: str | None


CLICKS = {
    "add": _Click(
        links=lambda duet, _other: [duet.bon_jovi],
        send=lambda world, name, duet, _other: world.add(name, duet.nettles),
        before=None,
        after="duet",
    ),
    "replace": _Click(
        links=lambda duet, other: [duet.bon_jovi, other],
        send=lambda world, name, duet, other: world.replace(name, other, duet.nettles),
        before=None,
        after="duet",
    ),
    "unlink": _Click(
        links=lambda duet, _other: [duet.bon_jovi, duet.nettles],
        send=lambda world, name, duet, _other: world.unlink(name, duet.nettles),
        before="duet",
        after=None,
    ),
}
every_click = pytest.mark.parametrize("click", list(CLICKS.values()), ids=list(CLICKS))


class _Names:
    """The name clicked on, and another with the same performers, each with one song."""

    def __init__(self, world: LinkWorld, click: _Click) -> None:
        self.world, self.click, self.conn = world, click, world.conn
        self.duet = seed.Duet(self.conn)
        self.other_artist = seed.artist(self.conn, "Somebody Else")
        linked = click.links(self.duet, self.other_artist)
        self.name = self._name("THE NAME", linked)
        self.another = self._name("ANOTHER NAME", linked)
        self.song = self._song(self.name)
        self.anothers_song = self._song(self.another)

    def _name(self, text: str, linked: list[str]) -> UUID:
        name_id = seed.log_name(self.conn, text, *linked)
        self.conn.execute(
            "UPDATE broadcast_artists SET match_status = 'manual_matched' WHERE id = %s", (name_id,)
        )
        return name_id

    def _song(self, name_id: UUID, title: str = "Who Says You Can't Go Home") -> UUID:
        song = seed.line(self.conn, title, self.duet.master, name=name_id)
        seed.plays(self.conn, song)
        return song

    def another_song(self, title: str) -> UUID:
        return self._song(self.name, title)

    def press(self) -> httpx.Response:
        return self.click.send(self.world, self.name, self.duet, self.other_artist)

    def proposed(self, song: UUID) -> str | None:
        """Which performance the song's undecided row proposes, by name."""
        row = seed.proposal_of(self.conn, song)
        if row is None:
            return None
        assert row["state"] == "proposed"
        return {self.duet.duet: "duet", self.duet.solo: "solo"}[row["performance_id"]]


def _ok(response: httpx.Response) -> None:
    assert response.status_code == 200, response.text


def _offered(world: LinkWorld) -> set[str]:
    """The songs the Credit picks page offers a pick for."""
    page = world.client.get("/api/v1/library/credit-picks")
    _ok(page)
    return {row["identity_id"] for row in page.json()["credit"]}


@every_click
def test_the_names_own_answer_is_worked_out_again(world: LinkWorld, click: _Click) -> None:
    """One song has the row an earlier run left, or none; another has a row that is out of date
    either way. Nothing is applied: no match stores a performance."""
    seed.mark_built(world.conn)
    names = _Names(world, click)
    stale_song = names.another_song("Who Says")
    stale = seed.propose(world.conn, stale_song, names.duet.solo)
    if click.before is not None:
        seed.propose(world.conn, names.song, names.duet.duet)
    assert names.proposed(names.song) == click.before

    _ok(names.press())

    assert names.proposed(names.song) == click.after
    assert names.proposed(stale_song) == click.after
    assert stale not in {row["id"] for row in seed.proposals(world.conn)}
    assert seed.stored(world.conn, names.song) == {None}


@every_click
def test_other_names_rows_are_left_alone(world: LinkWorld, click: _Click) -> None:
    """Another name has a row a full run would replace, and a song a full run would propose for:
    the click does neither."""
    seed.mark_built(world.conn)
    names = _Names(world, click)
    seed.propose(world.conn, names.anothers_song, names.duet.solo)
    without_a_row = names.duet.duet_line(world.conn)
    before = seed.proposal_of(world.conn, names.anothers_song)

    _ok(names.press())

    assert seed.proposal_of(world.conn, names.anothers_song) == before
    assert seed.proposal_of(world.conn, without_a_row) is None


@every_click
def test_decided_rows_stay(world: LinkWorld, click: _Click) -> None:
    seed.mark_built(world.conn)
    names = _Names(world, click)
    songs = {state: names.another_song(f"Song {state}") for state in ("skipped", "applied")}
    for state, song in songs.items():
        seed.propose(world.conn, song, names.duet.solo, state=state)
    before = [seed.proposal_of(world.conn, song) for song in songs.values()]

    _ok(names.press())

    assert [seed.proposal_of(world.conn, song) for song in songs.values()] == before


def test_the_same_answer_keeps_its_row(world: LinkWorld) -> None:
    """An id Lance saw always means the answer shown with it: linking a performer the name already
    has changes no answer, so the row stays, id included."""
    seed.mark_built(world.conn)
    names = _Names(world, CLICKS["add"])
    _ok(names.press())
    before = seed.proposal_of(world.conn, names.song)
    assert before is not None

    _ok(names.press())

    assert seed.proposal_of(world.conn, names.song) == before


def test_a_song_taken_off_air_is_no_longer_offered(world: LinkWorld) -> None:
    """Its match is gone, so there is nothing to play differently. The page leaves its row out, as
    it does after a full run."""
    seed.mark_built(world.conn)
    names = _Names(world, CLICKS["unlink"])
    seed.propose(world.conn, names.song, names.duet.duet)
    seed.propose(world.conn, names.anothers_song, names.duet.duet)
    both = {str(names.song), str(names.anothers_song)}
    assert _offered(world) == both

    _ok(world.unlink(names.name, names.duet.bon_jovi))

    assert world.status(names.song) == "needs_review"
    assert _offered(world) == {str(names.anothers_song)}


@every_click
def test_nothing_happens_before_performances_are_built(world: LinkWorld, click: _Click) -> None:
    names = _Names(world, click)
    seed.propose(world.conn, names.another_song("Who Says"), names.duet.solo)
    before = seed.proposals(world.conn)

    _ok(names.press())

    assert seed.proposals(world.conn) == before


@every_click
def test_a_failure_takes_the_click_back_too(
    world: LinkWorld, click: _Click, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One transaction: the link, the songs and the picks are written together or not at all."""
    seed.mark_built(world.conn)
    names = _Names(world, click)
    seed.propose(world.conn, names.another_song("Who Says"), names.duet.solo)
    before = world.everything()

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("the picks could not be written")

    for write in ("insert", "delete"):
        monkeypatch.setattr(PgCreditPickRepository, write, refuse)

    assert names.press().status_code == 500
    assert world.everything() == before
    assert queued() == []
