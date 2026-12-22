"""Phase 4.2 D39 and D40: the two gaps the fresh-context review found (2026-12-22, D38), as
Lance ruled them.

- **D39, "Hold it for review":** when ``decide()`` links one performer of a name and sends others
  to review, the linker's write step writes the links as suggestions too, so the name reaches
  the review queue with every candidate (M14, D12) instead of being matched. A held link's
  evidence v1 carries the suggestion score it is written with and says it was held; the
  ``linker_decisions`` row still records what ``decide()`` said. ``decide()`` and
  ``status_from_links`` are unchanged.
- **D40, "Just save the flag":** evidence v1 stores ``waiting`` at the top level, on a link's
  evidence and on every ``linker_decisions`` row (the dry run records the same rows), so a name
  that links while a search it needs isn't cached can be found (E1, D20).

Each world is built through the fakes and planned by ``plan_name``, the one path the stage and
the gate's dry run share; each test first checks that ``decide()`` answered as the world means.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from backend.domain.broadcast import BroadcastArtist
from backend.domain.enums import LinkKind, LogNameLinkState, MatchStatus, ReasonCode
from backend.domain.linking import LinkingThresholds
from backend.domain.system import MusicBrainzCache
from backend.services.cache_fill_words import name_title_search
from backend.services.linker_service import (
    LINK_SCORE,
    SUGGESTION_SCORE,
    LinkerInputs,
    NamePlan,
    plan_name,
)
from backend.services.log_name_link_service import LogNameLinkService
from backend.services.mb_client import name_title_key
from backend.services.normalization import normalize_artist
from tests.fakes.artist_names import FakeArtistNameRepository
from tests.fakes.artists import FakeArtistRepository
from tests.fakes.link_evidence import FakeLinkEvidenceRepository
from tests.fakes.linker_decisions import FakeLinkerDecisionRepository
from tests.fakes.log_name_links import FakeLogNameLinkRepository
from tests.fakes.musicbrainz_cache import FakeMusicBrainzCacheRepository
from tests.fakes.user_settings import FakeUserSettingRepository

TAYLOR = "00000000-0000-4000-8000-000000000001"
CARLY = "00000000-0000-4000-8000-000000000002"
PAUL = "00000000-0000-4000-8000-000000000003"
THRESHOLDS = LinkingThresholds()
NAME_ID = UUID("00000000-0000-4000-8000-0000000000aa")

# Two titles each, every one held by its act alone: each act holds two counting titles.
TITLES = {
    TAYLOR: ("fire and rain", "sweet baby james"),
    CARLY: ("youre so vain", "anticipation"),
    PAUL: ("kodachrome", "graceland"),
}


class _World:
    """One log name, the library and the cache around it."""

    def __init__(self, log_name: str, acts: tuple[str, ...]) -> None:
        self.log_name = log_name
        self.evidence = FakeLinkEvidenceRepository()
        self.cache = FakeMusicBrainzCacheRepository()
        names = {TAYLOR: "James Taylor", CARLY: "Carly Simon", PAUL: "Paul Simon"}
        for mbid in (TAYLOR, CARLY, PAUL):
            performer = self.evidence.add_artist(f"mbid:{mbid}", names[mbid])
            for title in TITLES[mbid]:
                self.evidence.add_file(title, performer)
        self.played = [title for mbid in acts for title in TITLES[mbid]]
        for plays, title in enumerate(reversed(self.played), start=1):
            self.evidence.play(NAME_ID, title, plays)

    def cache_every_search(self) -> None:
        """A cached answer, with no covering hit, for every name + title search the name needs,
        so nothing it reads is missing."""
        now = datetime.now(tz=UTC)
        for title in self.played:
            search = name_title_search(self.log_name, title, THRESHOLDS.name_max_len)
            assert search is not None
            self.cache.set(
                MusicBrainzCache(
                    id=uuid4(),
                    cache_key=name_title_key(*search),
                    entity_type="recording",
                    entity_mbid="",
                    response_data={"title_only": True},
                    cached_at=now,
                    expires_at=now + timedelta(days=30),
                )
            )

    def plan(self) -> NamePlan:
        catalog = FakeArtistRepository()
        inputs = LinkerInputs(
            evidence=self.evidence,
            cache=self.cache,
            decisions=FakeLinkerDecisionRepository(),
            settings=FakeUserSettingRepository(),
            aliases=FakeArtistNameRepository(),
            thresholds=THRESHOLDS,
            run_id="d39-d40",
        )
        links = LogNameLinkService(FakeLogNameLinkRepository(artists=catalog), catalog)
        name = BroadcastArtist(NAME_ID, self.log_name, normalize_artist(self.log_name))
        return plan_name(name, inputs, links, catalog)


def _kinds(planned: NamePlan) -> dict[str | None, LinkKind]:
    return {None if d.performer is None else d.performer.key: d.kind for d in planned.decisions}


def _writes(planned: NamePlan) -> dict[str, tuple[LogNameLinkState, dict[str, object]]]:
    """Each planned write's target, the state it gets and its evidence."""
    found: dict[str, tuple[LogNameLinkState, dict[str, object]]] = {}
    for target, state in planned.plan.writes:
        assert target.evidence is not None
        found[target.target] = (state, dict(target.evidence))
    return found


def _held_world() -> _World:
    """'SIMON TAYLOR': James Taylor explains "taylor" alone and links; Carly and Paul Simon both
    explain "simon" with counting titles of their own, so they conflict and go to review."""
    world = _World("SIMON TAYLOR", (TAYLOR, CARLY, PAUL))
    world.cache_every_search()
    return world


# --- D39: a link beside a review is held for review ---------------------------------------------


def test_held_world_is_a_link_beside_a_review() -> None:
    planned = _held_world().plan()

    assert _kinds(planned) == {
        f"mbid:{TAYLOR}": LinkKind.LINK,
        f"mbid:{CARLY}": LinkKind.REVIEW,
        f"mbid:{PAUL}": LinkKind.REVIEW,
    }


def test_a_link_beside_a_review_sends_the_name_to_review() -> None:
    planned = _held_world().plan()

    assert planned.plan.state.status is MatchStatus.NEEDS_REVIEW
    assert planned.plan.state.reason_code is ReasonCode.LINK_SUGGESTED


def test_every_candidate_is_written_as_a_suggestion() -> None:
    writes = _writes(_held_world().plan())

    assert set(writes) == {TAYLOR, CARLY, PAUL}
    assert {state for state, _ in writes.values()} == {LogNameLinkState.SUGGESTED}


def test_the_held_link_carries_the_score_it_is_written_with_and_says_it_was_held() -> None:
    planned = _held_world().plan()
    _state, evidence = _writes(planned)[TAYLOR]
    (written,) = [t for t, _ in planned.plan.writes if t.target == TAYLOR]

    assert written.score == SUGGESTION_SCORE
    assert evidence["decision"] == "link"
    assert evidence["score"] == SUGGESTION_SCORE
    assert evidence["held_for_review"] is True


def test_reviews_with_no_link_are_written_as_before() -> None:
    world = _World("SIMON", (CARLY, PAUL))
    world.cache_every_search()
    planned = world.plan()

    assert _kinds(planned) == {f"mbid:{CARLY}": LinkKind.REVIEW, f"mbid:{PAUL}": LinkKind.REVIEW}
    assert planned.plan.state.status is MatchStatus.NEEDS_REVIEW
    assert planned.plan.state.reason_code is ReasonCode.LINK_SUGGESTED
    writes = _writes(planned)
    assert {state for state, _ in writes.values()} == {LogNameLinkState.SUGGESTED}
    assert {evidence["held_for_review"] for _, evidence in writes.values()} == {False}


def test_a_link_beside_a_suggestion_only_is_not_held() -> None:
    """Only a review holds a name: 'JAMES TAYLOR' links James Taylor, and Carly Simon, who
    shares a duet's credit without explaining a word, is only suggested."""
    world = _World("JAMES TAYLOR", (TAYLOR,))
    performers = {p.key: p for p in world.evidence.catalog()}
    world.evidence.add_file(
        "mockingbird", performers[f"mbid:{TAYLOR}"], performers[f"mbid:{CARLY}"]
    )
    world.played.append("mockingbird")
    world.evidence.play(NAME_ID, "mockingbird", 1)
    planned = world.plan()

    assert _kinds(planned) == {f"mbid:{TAYLOR}": LinkKind.LINK, f"mbid:{CARLY}": LinkKind.SUGGEST}
    assert planned.plan.state.status is MatchStatus.AUTO_MATCHED
    writes = _writes(planned)
    assert writes[TAYLOR][0] is LogNameLinkState.ACTIVE
    assert writes[TAYLOR][1]["held_for_review"] is False
    assert writes[CARLY][0] is LogNameLinkState.SUGGESTED


def test_a_held_name_that_is_waiting_saves_both() -> None:
    """'SIMON TAYLOR' with nothing cached: held for review, and waiting."""
    _state, evidence = _writes(_World("SIMON TAYLOR", (TAYLOR, CARLY, PAUL)).plan())[TAYLOR]

    assert evidence["held_for_review"] is True
    assert evidence["waiting"] is True


def test_the_review_candidates_are_not_marked_held() -> None:
    writes = _writes(_held_world().plan())

    assert writes[CARLY][1]["held_for_review"] is False
    assert writes[PAUL][1]["held_for_review"] is False


def test_the_decision_row_still_records_what_decide_said() -> None:
    rows = {row.target_key: row for row in _held_world().plan().rows}

    held = rows[f"mbid:{TAYLOR}"]
    assert held.kind is LinkKind.LINK
    assert held.evidence["held_for_review"] is True


def test_a_link_with_no_review_beside_it_is_written_as_before() -> None:
    world = _World("JAMES TAYLOR", (TAYLOR,))
    planned = world.plan()

    assert _kinds(planned) == {f"mbid:{TAYLOR}": LinkKind.LINK}
    assert planned.plan.state.status is MatchStatus.AUTO_MATCHED
    state, evidence = _writes(planned)[TAYLOR]
    assert state is LogNameLinkState.ACTIVE
    assert evidence["score"] == LINK_SCORE
    assert evidence["held_for_review"] is False


# --- D40: waiting is saved with the evidence ----------------------------------------------------


def _waiting_world() -> _World:
    """'JAMES TAYLOR BAND': James Taylor links on his titles, but "band" is left unexplained and
    the search for it isn't cached, so the reading stops there, waiting."""
    return _World("JAMES TAYLOR BAND", (TAYLOR,))


def test_waiting_world_links_while_waiting() -> None:
    planned = _waiting_world().plan()

    assert _kinds(planned) == {f"mbid:{TAYLOR}": LinkKind.LINK}
    assert planned.plan.state.status is MatchStatus.AUTO_MATCHED


def test_a_link_made_while_waiting_saves_waiting_in_its_evidence() -> None:
    _state, evidence = _writes(_waiting_world().plan())[TAYLOR]

    assert evidence["waiting"] is True


def test_every_decision_row_of_a_waiting_name_saves_waiting() -> None:
    rows = _waiting_world().plan().rows

    assert rows
    assert all(row.evidence["waiting"] is True for row in rows)


def test_a_link_made_with_nothing_missing_saves_waiting_false() -> None:
    planned = _World("JAMES TAYLOR", (TAYLOR,)).plan()

    _state, evidence = _writes(planned)[TAYLOR]
    assert evidence["waiting"] is False
    assert all(row.evidence["waiting"] is False for row in planned.rows)


def test_a_wait_row_saves_waiting() -> None:
    world = _World("SOMEBODY UNHEARD OF", ())
    world.played = ["a song nobody holds"]
    world.evidence.play(NAME_ID, "a song nobody holds", 1)
    planned = world.plan()

    assert _kinds(planned) == {None: LinkKind.WAIT}
    (row,) = planned.rows
    assert row.evidence["waiting"] is True
