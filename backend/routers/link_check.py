"""Link check's routes (artist model phase 4.2 PR 2, SPEC S7; D17; design C23).

``GET /api/v1/link-check`` reads the page; ``POST /api/v1/link-check/done`` takes the round and
the rows Lance marked wrong. Both are sync routes on ``SyncRepos`` (C75): the request's one
transaction commits when the route succeeds.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from backend.dependencies import SyncRepos, get_current_token
from backend.domain.link_check import LinkCheckNotOpenError, LinkCheckRowError, SampleRow
from backend.domain.system import StorageUnavailableError
from backend.services.link_check_service import LinkCheckPage, done, page

router = APIRouter()

Token = Annotated[str, Depends(get_current_token)]


class DoneBody(BaseModel):
    """Lance's Done: the round he judged, and the rows he marked wrong."""

    round: int
    wrong: list[UUID]


class LinkCheckRow(BaseModel):
    id: str
    name: str
    target_name: str
    target_mbid: str | None
    source: str
    label: str | None
    sure: bool | None
    basis: list[str]
    evidence: dict[str, Any]


class LinkCheckAnswer(BaseModel):
    state: str
    round: int | None
    sample: int
    labelled: int
    rows: list[LinkCheckRow]


def _row(row: SampleRow) -> LinkCheckRow:
    claude = row.claude
    return LinkCheckRow(
        id=str(row.id),
        name=row.link.log_name,
        target_name=row.link.target_name,
        target_mbid=row.link.target_mbid,
        source=row.link.source.value,
        label=None if claude is None else claude.label.value,
        sure=None if claude is None else claude.sure,
        basis=[] if claude is None else list(claude.basis),
        evidence=dict(row.link.evidence),
    )


def _answer(found: LinkCheckPage) -> LinkCheckAnswer:
    return LinkCheckAnswer(
        state=found.state.value,
        round=found.round,
        sample=found.sample,
        labelled=found.labelled,
        rows=[_row(row) for row in found.rows],
    )


@router.get("", response_model=LinkCheckAnswer)
def get_link_check(repos: SyncRepos, _token: Token) -> LinkCheckAnswer:
    """The page: its state, round, the sample's size, Claude's progress and the rows."""
    try:
        return _answer(page(repos.link_check))
    except StorageUnavailableError as lost:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "unavailable") from lost


@router.post("/done", response_model=LinkCheckAnswer)
def post_done(body: DoneBody, repos: SyncRepos, _token: Token) -> LinkCheckAnswer:
    """Done: 409 while no round is open, 422 for a row not on the page."""
    try:
        found = done(repos.link_check, body.round, set(body.wrong), datetime.now(UTC))
    except LinkCheckNotOpenError as closed:
        raise HTTPException(status.HTTP_409_CONFLICT, str(closed)) from closed
    except LinkCheckRowError as stray:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(stray)) from stray
    except StorageUnavailableError as lost:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "unavailable") from lost
    return _answer(found)
