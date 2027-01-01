"""The Resolution Center's "By artist" view (artist model phase 5 PR 1, SPEC S1 to S4; AUD-R127):
every log name under its artists, the names not linked yet, and one name with its performers.

In the detail's path and ``id`` an artist is a log name (``broadcast_artists``), as in the queue;
each of its ``links`` names a library artist. Read only: a performer is added with the name's
resolve route in ``matching.py``.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg import AsyncConnection

from backend.dependencies import get_current_token, get_db_connection, get_names_by_artist_reader
from backend.domain.names_by_artist import ArtistGroupPage, Performer, UnlinkedNamePage
from backend.repositories.names_by_artist import NamesByArtistReader
from backend.routers.matching import QueueArtist, read_name

router = APIRouter(dependencies=[Depends(get_current_token)])

DbConn = Annotated[AsyncConnection[Any], Depends(get_db_connection)]
Names = Annotated[NamesByArtistReader, Depends(get_names_by_artist_reader)]
Search = Annotated[str | None, Query(max_length=200)]
Offset = Annotated[int, Query(ge=0)]


class NameDetail(QueueArtist):
    """A log name as the queue shapes it, with all its songs, and its performers."""

    links: list[Performer]


def _search_text(q: str | None) -> str | None:
    return (q or "").strip() or None


@router.get("/artist-groups")
async def list_artist_groups(
    names: Names,
    q: Search = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Offset = 0,
) -> ArtistGroupPage:
    return await names.artist_groups(_search_text(q), limit, offset)


@router.get("/unlinked-names")
async def list_unlinked_names(
    names: Names,
    q: Search = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Offset = 0,
) -> UnlinkedNamePage:
    return await names.unlinked_names(_search_text(q), limit, offset)


@router.get("/artists/{name_id}")
async def get_name(name_id: UUID, conn: DbConn, names: Names) -> NameDetail:
    """One log name, listed by the queue or not."""
    name = await read_name(conn, name_id)
    if name is None:
        raise HTTPException(status_code=404, detail="Log name not found")
    return NameDetail(**name.model_dump(), links=await names.performers(name_id))
