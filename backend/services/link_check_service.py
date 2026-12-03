"""Link check's page and its Done (artist model phase 4.2 PR 2, SPEC S7; D3, D17; design C23).

``page`` only reads. ``open_first_round`` (which Claude's label import calls) and ``done``
write through ``LinkCheckRepository`` in the caller's transaction and commit nothing. The round
rules are the domain's (``backend/domain/link_check.py``).
"""

from __future__ import annotations

import random
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from backend.domain.enums import LabelledBy, LinkLabel
from backend.domain.link_check import (
    SURE_SHOWN,
    Label,
    LinkCheckNotOpenError,
    LinkCheckRowError,
    Pick,
    SampleRow,
    current_round,
    first_round,
    is_open,
    next_round,
)
from backend.repositories.link_check import LinkCheckRepository

__all__ = ["SURE_SHOWN", "LinkCheckPage", "LinkCheckState", "done", "open_first_round", "page"]


class LinkCheckState(StrEnum):
    EMPTY = "empty"  # no sample yet
    LABELLING = "labelling"  # Claude's labels are under way; round 1 isn't open
    OPEN = "open"  # a round waits for Done
    FINISHED = "finished"


@dataclass(frozen=True)
class LinkCheckPage:
    state: LinkCheckState
    round: int | None
    sample: int  # rows in the sample
    labelled: int  # rows Claude has labelled
    rows: tuple[SampleRow, ...]  # the open round's rows to judge


def random_pick(rows: Sequence[SampleRow], n: int) -> Sequence[SampleRow]:
    """The page's "random": up to *n* of *rows*."""
    return random.sample(list(rows), min(n, len(rows)))


def page(repo: LinkCheckRepository) -> LinkCheckPage:
    rows = repo.rows()
    labelled = sum(1 for row in rows if row.claude is not None)
    if not rows:
        return LinkCheckPage(LinkCheckState.EMPTY, None, 0, 0, ())
    at = current_round(rows)
    if at is None:
        return LinkCheckPage(LinkCheckState.LABELLING, None, len(rows), labelled, ())
    if not is_open(rows):
        return LinkCheckPage(LinkCheckState.FINISHED, at, len(rows), labelled, ())
    shown = tuple(row for row in rows if row.shown_round == at)
    return LinkCheckPage(LinkCheckState.OPEN, at, len(rows), labelled, shown)


def open_first_round(repo: LinkCheckRepository, pick: Pick = random_pick) -> None:
    """Round 1, once every row has Claude's label and none is shown yet; else nothing."""
    rows = repo.rows()
    if not rows or any(row.claude is None or row.shown_round is not None for row in rows):
        return
    repo.show(first_round(rows, repo.sweep_made(), pick), 1)


def done(
    repo: LinkCheckRepository,
    shown_round: int,
    wrong: Collection[UUID],
    now: datetime,
    pick: Pick = random_pick,
) -> LinkCheckPage:
    """Lance's Done for *shown_round*: his "wrong" for the rows in *wrong*, his "right" for the
    other rows on the page, then the round that leads to. Done for a round no longer open
    changes nothing.

    Raises:
        LinkCheckNotOpenError: no round has opened yet.
        LinkCheckRowError: *wrong* names a row that isn't on the open round's page.
    """
    current = page(repo)
    if current.state in (LinkCheckState.EMPTY, LinkCheckState.LABELLING):
        raise LinkCheckNotOpenError("no round of Link check is open")
    if current.state is LinkCheckState.FINISHED or shown_round != current.round:
        return current
    on_page = {row.id for row in current.rows}
    if not set(wrong) <= on_page:
        raise LinkCheckRowError("only the rows on the page can be marked wrong")
    for row in current.rows:
        verdict = LinkLabel.WRONG if row.id in wrong else LinkLabel.RIGHT
        repo.add_label(row.id, Label(verdict, LabelledBy.LANCE, now))
    following = next_round(repo.rows(), repo.sweep_made(), pick)
    if following is not None:
        repo.show(following[1], following[0])
    return page(repo)
