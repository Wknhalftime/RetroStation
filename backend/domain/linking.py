"""Evidence linking: one log name's evidence in, its link decisions out (artist model phase 4.2
PR 1, SPEC S1, S3, E3; D1; design C1, C6, C8, C9, C10, C25, C55, C67, M9, M10, M14; AUD-R036,
AUD-R095).

``decide(evidence, thresholds)`` is pure: it reads only what the sources gathered.

- **Titles that count (C8, M10):** a title fewer than ``common_acts`` distinct acts hold. A
  library title and a MusicBrainz title of the same name count once.
- **Rare:** a library title one act holds; or a MusicBrainz title whose local count is exactly
  1, held by the same act, with every covering hit on that credit (D1). A count of 0 is unknown.
- **A MusicBrainz title votes (D1)** for the credit with the most covering hits, by a lead of
  ``title_lead``; a tie votes for nobody, and no score is read.
- **Strong (C1, C9, C67):** the owned-song anchor (the name covers every word with no near miss
  and the library holds a played title of the credit that counts); or a name with no near miss
  and two counting titles or one rare one; or a near-miss name and two counting titles.
- **Conflicts (M14, D1):** a strong candidate and another credit sharing a word of the name and
  holding a counting title both go to review, unless both credits' explaining performers are the
  same (Aerosmith, and Run-D.M.C. feat. Aerosmith). A rival with the name alone doesn't block.
- **Near misses (C10):** a near-miss name links only when it is the one strong candidate.
- **Suggestions:** an exact name, a name with no near miss covering every word, or a candidate
  with a counting title. Anything else decides nothing. A performer of a credit who explains no
  word is suggested, never linked (C6).
- **One decision per performer**, the strongest. A manual link leaves the name alone (C18, E3);
  a name that links nothing and whose needed search isn't cached also waits (E1).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from uuid import UUID

from backend.domain.enums import LinkKind, LinkSignal

# The user setting that picks what the linker does in the artist stage (phase 4.2 S5, R-a).
ARTIST_LINKER_SETTING = "artist_linker"


@dataclass(frozen=True)
class Performer:
    """An act: its key (``mbid:…`` or ``artist:…``, as C8 counts acts) and its name."""

    key: str
    name: str


@dataclass(frozen=True)
class Credit:
    """The performers a file or a MusicBrainz hit is credited to, in their order."""

    performers: tuple[Performer, ...]

    @property
    def keys(self) -> frozenset[str]:
        """The credit's acts, whatever their order: two credits of the same acts are one."""
        return frozenset(p.key for p in self.performers)


@dataclass(frozen=True)
class NameFit:
    """How a credit's names explain the log name's words (C2)."""

    explained: frozenset[int]  # indexes of the log words a performer's word pairs with
    exact: bool = False  # every word equal, one to one, nothing of the credit left over
    fuzzy: bool = False  # a pair is only a near miss
    leftovers: tuple[str, ...] = ()  # the credit's words no log word pairs with
    bystanders: frozenset[str] = field(default_factory=frozenset)  # keys explaining no word


@dataclass(frozen=True)
class LibraryTitle:
    """A played title a present file of the candidate's credit holds, and its C8 count."""

    title: str
    acts: int


@dataclass(frozen=True)
class Candidate:
    credit: Credit
    fit: NameFit
    library_titles: tuple[LibraryTitle, ...] = ()


@dataclass(frozen=True)
class TitleVotes:
    """One cached name + title search: the title, its C8 count, the sole act holding it
    locally (or None), and the covering hits per credit (D1)."""

    title: str
    acts: int
    holder: str | None
    hits: tuple[tuple[Credit, int], ...]


@dataclass(frozen=True)
class PlayedTitle:
    """A title a log name played: normalized, as logged, and how often."""

    normalized_title: str
    title: str
    plays: int


@dataclass(frozen=True)
class TitleActs:
    """C8's count of distinct acts holding a title, and the one act when there is one."""

    count: int
    sole: str | None


@dataclass(frozen=True)
class NameEvidence:
    """Everything ``decide`` reads about one log name."""

    name: str
    words: tuple[str, ...]
    candidates: tuple[Candidate, ...] = ()
    musicbrainz: tuple[TitleVotes, ...] = ()
    manual: bool = False
    waiting: bool = False


@dataclass(frozen=True)
class Decision:
    kind: LinkKind
    performer: Performer | None  # None only for WAIT
    signals: frozenset[LinkSignal] = field(default_factory=frozenset)


@dataclass(frozen=True)
class LinkingThresholds:
    """The linker's values, defaults here only (C25); ``build_thresholds`` builds them."""

    title_lead: int = 1  # D1: a title's lead in covering hits over the runner-up
    common_acts: int = 3  # C8: a title this many distinct acts hold doesn't count
    shortlist: int = 10  # C32: catalog names scored word by word per log name
    near_miss: float = 0.85  # C2: the similarity a near-miss word pair needs
    name_max_len: int = 30  # the log's name field: a name filling it may be cut off


@dataclass(frozen=True)
class LinkerDecisionRow:
    """One decision of one linker run, as ``linker_decisions`` holds it (phase 4.2 S5): the
    performer it names (none for a wait) and its evidence v1."""

    broadcast_artist_id: UUID
    run_id: str | None
    kind: LinkKind
    target_key: str | None
    target_name: str | None
    evidence: Mapping[str, object]


_STRENGTH = {LinkKind.LINK: 3, LinkKind.REVIEW: 2, LinkKind.SUGGEST: 1}


def title_vote(votes: TitleVotes, thresholds: LinkingThresholds) -> Credit | None:
    """The credit holding the most covering hits, when it leads the runner-up by
    ``title_lead``; None on a tie or no hits (D1)."""
    tally: dict[frozenset[str], int] = {}
    first: dict[frozenset[str], Credit] = {}
    for credit, hits in votes.hits:
        tally[credit.keys] = tally.get(credit.keys, 0) + hits
        first.setdefault(credit.keys, credit)
    ranked = sorted(tally.items(), key=lambda item: -item[1])
    if not ranked:
        return None
    best, runner_up = ranked[0][1], (ranked[1][1] if len(ranked) > 1 else 0)
    if best == runner_up or best - runner_up < thresholds.title_lead:
        return None
    return first[ranked[0][0]]


@dataclass(frozen=True)
class _Weighed:
    """One candidate and the evidence that counts for it."""

    candidate: Candidate
    explaining: frozenset[str]  # its performers who explain a word
    library: frozenset[str]  # counting library titles
    musicbrainz: frozenset[str]  # counting MusicBrainz titles voting for it
    rare: bool
    covers: bool  # every log word explained, with no near miss

    @property
    def titles(self) -> frozenset[str]:
        return self.library | self.musicbrainz

    @property
    def fuzzy(self) -> bool:
        return self.candidate.fit.fuzzy

    @property
    def anchor(self) -> bool:
        return self.covers and bool(self.library)

    @property
    def strong(self) -> bool:
        if self.anchor or len(self.titles) >= 2:
            return True
        return self.rare and not self.fuzzy

    @property
    def is_candidate(self) -> bool:
        return self.strong or self.candidate.fit.exact or self.covers or bool(self.titles)

    @property
    def signals(self) -> frozenset[LinkSignal]:
        if self.anchor:
            return frozenset({LinkSignal.ANCHOR})
        found = {LinkSignal.NAME}
        found |= {LinkSignal.LIBRARY_TITLE} if self.library else set()
        found |= {LinkSignal.MUSICBRAINZ_TITLE} if self.musicbrainz else set()
        found |= {LinkSignal.RARE_TITLE} if self.rare else set()
        return frozenset(found)


def decide(evidence: NameEvidence, thresholds: LinkingThresholds) -> list[Decision]:
    """Each performer's one decision for this log name (C1); a manual link gets none."""
    if evidence.manual:
        return []
    weighed = [_weigh(c, evidence, thresholds) for c in evidence.candidates]
    candidates = [w for w in weighed if w.candidate.fit.explained and w.is_candidate]
    in_review = _in_conflict(candidates)
    strong = sum(1 for w in candidates if w.strong)
    decisions: dict[str, Decision] = {}
    for position, found in enumerate(candidates):
        kind = _kind(found, position in in_review, strong)
        for performer in found.candidate.credit.performers:
            own = kind if performer.key in found.explaining else LinkKind.SUGGEST
            _keep_strongest(decisions, performer, Decision(own, performer, found.signals))
    ordered = sorted(decisions.values(), key=_order)
    if evidence.waiting and not any(d.kind is LinkKind.LINK for d in ordered):
        ordered.append(Decision(LinkKind.WAIT, None))
    return ordered


def _weigh(candidate: Candidate, evidence: NameEvidence, thresholds: LinkingThresholds) -> _Weighed:
    fit = candidate.fit
    explaining = candidate.credit.keys - fit.bystanders
    counting = [t for t in candidate.library_titles if t.acts < thresholds.common_acts]
    votes = [
        v
        for v in evidence.musicbrainz
        if v.acts < thresholds.common_acts
        and (winner := title_vote(v, thresholds)) is not None
        and winner.keys == candidate.credit.keys
    ]
    every_word = frozenset(range(len(evidence.words)))
    return _Weighed(
        candidate=candidate,
        explaining=explaining,
        library=frozenset(t.title for t in counting),
        musicbrainz=frozenset(v.title for v in votes),
        rare=any(t.acts == 1 for t in counting) or any(_rare(v, explaining) for v in votes),
        covers=bool(every_word) and fit.explained == every_word and not fit.fuzzy,
    )


def _rare(votes: TitleVotes, explaining: frozenset[str]) -> bool:
    """D1: one local act, the credit's own, and every covering hit on one credit."""
    credits = {credit.keys for credit, _hits in votes.hits}
    return votes.acts == 1 and votes.holder in explaining and len(credits) == 1


def _in_conflict(candidates: list[_Weighed]) -> set[int]:
    """The positions of the candidates a strong one and its rivals send to review (M14, D1):
    a rival shares a word of the name, holds a counting title, and is another act."""
    review: set[int] = set()
    for i, found in enumerate(candidates):
        if not found.strong:
            continue
        for j, other in enumerate(candidates):
            if i == j or other.explaining == found.explaining or not other.titles:
                continue
            if found.candidate.fit.explained & other.candidate.fit.explained:
                review |= {i, j}
    return review


def _kind(found: _Weighed, in_review: bool, strong: int) -> LinkKind:
    """C10: a near-miss name links only when it is the one strong candidate."""
    if in_review:
        return LinkKind.REVIEW
    if found.strong and (not found.fuzzy or strong == 1):
        return LinkKind.LINK
    return LinkKind.SUGGEST


def _keep_strongest(
    decisions: dict[str, Decision], performer: Performer, decision: Decision
) -> None:
    """One decision per performer: the strongest, its signals joined with an equal one's."""
    held = decisions.get(performer.key)
    if held is None or _STRENGTH[decision.kind] > _STRENGTH[held.kind]:
        decisions[performer.key] = decision
    elif decision.kind is held.kind:
        decisions[performer.key] = replace(held, signals=held.signals | decision.signals)


def _order(decision: Decision) -> tuple[int, str]:
    key = "" if decision.performer is None else decision.performer.key
    return (-_STRENGTH.get(decision.kind, 0), key)
