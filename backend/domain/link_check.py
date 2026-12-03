"""Link check: Lance's one page over the labelled sample (artist model phase 4.2 PR 2, SPEC S7;
D3, D6, D8, D17; design C23, M17; AUD-R096).

The sample holds automatic links from a linker dry run. Claude labels each one right or wrong,
sure or unsure. The page then goes in rounds, and these rules decide them (pure):

- **round 1:** every unsure label, every link whose target is an artist 2a's sweep made (by
  source or by D3's recompute, whatever its label), and ``SURE_SHOWN`` random sure ones;
- **Done:** every row of the open round gets Lance's label: wrong for the ones he marked, right
  for the rest. A *wrong sure label* is a sure label of Claude's that Lance's differs from;
- **after Done:** none so far finishes the check. The first adds ``SURE_SHOWN`` more sure rows,
  once (round 2). A second shows every row not yet shown (round 3), whose Done finishes.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from backend.domain.enums import LabelledBy, LinkCheckSource, LinkLabel

SURE_SHOWN = 10
"""Sure labels shown in round 1, and added once in round 2 (C23)."""

LAST_ROUND = 3

type Pick = Callable[[Sequence["SampleRow"], int], Sequence["SampleRow"]]
"""Chooses up to *n* of the rows given (the page's "random"; tests pass their own)."""


class LinkCheckError(Exception):
    """A Link check request the page's state refuses."""


class LinkCheckNotOpenError(LinkCheckError):
    """Done while no round is open: the sample is empty, or Claude is still labelling."""


class LinkCheckRowError(LinkCheckError):
    """Done named a row that isn't on the open round's page."""


@dataclass(frozen=True)
class SampleLink:
    """One automatic link of the sample: its log name, its target and its evidence."""

    broadcast_artist_id: UUID
    log_name: str
    target_key: str
    target_mbid: str | None
    target_name: str
    evidence: Mapping[str, object]
    source: LinkCheckSource


@dataclass(frozen=True)
class Label:
    """A label of a sampled link. ``sure`` and ``basis`` are Claude's only (D6)."""

    label: LinkLabel
    labelled_by: LabelledBy
    labelled_at: datetime
    sure: bool | None = None
    basis: tuple[str, ...] = ()


@dataclass(frozen=True)
class SampleRow:
    id: UUID
    link: SampleLink
    shown_round: int | None
    claude: Label | None
    lance: Label | None


def sweep_made(row: SampleRow, swept: Collection[str]) -> bool:
    """Whether the row links an artist 2a's sweep made: drawn as one, or its target is one by
    D3's recompute (*swept*: performer keys)."""
    return row.link.source is LinkCheckSource.SWEEP_MADE or row.link.target_key in swept


def is_sure(row: SampleRow, swept: Collection[str]) -> bool:
    """A sure label of Claude's on a row Link check needn't always show."""
    return row.claude is not None and row.claude.sure is True and not sweep_made(row, swept)


def first_round(rows: Sequence[SampleRow], swept: Collection[str], pick: Pick) -> list[UUID]:
    """Round 1's rows: every unsure label and sweep-made link, and SURE_SHOWN sure ones."""
    always = [row for row in rows if not is_sure(row, swept)]
    sure = [row for row in rows if is_sure(row, swept)]
    return [row.id for row in always] + [row.id for row in pick(sure, SURE_SHOWN)]


def wrong_sure(rows: Sequence[SampleRow]) -> int:
    """How many sure labels of Claude's Lance's label differs from."""
    return sum(
        1
        for row in rows
        if row.claude is not None
        and row.claude.sure is True
        and row.lance is not None
        and row.lance.label != row.claude.label
    )


def current_round(rows: Sequence[SampleRow]) -> int | None:
    shown = [row.shown_round for row in rows if row.shown_round is not None]
    return max(shown) if shown else None


def is_open(rows: Sequence[SampleRow]) -> bool:
    """A round is open while a row shown in it has no label of Lance's."""
    at = current_round(rows)
    return at is not None and any(r.shown_round == at and r.lance is None for r in rows)


def next_round(
    rows: Sequence[SampleRow], swept: Collection[str], pick: Pick
) -> tuple[int, list[UUID]] | None:
    """The round a finished round leads to, and its rows; None when the check is finished."""
    at = current_round(rows) or 1
    wrong = wrong_sure(rows)
    unshown = [row for row in rows if row.shown_round is None]
    if wrong >= 2 and at < LAST_ROUND:
        ids = [row.id for row in unshown]
        return (LAST_ROUND, ids) if ids else None
    if wrong == 1 and at == 1:
        more = pick([row for row in unshown if is_sure(row, swept)], SURE_SHOWN)
        ids = [row.id for row in more]
        return (2, ids) if ids else None
    return None
