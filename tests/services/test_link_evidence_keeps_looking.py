"""The sources keep looking (artist model phase 4.2 PR 2b, SPEC D18, D19, D20, S2; design C24,
C10, M9, M14; AUD-R036, AUD-R095 (2) and (4); D1, E1).

D18 (Lance, 2026-12-01: "Keep looking"): the cached MusicBrainz searches are read for a name
until every word of it is explained or the sources run out, not only when the local evidence
links nothing (C24, AUD-R036). A word is explained when it pairs with a local candidate whose
performers who explain a word (C6) all link (M9: acts explaining different words all link). A
word only a suggestion, a review or nothing explains is read for. Once read, the cache follows D1
as before: most played first, common titles skipped, until two titles agree or one rare one
does. A missing entry stops the read and marks the evidence waiting: a name that links nothing
then waits (E1), and a local link is made now: D20 (Lance, 2026-12-02, "As recommended").

What stays as it was: a name whose local links explain every word reads no MusicBrainz, a name
nothing local links reads it as before, and the cache is only read, never written.

A name + title hit votes only when its credit covers every word the search required (D1), so a
credit the cache finds shares the words A explains: a duet's, or another act's own name.
``decide()`` is unchanged, as D19 rules (Lance, 2026-12-02, "As recommended"): unless that
credit's performers who explain a word are A's own, it's A's rival (AUD-R095 (2), M14), so both
go to review, and a near-miss name still adds no second artist (C10).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from backend.domain.cache_fill import NamePair
from backend.domain.enums import FillTier, LinkKind
from backend.domain.linking import LinkingThresholds, NameEvidence, Performer, decide
from backend.domain.system import MusicBrainzCache
from backend.services.cache_fill_service import _pair_calls
from backend.services.link_evidence import EvidenceSources, gather_evidence
from tests.fakes.link_evidence import FakeLinkEvidenceRepository
from tests.fakes.musicbrainz_cache import FakeMusicBrainzCacheRepository

T = LinkingThresholds(title_lead=1, common_acts=3, shortlist=10, near_miss=0.85, name_max_len=30)

AEROSMITH_YUNGBLUD = "AEROSMITH/YUNGBLUD"  # C18's probe: "Rich Kids" is their duet


class _ReadOnlyCache(FakeMusicBrainzCacheRepository):
    """The cache as the sources see it: each key asked for is recorded, and once the case has
    seeded it, any write fails the case (the cache stays read-only)."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[str] = []
        self.sealed = False

    def get(self, cache_key: str) -> MusicBrainzCache | None:
        self.asked.append(cache_key)
        return super().get(cache_key)

    def get_many(self, cache_keys: Sequence[str]) -> dict[str, MusicBrainzCache]:
        self.asked.extend(cache_keys)
        return super().get_many(cache_keys)

    def set(self, cache: MusicBrainzCache) -> None:
        assert not self.sealed, "the sources wrote to the cache"
        super().set(cache)

    def set_many(self, caches: Sequence[MusicBrainzCache]) -> None:
        assert not self.sealed, "the sources wrote to the cache"
        super().set_many(caches)

    def delete_expired(self) -> int:
        assert not self.sealed, "the sources deleted from the cache"
        return super().delete_expired()


def world() -> tuple[FakeLinkEvidenceRepository, _ReadOnlyCache, EvidenceSources]:
    evidence, cache = FakeLinkEvidenceRepository(), _ReadOnlyCache()
    return evidence, cache, EvidenceSources(evidence=evidence, cache=cache)


def fill_key(original_name: str, title: str) -> str:
    """The key the 4.1 fill writes for this (name, title): its own planner, not a copy."""
    pair = NamePair(
        normalized_name=original_name.lower(),
        original_name=original_name,
        normalized_title=title.lower(),
        title=title,
        plays=1,
        in_library=True,
        common=False,
    )
    [call] = _pair_calls(FillTier.PAYOFF, [pair], T.name_max_len)
    return call.key


def hit(*parts: Performer) -> dict[str, Any]:
    """A slim name + title hit (4.1's ``_slim_name_title_hit``) credited to *parts*."""
    return {
        "id": str(uuid4()),
        "score": 100,
        "title": "t",
        "artist-credit": [
            {
                "name": p.name,
                "joinphrase": "",
                "artist": {"id": p.key.removeprefix("mbid:"), "name": p.name},
            }
            for p in parts
        ],
    }


def cached(cache: _ReadOnlyCache, name: str, title: str, hits: list[dict[str, Any]]) -> str:
    key = fill_key(name, title)
    now = datetime.now(tz=UTC)
    cache.set(
        MusicBrainzCache(
            id=uuid4(),
            cache_key=key,
            entity_type="recording-name-title",
            entity_mbid="",
            response_data={"count": len(hits), "title_only": False, "recordings": hits},
            cached_at=now,
            expires_at=now + timedelta(days=30),
        )
    )
    return key


def played(evidence: FakeLinkEvidenceRepository, *titles: str) -> UUID:
    """A log name that played *titles*, most played first."""
    name = uuid4()
    for n, title in enumerate(titles):
        evidence.play(name, title.lower(), 100 - n, original=title)
    return name


def decided(found: NameEvidence) -> set[tuple[LinkKind, str | None]]:
    return {(d.kind, d.performer and d.performer.key) for d in decide(found, T)}


def read(found: NameEvidence) -> list[str]:
    return [votes.title for votes in found.musicbrainz]


def credits_of(found: NameEvidence) -> set[frozenset[str]]:
    return {c.credit.keys for c in found.candidates}


# --- the acts -------------------------------------------------------------------------------------

AERO = Performer("mbid:aero", "Aerosmith")
YB = Performer("mbid:yb", "YUNGBLUD")
CHOIR = Performer("mbid:choir", "Studio Choir")  # a second act, so a title isn't rare


def _aerosmith_local(evidence: FakeLinkEvidenceRepository, *, rare: bool = True) -> None:
    """Aerosmith holds "one" and "two" in the library, so the close name links locally on two
    titles that count, and explains only AEROSMITH of AEROSMITH/YUNGBLUD."""
    evidence.add_artist(AERO.key, AERO.name)
    evidence.add_artist(CHOIR.key, CHOIR.name)
    for title in ("one", "two"):
        evidence.add_file(title, AERO)
        if not rare:
            evidence.add_file(title, CHOIR)


def _the_duet_in_the_cache() -> tuple[_ReadOnlyCache, EvidenceSources, UUID, str]:
    """AEROSMITH/YUNGBLUD: Aerosmith links locally; YUNGBLUD is nowhere local, and the cache
    holds the duet for both played titles."""
    evidence, cache, sources = world()
    _aerosmith_local(evidence)
    name = played(evidence, "One", "Two")
    first = cached(cache, AEROSMITH_YUNGBLUD, "One", [hit(AERO, YB)] * 2)
    cached(cache, AEROSMITH_YUNGBLUD, "Two", [hit(AERO, YB)] * 2)
    cache.sealed = True
    return cache, sources, name, first


# --- a word the local links leave is read for -----------------------------------------------------


def test_the_cache_is_read_for_a_word_the_local_links_leave() -> None:
    """D18, C24: Aerosmith links locally and explains AEROSMITH; YUNGBLUD is unexplained, so the
    cache is read, and the duet joins the candidates, explaining both words. The read settles on
    "one" alone: its one local act is Aerosmith, a member of the duet's credit, and its covering
    hits hold that credit alone. That's PR 1's reading of D1 (the sole holder counts when it's
    in the credit: ``_settled`` and ``decide``'s ``_rare``), and this case locks its
    consequence."""
    _, sources, name, _ = _the_duet_in_the_cache()

    found = gather_evidence(name, AEROSMITH_YUNGBLUD, sources, T)

    assert (read(found), found.waiting) == (["one"], False)
    [votes] = found.musicbrainz
    assert [(c.keys, n) for c, n in votes.hits] == [(frozenset({AERO.key, YB.key}), 2)]
    [duet] = [c for c in found.candidates if c.credit.keys == {AERO.key, YB.key}]
    assert duet.fit.explained == frozenset({0, 1})


def test_the_duet_the_cache_finds_and_the_local_act_go_to_review() -> None:
    """D19 (Lance, 2026-12-02, "As recommended"), AUD-R095 (2), M14: the duet is another credit
    than Aerosmith's own, and it shares the word AEROSMITH with a title voting for it, so both go
    to review. YUNGBLUD reaches review as a suggestion (D12) instead of being missed; Aerosmith's
    link becomes a review."""
    _, sources, name, _ = _the_duet_in_the_cache()

    found = gather_evidence(name, AEROSMITH_YUNGBLUD, sources, T)

    assert decided(found) == {(LinkKind.REVIEW, AERO.key), (LinkKind.REVIEW, YB.key)}


def test_a_word_only_a_suggestion_explains_is_still_read_for() -> None:
    """D18: YUNGBLUD is a close name holding one title that counts but isn't rare ("three",
    which a second act holds too), so it's only suggested and its word isn't explained. The
    cache is read for every counting title; none has a covering hit, so the decisions stay."""
    evidence, cache, sources = world()
    _aerosmith_local(evidence)
    evidence.add_artist(YB.key, YB.name)
    evidence.add_file("three", YB)
    evidence.add_file("three", CHOIR)
    name = played(evidence, "One", "Two", "Three")
    for title in ("One", "Two", "Three"):
        cached(cache, AEROSMITH_YUNGBLUD, title, [])
    cache.sealed = True

    found = gather_evidence(name, AEROSMITH_YUNGBLUD, sources, T)

    assert (read(found), found.waiting) == (["one", "two", "three"], False)
    assert decided(found) == {(LinkKind.LINK, AERO.key), (LinkKind.SUGGEST, YB.key)}


def test_a_word_only_a_review_explains_is_still_read_for() -> None:
    """D18: Aerosmith links on AEROSMITH, while two acts both named YUNGBLUD conflict on
    YUNGBLUD (one holds two titles, the other one; M14), so both are in review and that word
    isn't explained. The cache is read for every counting title; none has a covering hit, so
    the decisions stay."""
    evidence, cache, sources = world()
    _aerosmith_local(evidence)
    other = evidence.add_artist("mbid:yb2", "YUNGBLUD")
    evidence.add_artist(YB.key, YB.name)
    for title, act in (("three", YB), ("four", YB), ("five", other)):
        evidence.add_file(title, act)
    titles = ("One", "Two", "Three", "Four", "Five")
    name = played(evidence, *titles)
    for title in titles:
        cached(cache, AEROSMITH_YUNGBLUD, title, [])
    cache.sealed = True

    found = gather_evidence(name, AEROSMITH_YUNGBLUD, sources, T)

    assert (read(found), found.waiting) == (["one", "two", "three", "four", "five"], False)
    assert decided(found) == {
        (LinkKind.LINK, AERO.key),
        (LinkKind.REVIEW, YB.key),
        (LinkKind.REVIEW, "mbid:yb2"),
    }


def test_the_read_for_the_word_stops_once_settled() -> None:
    """D1, S-e: Aerosmith's two titles count but aren't rare (a second act holds each), so the
    read needs two agreeing titles: it stops after "two", and "three", cached as it is, isn't
    read."""
    evidence, cache, sources = world()
    _aerosmith_local(evidence, rare=False)
    name = played(evidence, "One", "Two", "Three")
    for title in ("One", "Two", "Three"):
        cached(cache, AEROSMITH_YUNGBLUD, title, [hit(AERO, YB)] * 2)
    cache.sealed = True

    found = gather_evidence(name, AEROSMITH_YUNGBLUD, sources, T)

    assert (read(found), found.waiting) == (["one", "two"], False)


def test_a_missing_entry_stops_the_read_and_holds_no_local_link() -> None:
    """E1, L11, D20 (Lance, 2026-12-02, "As recommended"): the read for YUNGBLUD meets an entry
    the cache doesn't hold yet, so it stops and the evidence is marked waiting. ``decide()``
    waits only when nothing links, so Aerosmith's local link is made now and nothing waits."""
    evidence, cache, sources = world()
    _aerosmith_local(evidence)
    name = played(evidence, "One", "Two")
    cached(cache, AEROSMITH_YUNGBLUD, "Two", [hit(AERO, YB)] * 2)
    cache.sealed = True

    found = gather_evidence(name, AEROSMITH_YUNGBLUD, sources, T)

    assert (read(found), found.waiting) == ([], True)
    assert decided(found) == {(LinkKind.LINK, AERO.key)}


def test_a_near_miss_link_reads_on_and_adds_no_second_artist() -> None:
    """C10: Lynyrd Skynyrd links locally as a near miss (SKYNNYRD) and leaves KID ROCK, so the
    cache is read. The duet it finds is another credit sharing the near-miss words, so both go to
    review (M14, D19): a fuzzy name never links a second artist. The read settles on "free bird"
    alone because its one local act, Lynyrd Skynyrd, is a member of the duet's credit (PR 1's
    reading of D1, as in the first case)."""
    evidence, cache, sources = world()
    skynyrd = evidence.add_artist("mbid:ls", "Lynyrd Skynyrd")
    kid_rock = Performer("mbid:kr", "Kid Rock")
    for title in ("free bird", "simple man"):
        evidence.add_file(title, skynyrd)
    name = played(evidence, "Free Bird", "Simple Man")
    for title in ("Free Bird", "Simple Man"):
        cached(cache, "LYNYRD SKYNNYRD/KID ROCK", title, [hit(skynyrd, kid_rock)] * 2)
    cache.sealed = True

    found = gather_evidence(name, "LYNYRD SKYNNYRD/KID ROCK", sources, T)

    assert read(found) == ["free bird"]
    assert decided(found) == {(LinkKind.REVIEW, "mbid:ls"), (LinkKind.REVIEW, "mbid:kr")}


def test_a_cache_that_agrees_with_the_local_link_changes_nothing() -> None:
    """D18 and the sources running out: PRODUCT, cut off in the 30-character field, is never a
    search word, so Carlos Santana's local link leaves it unexplained and the cache is read. The
    hits vote for Carlos Santana himself, so no rival joins, and the link stands with the
    cached title beside its library one."""
    evidence, cache, sources = world()
    original = "CARLOS SANTANA AND THE PRODUCT"
    santana = evidence.add_artist("mbid:cs", "Carlos Santana")
    evidence.add_file("maria maria", santana)
    name = played(evidence, "Maria Maria")
    cached(cache, original, "Maria Maria", [hit(santana)] * 2)
    cache.sealed = True

    found = gather_evidence(name, original, sources, T)

    assert (read(found), found.waiting) == (["maria maria"], False)
    assert credits_of(found) == {frozenset({"mbid:cs"})}
    assert decided(found) == {(LinkKind.LINK, "mbid:cs")}


def test_reading_on_writes_nothing_to_the_cache() -> None:
    """The cache stays read-only: the read for YUNGBLUD only reads (the sealed cache fails the
    case on any write), and the entry is as it was. The read stops at "one" by PR 1's reading of
    D1, as in the first case: its one local act, Aerosmith, is a member of the duet's credit."""
    cache, sources, name, first = _the_duet_in_the_cache()
    before = cache.get(first)

    found = gather_evidence(name, AEROSMITH_YUNGBLUD, sources, T)

    assert read(found) == ["one"]
    assert (cache.writes, cache.get(first)) == (0, before)


# --- what stays as it was -------------------------------------------------------------------------


def test_a_name_whose_local_links_explain_every_word_reads_no_cache() -> None:
    """C24, M9: Carly Simon and James Taylor each link locally on their own titles, explaining
    different words, so every word is explained and nothing is asked of the cache, though it
    holds a duet that would send both to review."""
    evidence, cache, sources = world()
    carly = evidence.add_artist("mbid:cs", "Carly Simon")
    james = evidence.add_artist("mbid:jt", "James Taylor")
    for title, act in (("one", carly), ("two", carly), ("three", james), ("four", james)):
        evidence.add_file(title, act)
    name = played(evidence, "One", "Two", "Three", "Four")
    for title in ("One", "Two", "Three", "Four"):
        cached(cache, "CARLY SIMON/JAMES TAYLOR", title, [hit(carly, james)] * 2)
    cache.sealed = True

    found = gather_evidence(name, "CARLY SIMON/JAMES TAYLOR", sources, T)

    assert (read(found), cache.asked) == ([], [])
    assert decided(found) == {(LinkKind.LINK, "mbid:cs"), (LinkKind.LINK, "mbid:jt")}


def test_a_bystander_left_suggested_leaves_no_word_to_read_for() -> None:
    """C6, C67: C. SANTANA is anchored on a file credited to Carlos Santana and Rob Thomas. Rob
    Thomas explains no word, so he's only suggested, but the words are all Carlos Santana's, and
    he links: nothing is asked of the cache. (The initial keeps the exact-name source out, so the
    anchor's credit is the only candidate.)"""
    evidence, cache, sources = world()
    santana = evidence.add_artist("mbid:cs", "Carlos Santana")
    rob = evidence.add_artist("mbid:rt", "Rob Thomas")
    evidence.add_file("smooth", santana, rob)
    name = played(evidence, "Smooth")
    cached(cache, "C. SANTANA", "Smooth", [hit(santana, rob)] * 2)
    cache.sealed = True

    found = gather_evidence(name, "C. SANTANA", sources, T)

    assert (read(found), cache.asked) == ([], [])
    assert decided(found) == {(LinkKind.LINK, "mbid:cs"), (LinkKind.SUGGEST, "mbid:rt")}


def test_a_near_miss_link_that_explains_every_word_reads_no_cache() -> None:
    """C2, C10: a near-miss pair explains its word, so LYNYRD SKYNNYRD, linked to Lynyrd Skynyrd
    on two library titles, has nothing left to read for, though the cache holds another act."""
    evidence, cache, sources = world()
    skynyrd = evidence.add_artist("mbid:ls", "Lynyrd Skynyrd")
    for title in ("free bird", "simple man"):
        evidence.add_file(title, skynyrd)
    name = played(evidence, "Free Bird", "Simple Man")
    tribute = Performer("mbid:tr", "Lynyrd Skynnyrd")
    for title in ("Free Bird", "Simple Man"):
        cached(cache, "LYNYRD SKYNNYRD", title, [hit(tribute)] * 2)
    cache.sealed = True

    found = gather_evidence(name, "LYNYRD SKYNNYRD", sources, T)

    assert (read(found), cache.asked) == ([], [])
    assert decided(found) == {(LinkKind.LINK, "mbid:ls")}


def test_a_name_nothing_local_links_reads_the_cache_as_before() -> None:
    """C24, D1: YUNGBLUD's exact name alone is one signal, so nothing links locally; the cache is
    read most played first and stops at two agreeing titles, which link."""
    evidence, cache, sources = world()
    evidence.add_artist(YB.key, YB.name)
    name = played(evidence, "One", "Two", "Three")
    for title in ("One", "Two", "Three"):
        cached(cache, "YUNGBLUD", title, [hit(YB)] * 2)
    cache.sealed = True

    found = gather_evidence(name, "YUNGBLUD", sources, T)

    assert (read(found), found.waiting) == (["one", "two"], False)
    assert decided(found) == {(LinkKind.LINK, YB.key)}
