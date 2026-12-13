"""The Settings page's MusicBrainz source (AUD-R107).

``GET /api/v1/musicbrainz/source`` answers what the page shows: the source in effect, whether a
local copy is set up, whether it answers, and its data date. Saving the choice goes through
``PUT /api/v1/settings/musicbrainz_source``. No connection detail is ever in the body.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from backend.dependencies import get_current_token, get_musicbrainz_source_status
from backend.services.mb_source import SourceStatus

router = APIRouter()

Token = Annotated[str, Depends(get_current_token)]
StatusOf = Annotated[Callable[[], SourceStatus], Depends(get_musicbrainz_source_status)]


class SourceBody(BaseModel):
    source: str
    configured: bool
    status: str
    replicated_at: str | None


def _iso_utc(moment: datetime | None) -> str | None:
    """*moment* as ISO 8601 in UTC with a ``Z``, the shape the frontend parses."""
    if moment is None:
        return None
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


@router.get("/source")
async def musicbrainz_source(_token: Token, status_of: StatusOf) -> SourceBody:
    """The page's view of the MusicBrainz source. Read in a worker thread: a copy that is down
    waits out the connect timeout, which must not hold the event loop."""
    status = await asyncio.to_thread(status_of)
    return SourceBody(
        source=status.source.value,
        configured=status.configured,
        status=status.state.value,
        replicated_at=_iso_utc(status.replicated_at),
    )
