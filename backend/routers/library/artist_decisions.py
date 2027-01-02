"""Shared artist names: the list, its count, Keep separate and Undo (artist model phase 5 PR 4,
SPEC S10 to S12; AUD-R134, AUD-R135). Merging is the merge route's (``artists.py``)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict

from backend.dependencies import get_artist_decision_repo, get_current_token
from backend.domain.artist_decisions import UnknownDecisionError
from backend.repositories.artist_decisions import ArtistDecisionRepository
from backend.services import artist_decision_service as service

router = APIRouter()

Token = Annotated[str, Depends(get_current_token)]
Repo = Annotated[ArtistDecisionRepository, Depends(get_artist_decision_repo)]


class DecisionArtistInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str | None
    disambiguation: str | None
    mbid: str | None
    files: int
    root_id: str
    root_name: str | None


class DecisionInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID | None
    name: str
    reason: str
    plays: int
    artists: list[DecisionArtistInfo]


class ArtistDecisionsPage(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    open: list[DecisionInfo]
    kept: list[DecisionInfo]


class ArtistDecisionsCount(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    total: int
    kept: int


@router.get("/artist-decisions")
def list_artist_decisions(_token: Token, repo: Repo) -> ArtistDecisionsPage:
    return ArtistDecisionsPage.model_validate(service.list_decisions(repo))


@router.get("/artist-decisions/count")
def count_artist_decisions(_token: Token, repo: Repo) -> ArtistDecisionsCount:
    """The names to decide, the number on Library Status, and those kept separate."""
    return ArtistDecisionsCount.model_validate(service.count_decisions(repo))


@router.put("/artist-decisions/{row_id}/keep-separate", status_code=status.HTTP_204_NO_CONTENT)
def keep_separate(row_id: UUID, _token: Token, repo: Repo) -> None:
    _set_kept(repo, row_id, True)


@router.delete("/artist-decisions/{row_id}/keep-separate", status_code=status.HTTP_204_NO_CONTENT)
def undo_keep_separate(row_id: UUID, _token: Token, repo: Repo) -> None:
    _set_kept(repo, row_id, False)


def _set_kept(repo: ArtistDecisionRepository, row_id: UUID, kept: bool) -> None:
    try:
        service.set_kept(repo, row_id, kept)
    except UnknownDecisionError as unknown:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(unknown)) from unknown
