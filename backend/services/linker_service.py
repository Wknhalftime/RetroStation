"""Evidence linking in the artist stage (artist model phase 4.2 PR 2, SPEC S4, S5, E1; D2, D5,
D12, D14, D15, D16; design C1, C30, C36, M9, M14; readings R-a, R-b, R-d, R-i; AUD-R096).

``plan_name`` is what the stage and the gate's dry run share for one name: gather the evidence
(PR 1's ``gather_evidence``, from the cache only), decide (``decide``), and plan the write
through ``LogNameLinkService.plan_answer``, which only reads. It returns the plan and the rows
``linker_decisions`` records; the stage writes them (``artist_matching_service``).

- **What a decision writes (S4, D12):** a link is an active link; a suggestion or a review a
  suggested one, the conflict in the evidence; each ``MatchTier.EVIDENCE``, with evidence v1.
  The name's status comes from its links (C36).
- **A link beside a review (D39):** a name with a review among its decisions is held for review
  whole: its links are written as suggestions too, so it reaches the queue with its candidates
  (as many as the queue's suggestion cap holds, AUD-R038).
  The evidence says ``held_for_review``; ``linker_decisions`` keeps what ``decide()`` said.
- **Waiting (D40, E1, D20):** evidence v1 and every decision row save ``waiting``, so a name
  that links while a search it needs isn't cached can be found later.
- **A wait (E1, D14):** a name whose needed search isn't cached writes nothing but
  ``WAITING_FOR_MUSICBRAINZ``, with no detail, so the Resolution Center says its words.
- **Nothing found:** ``NO_CANDIDATES``. Neither starts a cascade.
- **A rejected pair (C19):** a link to it is held back with ``LINK_REJECTED``, as today's stage
  holds one; the link service keeps 2a's D7, placeholders (C7) and manual pairs (C18).
- **The mode (D5, D16):** ``linker_mode`` reads the ``artist_linker`` row; ``linker`` counts only
  while the gate passes at the run's thresholds (``link_gate``); else the linker dry-runs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import cast

from backend.domain.broadcast import BroadcastArtist
from backend.domain.enums import (
    ArtistNameSource,
    LinkerMode,
    LinkKind,
    MatchStatus,
    MatchTier,
    ReasonCode,
)
from backend.domain.linking import (
    ARTIST_LINKER_SETTING,
    Candidate,
    Credit,
    Decision,
    LinkerDecisionRow,
    LinkingThresholds,
    NameEvidence,
    Performer,
    TitleVotes,
    decide,
    title_vote,
)
from backend.domain.log_name_status import NameState
from backend.repositories.artist_catalog import ArtistCatalogRepository
from backend.repositories.artist_names import ArtistNameRepository
from backend.repositories.link_evidence import LinkEvidenceRepository
from backend.repositories.linker_decisions import LinkerDecisionRepository
from backend.repositories.musicbrainz_cache import MusicBrainzCacheRepository
from backend.repositories.user_settings import UserSettingRepository
from backend.services import link_gate
from backend.services.link_evidence import EvidenceSources, gather_evidence
from backend.services.log_name_link_service import (
    AnswerPlan,
    LinkTarget,
    LogNameLinkService,
    MatcherAnswer,
)
from backend.services.matching_constants import MIN_PRESENTATION_SCORE
from backend.services.matching_reasons import format_link_rejected, format_placeholder_refused
from backend.services.mb_client import aliases_key
from backend.services.mb_types import MbArtistResult
from backend.services.normalization import normalize_artist

EVIDENCE_VERSION = 1
LINK_SCORE = 100.0
SUGGESTION_SCORE = float(MIN_PRESENTATION_SCORE)  # the queue's floor (AUD-R038)


@dataclass(frozen=True)
class LinkerInputs:
    """What the linker reads and records in a run: its ports, its thresholds and its run."""

    evidence: LinkEvidenceRepository
    cache: MusicBrainzCacheRepository
    decisions: LinkerDecisionRepository
    settings: UserSettingRepository
    aliases: ArtistNameRepository
    thresholds: LinkingThresholds
    run_id: str | None = None


def linker_mode(settings: UserSettingRepository, thresholds: LinkingThresholds) -> LinkerMode:
    """``linker`` only for a ``linker`` row while the gate passes at *thresholds* (D16); every
    other row, or none, reads ``dry_run`` (D5)."""
    found = settings.get(ARTIST_LINKER_SETTING)
    if found is None or found.value != LinkerMode.LINKER.value:
        return LinkerMode.DRY_RUN
    return LinkerMode.LINKER if link_gate.harness_passed(thresholds) else LinkerMode.DRY_RUN


@dataclass(frozen=True)
class NamePlan:
    """One name's linker plan: its decisions, what writing them does, the rows to record, and
    the MBIDs whose artist the write makes from a credit (R-i)."""

    name: BroadcastArtist
    decisions: tuple[Decision, ...]
    plan: AnswerPlan
    rows: tuple[LinkerDecisionRow, ...]
    made: tuple[str, ...]


def plan_name(
    name: BroadcastArtist,
    inputs: LinkerInputs,
    links: LogNameLinkService,
    catalog: ArtistCatalogRepository,
) -> NamePlan:
    """The linker's plan for *name*, reading only."""
    sources = EvidenceSources(evidence=inputs.evidence, cache=inputs.cache)
    evidence = gather_evidence(name.id, name.original_name, sources, inputs.thresholds)
    decisions = tuple(decide(evidence, inputs.thresholds))
    v1 = {
        d.performer.key: evidence_v1(d, decisions, evidence, inputs.thresholds, catalog)
        for d in decisions
        if d.performer is not None
    }
    answer, made = _answer(decisions, v1, evidence, catalog)
    answer = _hold_back_rejected(name, answer, links)
    rows = tuple(_row(name, inputs, d, v1, evidence) for d in decisions)
    return NamePlan(name, decisions, links.plan_answer(name.id, answer), rows, made)


# --- the answer ---------------------------------------------------------------------------------


def _target(
    performer: Performer, catalog: ArtistCatalogRepository
) -> tuple[str, MbArtistResult | None]:
    """The link target a performer key names, and the MusicBrainz credit to make an artist
    from when no catalog artist holds its MBID yet (R-i)."""
    kind, _, value = performer.key.partition(":")
    if kind != "mbid":
        return value, None
    if catalog.get_by_mbid(value) is not None:
        return value, None
    return value, cast(MbArtistResult, {"id": value, "name": performer.name})


def _answer(
    decisions: Sequence[Decision],
    v1: Mapping[str, Mapping[str, object]],
    evidence: NameEvidence,
    catalog: ArtistCatalogRepository,
) -> tuple[MatcherAnswer, tuple[str, ...]]:
    if any(d.kind is LinkKind.WAIT for d in decisions):
        return MatcherAnswer(
            NameState(MatchStatus.NEEDS_REVIEW, ReasonCode.WAITING_FOR_MUSICBRAINZ)
        ), ()
    if evidence.manual:
        return MatcherAnswer(NameState(MatchStatus.PENDING)), ()
    active: list[LinkTarget] = []
    suggested: list[LinkTarget] = []
    made: list[str] = []
    for decision in decisions:
        if decision.performer is None:
            continue
        target, credit = _target(decision.performer, catalog)
        if credit is not None:
            made.append(target)
        linked = _written_active(decision, decisions)
        built = LinkTarget(
            target,
            MatchTier.EVIDENCE,
            LINK_SCORE if linked else SUGGESTION_SCORE,
            credit,
            v1[decision.performer.key],
        )
        (active if linked else suggested).append(built)
    if active:
        proposed = NameState(MatchStatus.AUTO_MATCHED)
    elif suggested:
        proposed = NameState(MatchStatus.NEEDS_REVIEW, ReasonCode.LINK_SUGGESTED)
    else:
        proposed = NameState(MatchStatus.NEEDS_REVIEW, ReasonCode.NO_CANDIDATES)
    link = active[0] if active else None
    answer = MatcherAnswer(
        proposed, link=link, links=tuple(active[1:]), suggestions=tuple(suggested)
    )
    return answer, tuple(made)


def _held_for_review(decisions: Sequence[Decision]) -> bool:
    """D39: a review among a name's decisions holds the whole name for review, so it reaches the
    queue with its candidates (M14, D12; the suggestion cap, AUD-R038, still applies) rather
    than being matched on a link beside it."""
    return any(d.kind is LinkKind.REVIEW for d in decisions)


def _written_active(decision: Decision, decisions: Sequence[Decision]) -> bool:
    """Whether *decision* is written as an active link: a link no review holds back (D39)."""
    return decision.kind is LinkKind.LINK and not _held_for_review(decisions)


def _hold_back_rejected(
    name: BroadcastArtist, answer: MatcherAnswer, links: LogNameLinkService
) -> MatcherAnswer:
    """C7 then C19 (1c S5, 1b S4), in today's stage's order (``hold_back_refused_link``): a
    target that names a special-purpose artist, then one whose pair the curator rejected, is
    taken out of the links and the suggestions alike, and the status is worked out again from
    what is left. When nothing is left the name waits in review with the reason the first
    refused target gives: NO_CANDIDATES for a placeholder, LINK_REJECTED for a rejected pair."""
    if not _targets(answer):
        return answer
    placeholders = links.placeholders_in(answer)
    left = _without_targets(answer, set(placeholders))
    if placeholders and not _targets(left):
        return MatcherAnswer(
            NameState(
                MatchStatus.NEEDS_REVIEW,
                ReasonCode.NO_CANDIDATES,
                format_placeholder_refused(next(iter(placeholders.values()))),
            )
        )
    rejected = links.rejected_in(name.id, left)
    kept = _without_targets(left, set(rejected))
    if not placeholders and not rejected:
        return answer
    if kept.link is not None:
        return kept
    if kept.suggestions:
        return MatcherAnswer(
            NameState(MatchStatus.NEEDS_REVIEW, ReasonCode.LINK_SUGGESTED),
            suggestions=kept.suggestions,
        )
    first = rejected[_targets(left)[0].target]
    return MatcherAnswer(
        NameState(
            MatchStatus.NEEDS_REVIEW, ReasonCode.LINK_REJECTED, format_link_rejected(first.name)
        )
    )


def _targets(answer: MatcherAnswer) -> list[LinkTarget]:
    """Every target *answer* names: its links first, then its suggestions."""
    active = [answer.link] if answer.link is not None else []
    return active + list(answer.links) + list(answer.suggestions)


def _without_targets(answer: MatcherAnswer, refused: set[str]) -> MatcherAnswer:
    """*answer* without the targets in *refused*, its proposal kept."""
    active = [
        t
        for t in ([answer.link] if answer.link is not None else []) + list(answer.links)
        if t.target not in refused
    ]
    return MatcherAnswer(
        answer.proposed,
        active[0] if active else None,
        tuple(t for t in answer.suggestions if t.target not in refused),
        tuple(active[1:]),
    )


def _row(
    name: BroadcastArtist,
    inputs: LinkerInputs,
    decision: Decision,
    v1: Mapping[str, Mapping[str, object]],
    evidence: NameEvidence,
) -> LinkerDecisionRow:
    performer = decision.performer
    record = (
        v1[performer.key]
        if performer is not None
        else {
            "version": EVIDENCE_VERSION,
            "decision": decision.kind.value,
            "waiting": evidence.waiting,
            "thresholds": asdict(inputs.thresholds),
            "words": list(evidence.words),
        }
    )
    return LinkerDecisionRow(
        broadcast_artist_id=name.id,
        run_id=inputs.run_id,
        kind=decision.kind,
        target_key=None if performer is None else performer.key,
        target_name=None if performer is None else performer.name,
        evidence=record,
    )


# --- evidence v1 (C30, R-d) ---------------------------------------------------------------------


def _source(
    performer: Performer, evidence: NameEvidence, thresholds: LinkingThresholds
) -> Candidate | None:
    """The candidate a performer's decision rests on: one whose credit holds it, explaining a
    word if any does, the one with the most titles first."""
    holding = [c for c in evidence.candidates if performer.key in c.credit.keys]
    explaining = [c for c in holding if performer.key not in c.fit.bystanders] or holding
    if not explaining:
        return None

    def votes(candidate: Candidate) -> int:
        return len(candidate.library_titles) + sum(
            1 for v in evidence.musicbrainz if _voted(v, candidate.credit, thresholds)
        )

    return max(explaining, key=votes)


def _voted(votes: TitleVotes, credit: Credit, thresholds: LinkingThresholds) -> bool:
    winner = title_vote(votes, thresholds)
    return winner is not None and winner.keys == credit.keys


def _credit_ref(credit: Credit) -> dict[str, str]:
    return {
        "key": ",".join(sorted(credit.keys)),
        "name": " & ".join(p.name for p in credit.performers),
    }


def _musicbrainz_title(
    votes: TitleVotes, candidate: Candidate, thresholds: LinkingThresholds
) -> dict[str, object]:
    tally: dict[frozenset[str], tuple[Credit, int]] = {}
    for credit, hits in votes.hits:
        held = tally.get(credit.keys, (credit, 0))
        tally[credit.keys] = (held[0], held[1] + hits)
    hits = tally.get(candidate.credit.keys, (candidate.credit, 0))[1]
    rivals = sorted(
        (pair for keys, pair in tally.items() if keys != candidate.credit.keys),
        key=lambda pair: (-pair[1], sorted(pair[0].keys)),
    )
    runner_up = rivals[0] if rivals else None
    explaining = candidate.credit.keys - candidate.fit.bystanders
    counted = votes.acts < thresholds.common_acts
    return {
        "title": votes.title,
        "found": "musicbrainz",
        "acts": votes.acts,
        "counted": counted,
        "rare": counted and votes.acts == 1 and votes.holder in explaining and len(tally) == 1,
        "hits": hits,
        "runner_up": None if runner_up is None else _credit_ref(runner_up[0]),
        "lead": hits - (0 if runner_up is None else runner_up[1]),
    }


def _titles(
    candidate: Candidate | None, evidence: NameEvidence, thresholds: LinkingThresholds
) -> list[dict[str, object]]:
    if candidate is None:
        return []
    library: list[dict[str, object]] = []
    for title in candidate.library_titles:
        counted = title.acts < thresholds.common_acts
        library.append(
            {
                "title": title.title,
                "found": "library",
                "acts": title.acts,
                "counted": counted,
                "rare": counted and title.acts == 1,
            }
        )
    voted = [
        _musicbrainz_title(v, candidate, thresholds)
        for v in evidence.musicbrainz
        if _voted(v, candidate.credit, thresholds)
    ]
    return library + voted


def evidence_v1(
    decision: Decision,
    decisions: Sequence[Decision],
    evidence: NameEvidence,
    thresholds: LinkingThresholds,
    catalog: ArtistCatalogRepository,
) -> dict[str, object]:
    """The inputs ``decide()`` used for *decision*'s performer (C30). ``tier`` and ``score``
    stay at the top level, where the queue reads them (R-d); ``score`` is the one the link is
    written with, so a held link (D39) carries the suggestion score, and ``waiting`` says a
    search the reading needed wasn't cached (D40)."""
    performer = decision.performer
    assert performer is not None
    kind, _, value = performer.key.partition(":")
    artist = catalog.get_by_mbid(value) if kind == "mbid" else catalog.get_by_id(value)
    candidate = _source(performer, evidence, thresholds)
    fit = None if candidate is None else candidate.fit
    held = decision.kind is LinkKind.LINK and _held_for_review(decisions)
    return {
        "version": EVIDENCE_VERSION,
        "tier": MatchTier.EVIDENCE.value,
        "score": LINK_SCORE if _written_active(decision, decisions) else SUGGESTION_SCORE,
        "decision": decision.kind.value,
        "held_for_review": held,
        "waiting": evidence.waiting,
        "signals": sorted(s.value for s in decision.signals),
        "thresholds": asdict(thresholds),
        "target": {
            "key": performer.key,
            "artist_id": None if artist is None else artist.id,
            "mbid": value if kind == "mbid" else (None if artist is None else artist.mbid),
            "name": performer.name if artist is None else artist.name,
            "disambiguation": None if artist is None else artist.disambiguation,
        },
        "coverage": {
            "words": list(evidence.words),
            "explained": [] if fit is None else sorted(fit.explained),
            "leftovers": [] if fit is None else list(fit.leftovers),
            "exact": False if fit is None else fit.exact,
            "fuzzy": False if fit is None else fit.fuzzy,
        },
        "titles": _titles(candidate, evidence, thresholds),
        "credit": (
            []
            if candidate is None
            else [{"key": p.key, "name": p.name} for p in candidate.credit.performers]
        ),
        "others": [
            {"key": d.performer.key, "decision": d.kind.value}
            for d in decisions
            if d.performer is not None and d.performer.key != performer.key
        ],
    }


# --- R-i: an artist made from a credit takes its cached aliases ---------------------------------


def write_aliases(
    made: Sequence[str], inputs: LinkerInputs, catalog: ArtistCatalogRepository
) -> None:
    """For each MBID the write made an artist of, its cached ``artist-aliases:`` names as that
    artist's ``musicbrainz_alias`` names (4.1's R10, C43). Reads the cache only."""
    for mbid in made:
        artist = catalog.get_by_mbid(mbid)
        entry = inputs.cache.get(aliases_key(mbid))
        if artist is None or entry is None:
            continue
        aliases = entry.response_data.get("aliases")
        for alias in aliases if isinstance(aliases, list) else []:
            name = str(alias.get("name") or "").strip() if isinstance(alias, dict) else ""
            normalized = normalize_artist(name) if name else ""
            if normalized:
                inputs.aliases.add(artist.id, name, normalized, ArtistNameSource.MUSICBRAINZ_ALIAS)
