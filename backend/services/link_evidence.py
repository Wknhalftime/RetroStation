"""The linker's evidence sources (artist model phase 4.2 PR 1 and PR 2b, SPEC S2, E1, D18, D20;
D1; design C2, C6, C8, C24, C32, C43, C67, M9, M33; 4.1's E5 and R-j; AUD-R036, AUD-R095).

``gather_evidence`` collects one log name's ``NameEvidence`` for ``decide``. Local sources come
first (C24):

- **the owned-song anchor (C67):** each credit of a present library file of a played title,
  kept when its names cover every word of the log name with no near miss;
- **exact names (C43, M33):** the artists the name points at, through ``artist_names`` and Merge;
- **close names (C32):** the catalog's ``shortlist`` nearest names, scored word by word (C2),
  kept when one explains a word and holds a played title in the library.

A candidate's library titles are those of present files credited to exactly its credit, among
the played titles that count: the library is asked only for a title C8 counts 1 to
``common_acts - 1`` acts for, since a count of 0 means no present file holds it and a common
title never counts or anchors (C8, C67).

MusicBrainz is read while a word of the name is left that the local links don't explain (D18,
AUD-R036): a word is explained when a candidate pairs with it whose performers who explain a word
(C6) all link (M9). It is read from the cache alone and by the key the 4.1 fill writes: titles
most played first, common ones skipped (C8), until two titles vote for one credit or one rare
title does (D1). A hit votes when its credit covers every word the search required; hits are
counted and no score is read. A missing entry stops the reading and marks the evidence waiting
(E1): a name that links nothing then waits, and a local link is made now (D20). A title-only
entry (4.1's E5) votes for nobody.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from uuid import UUID

from rapidfuzz import fuzz, process
from unidecode import unidecode

from backend.domain.enums import LinkKind
from backend.domain.linking import (
    Candidate,
    Credit,
    LibraryTitle,
    LinkingThresholds,
    NameEvidence,
    NameFit,
    Performer,
    PlayedTitle,
    TitleActs,
    TitleVotes,
    decide,
    title_vote,
)
from backend.domain.performances import FEATURING_WORDS
from backend.domain.system import MusicBrainzCache
from backend.repositories.link_evidence import LinkEvidenceRepository
from backend.repositories.musicbrainz_cache import MusicBrainzCacheRepository
from backend.services.cache_fill_words import name_title_search
from backend.services.mb_client import name_title_key
from backend.services.normalization import normalize_artist

# C2: joining words never split a name; they and the articles explain nothing.
_JOINERS = frozenset({"and", "with"}) | {w.rstrip(".") for w in FEATURING_WORDS}
_ARTICLES = frozenset({"the", "a", "an"})
_SPLIT = re.compile(r"[\s/,&+]+")
_CUT_MARKS = ("...", "…")
_UNKNOWN = TitleActs(count=0, sole=None)


def log_words(name: str) -> tuple[str, ...]:
    """C2's words of a name, lowercase and unaccented: joiners and "the", "a", "an" dropped,
    initials kept ("O." is "o"; "A." stays as an initial)."""
    words: list[str] = []
    for token in _SPLIT.split(name):
        word = re.sub(r"[^\w-]", "", unidecode(token).lower()).strip("-_")
        if not word or word in _JOINERS:
            continue
        if word in _ARTICLES and not token.endswith("."):
            continue
        words.append(word)
    return tuple(words)


@lru_cache(maxsize=65_536)
def _joined_words(name: str) -> str:
    return " ".join(log_words(name))


class _Pairing:
    """C2: the log words paired with a credit's words, pass by pass, each credit word once."""

    def __init__(self, words: Sequence[str], credit: Credit) -> None:
        self.words = tuple(words)
        self.slots = [(p.key, w) for p in credit.performers for w in log_words(p.name)]
        self.pairs: dict[int, tuple[int, ...]] = {}
        self.free = set(range(len(self.slots)))
        self.fuzzy = False

    def _open(self) -> list[int]:
        return [i for i in range(len(self.words)) if i not in self.pairs]

    def _take(self, word: int, slots: tuple[int, ...]) -> None:
        self.pairs[word] = slots
        self.free -= set(slots)

    def _first_free(self, wanted: str) -> int | None:
        return next((s for s in sorted(self.free) if self.slots[s][1] == wanted), None)

    def equal(self) -> None:
        for i in self._open():
            slot = self._first_free(self.words[i])
            if slot is not None:
                self._take(i, (slot,))

    def run_together(self) -> None:
        """ "BLACKSHEEP" is Black Sheep; "'N SYNC" is *NSYNC."""
        for i in self._open():
            for s in sorted(self.free):
                same_act = s + 1 in self.free and self.slots[s][0] == self.slots[s + 1][0]
                if same_act and self.slots[s][1] + self.slots[s + 1][1] == self.words[i]:
                    self._take(i, (s, s + 1))
                    break
        for i in self._open():
            if i + 1 in self.pairs or i + 1 >= len(self.words) or i in self.pairs:
                continue
            slot = self._first_free(self.words[i] + self.words[i + 1])
            if slot is not None:
                self._take(i, (slot,))
                self.pairs[i + 1] = (slot,)

    def prefixes(self) -> None:
        """C67: a word may be the start of a longer one ("O." for Olivia, "BR" for Brothers)."""
        for i in self._open():
            word = self.words[i]
            longer = (s for s in sorted(self.free) if self.slots[s][1].startswith(word))
            slot = next((s for s in longer if len(self.slots[s][1]) > len(word)), None)
            if slot is not None:
                self._take(i, (slot,))

    def near_misses(self, near_miss: float) -> None:
        for i in self._open():
            scored = [(fuzz.ratio(self.words[i], self.slots[s][1]), s) for s in sorted(self.free)]
            best = max(scored, key=lambda pair: (pair[0], -pair[1]), default=None)
            if best is not None and best[0] >= near_miss * 100:
                self._take(i, (best[1],))
                self.fuzzy = True


def fit_name(words: Sequence[str], credit: Credit, thresholds: LinkingThresholds) -> NameFit:
    """How *credit*'s names explain the log *words* (C2): in any order, a word pairing with an
    equal word, two run together, the start of a longer one, or a near miss (marked)."""
    pairing = _Pairing(words, credit)
    pairing.equal()
    all_equal = len(pairing.pairs) == len(pairing.words)
    pairing.run_together()
    pairing.prefixes()
    pairing.near_misses(thresholds.near_miss)
    used = {pairing.slots[s][0] for slots in pairing.pairs.values() for s in slots}
    return NameFit(
        explained=frozenset(pairing.pairs),
        exact=bool(pairing.words) and all_equal and not pairing.free,
        fuzzy=pairing.fuzzy,
        leftovers=tuple(pairing.slots[s][1] for s in sorted(pairing.free)),
        bystanders=frozenset(p.key for p in credit.performers if p.key not in used),
    )


@dataclass(frozen=True)
class EvidenceSources:
    """The ports the sources read: the local evidence, and the MusicBrainz cache."""

    evidence: LinkEvidenceRepository
    cache: MusicBrainzCacheRepository


@dataclass(frozen=True)
class _Library:
    """What the library holds of a name's played titles."""

    acts: Mapping[str, TitleActs]  # C8's count per played title
    credits: tuple[Credit, ...]  # distinct credits of present files, most played title first
    held: Mapping[frozenset[str], tuple[LibraryTitle, ...]]  # by exactly that credit

    def titles_of(self, credit: Credit) -> tuple[LibraryTitle, ...]:
        return self.held.get(credit.keys, ())


@dataclass(frozen=True)
class _Reading:
    """One name's reading: the ports, what the library holds of its titles, the thresholds."""

    sources: EvidenceSources
    library: _Library
    thresholds: LinkingThresholds


def gather_evidence(
    name_id: UUID,
    original_name: str,
    sources: EvidenceSources,
    thresholds: LinkingThresholds,
) -> NameEvidence:
    """One log name's evidence: the local sources, then the cache while a word is left that the
    local links don't explain (C24, D18). A name holding a manual link is read no further
    (C18)."""
    words = log_words(original_name)
    if sources.evidence.holds_manual_link(name_id):
        return NameEvidence(original_name, words, manual=True)
    played = sources.evidence.played_titles(name_id)
    reading = _Reading(sources, _library(sources.evidence, played, thresholds), thresholds)
    local = NameEvidence(original_name, words, _local_candidates(original_name, words, reading))
    if _links_explain_every_word(local, thresholds):
        return local
    return _with_musicbrainz(local, played, reading)


def _links_explain_every_word(local: NameEvidence, thresholds: LinkingThresholds) -> bool:
    """D18: something links, and every word pairs with a candidate whose performers who explain
    a word (C6) all link (M9). A word only a suggestion, a review or nothing explains is left."""
    linked = {
        d.performer.key
        for d in decide(local, thresholds)
        if d.kind is LinkKind.LINK and d.performer is not None
    }
    explained: set[int] = set()
    for candidate in local.candidates:
        explaining = candidate.credit.keys - candidate.fit.bystanders
        if explaining and explaining <= linked:
            explained |= candidate.fit.explained
    return bool(linked) and explained >= set(range(len(local.words)))


def _cut(title: PlayedTitle) -> bool:
    return title.title.rstrip().endswith(_CUT_MARKS)


def _library(
    evidence: LinkEvidenceRepository, played: Sequence[PlayedTitle], thresholds: LinkingThresholds
) -> _Library:
    """C8's counts, then the credits of the titles that count: a title no present file holds
    counts 0 acts and has none, and a common title never counts or anchors (C8, C67)."""
    full = [p.normalized_title for p in played if not _cut(p)]
    cut = [p.normalized_title for p in played if _cut(p)]
    acts = evidence.title_acts(full, cut)
    counting = {t for t, a in acts.items() if 0 < a.count < thresholds.common_acts}
    asked = [t for t in full if t in counting], [t for t in cut if t in counting]
    by_title = evidence.library_credits(*asked) if any(asked) else {}
    credits: dict[frozenset[str], Credit] = {}
    held: dict[frozenset[str], list[LibraryTitle]] = {}
    for title in played:
        count = acts.get(title.normalized_title, _UNKNOWN).count
        for credit in by_title.get(title.normalized_title, []):
            credits.setdefault(credit.keys, credit)
            held.setdefault(credit.keys, []).append(LibraryTitle(title.normalized_title, count))
    return _Library(acts, tuple(credits.values()), {k: tuple(v) for k, v in held.items()})


def _local_candidates(
    original_name: str, words: tuple[str, ...], reading: _Reading
) -> tuple[Candidate, ...]:
    """Exact names, then the anchor's credits, then the shortlist; a credit found twice is
    kept as the first source found it."""
    evidence, library, thresholds = reading.sources.evidence, reading.library, reading.thresholds
    every = frozenset(range(len(words)))
    found: dict[frozenset[str], Candidate] = {}
    for performer in evidence.performers_named(normalize_artist(original_name)):
        credit = Credit((performer,))
        exact = NameFit(explained=every, exact=True)
        found.setdefault(credit.keys, Candidate(credit, exact, library.titles_of(credit)))
    for credit in library.credits:
        fit = fit_name(words, credit, thresholds)
        if every and fit.explained == every and not fit.fuzzy:
            found.setdefault(credit.keys, Candidate(credit, fit, library.titles_of(credit)))
    for performer in _shortlist(words, evidence.catalog(), thresholds.shortlist):
        credit = Credit((performer,))
        titles = library.titles_of(credit)
        fit = fit_name(words, credit, thresholds)
        if titles and fit.explained:
            found.setdefault(credit.keys, Candidate(credit, fit, titles))
    return tuple(found.values())


def _shortlist(words: tuple[str, ...], catalog: Sequence[Performer], size: int) -> list[Performer]:
    """C32: the catalog's *size* nearest names by a cheap whole-name similarity."""
    if not words or size <= 0 or not catalog:
        return []
    choices = [_joined_words(p.name) for p in catalog]
    ranked = process.extract(" ".join(words), choices, scorer=fuzz.token_sort_ratio, limit=size)
    return [catalog[index] for _choice, _score, index in ranked]


def _with_musicbrainz(
    local: NameEvidence, played: Sequence[PlayedTitle], reading: _Reading
) -> NameEvidence:
    """Cached name + title searches, most played first, until the reading is settled (D1)."""
    thresholds = reading.thresholds
    read: list[TitleVotes] = []
    waiting = False
    for title in played:
        acts = reading.library.acts.get(title.normalized_title, _UNKNOWN)
        search = name_title_search(local.name, title.title, thresholds.name_max_len)
        if acts.count >= thresholds.common_acts or search is None:
            continue
        entry = reading.sources.cache.get(name_title_key(*search))
        if entry is None:
            waiting = True
            break
        hits = _covering_hits(entry, search[0], thresholds)
        read.append(TitleVotes(title.normalized_title, acts.count, acts.sole, hits))
        if _settled(read, thresholds):
            break
    voted = _voted_candidates(local, read, reading)
    return replace(
        local, candidates=local.candidates + voted, musicbrainz=tuple(read), waiting=waiting
    )


def _covering_hits(
    entry: MusicBrainzCache, required: tuple[str, ...], thresholds: LinkingThresholds
) -> tuple[tuple[Credit, int], ...]:
    """The entry's covering hits, counted per credit, most first (D1); a title-only entry
    has none."""
    data = entry.response_data
    if data.get("title_only") is True:
        return ()
    needed = tuple(w for word in required for w in log_words(word))
    tally: dict[frozenset[str], tuple[Credit, int]] = {}
    recordings = data.get("recordings")
    for hit in recordings if isinstance(recordings, list) else []:
        credits = _hit_credits(hit)
        if credits is None or not any(_covers(needed, c, thresholds) for c in credits):
            continue
        credit, hits = tally.get(credits[0].keys, (credits[0], 0))
        tally[credit.keys] = (credit, hits + 1)
    return tuple(sorted(tally.values(), key=lambda pair: (-pair[1], sorted(pair[0].keys))))


def _hit_credits(hit: object) -> tuple[Credit, Credit] | None:
    """A slim hit's credit by its artists' names, and the same acts by their credited names;
    None when the hit carries no credited artist."""
    parts = hit.get("artist-credit") if isinstance(hit, dict) else None
    named: list[Performer] = []
    credited: list[Performer] = []
    for part in parts if isinstance(parts, list) else []:
        artist = part.get("artist") if isinstance(part, dict) else None
        if not isinstance(artist, dict) or not isinstance(artist.get("id"), str):
            continue
        key = f"mbid:{artist['id']}"
        named.append(Performer(key, str(artist.get("name", ""))))
        credited.append(Performer(key, str(part.get("name") or artist.get("name", ""))))
    if not named:
        return None
    return Credit(tuple(named)), Credit(tuple(credited))


def _covers(needed: tuple[str, ...], credit: Credit, thresholds: LinkingThresholds) -> bool:
    """A hit covers when its credit pairs every word the search required (D1)."""
    return fit_name(needed, credit, thresholds).explained == frozenset(range(len(needed)))


def _settled(read: Sequence[TitleVotes], thresholds: LinkingThresholds) -> bool:
    """Two titles vote for one credit, or one rare title does (D1)."""
    winners = [(votes, title_vote(votes, thresholds)) for votes in read]
    agreeing = Counter(winner.keys for _votes, winner in winners if winner is not None)
    if any(n >= 2 for n in agreeing.values()):
        return True
    return any(
        winner is not None
        and votes.acts == 1
        and votes.holder in winner.keys
        and len({credit.keys for credit, _hits in votes.hits}) == 1
        for votes, winner in winners
    )


def _voted_candidates(
    local: NameEvidence, read: Sequence[TitleVotes], reading: _Reading
) -> tuple[Candidate, ...]:
    """The credits the titles vote for join the candidates, with their C2 fit."""
    known = {c.credit.keys for c in local.candidates}
    added: dict[frozenset[str], Candidate] = {}
    for votes in read:
        winner = title_vote(votes, reading.thresholds)
        if winner is None or winner.keys in known or winner.keys in added:
            continue
        fit = fit_name(local.words, winner, reading.thresholds)
        added[winner.keys] = Candidate(winner, fit, reading.library.titles_of(winner))
    return tuple(added.values())
