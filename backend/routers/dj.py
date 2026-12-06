"""EXPERIMENTAL DJ desk over HTTP (branch experiment/dj): a station's DJ tab and the personalities.

Under ``/api/v1``, ``X-Airwave-Token`` required: ``/stations/{station_id}/dj`` (read, switch,
who is on air) and ``/dj/personalities`` (list is part of the tab; read, make, change, life,
delete). Errors map as the liner routes' do: not there 404, name taken or on the air 409, a
value refused 422 in FastAPI's list shape, a disk failure 503.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict

from backend.dependencies import get_current_token, get_dj_desk
from backend.domain.dj import (
    LIST_FIELDS,
    TEXT_FIELDS,
    DjError,
    DjStorageError,
    InvalidPersonalityError,
    PersonalityExistsError,
    PersonalityNotFoundError,
    PersonalityOnAirError,
    PersonalitySummary,
)
from backend.services.streaming import dj_desk
from backend.services.streaming.dj_desk import DjDesk

router = APIRouter()

Token = Annotated[str, Depends(get_current_token)]
Desk = Annotated[DjDesk, Depends(get_dj_desk)]


class PersonalitySummaryOut(BaseModel):
    """One line of the list on a station's DJ tab."""

    slug: str
    name: str
    worldview: str
    loves: list[str]
    cannot_stand: str
    has_life: bool
    life_entries: int
    on_air: bool


class StationDjOut(BaseModel):
    """GET /stations/{id}/dj: the DJ as the station's tab shows it."""

    enabled: bool
    has_profile: bool
    on: bool
    on_air: str | None
    personalities: list[PersonalitySummaryOut]


class PersonalityOut(BaseModel):
    """GET /dj/personalities/{slug}: every field, the life text and whether it is on the air."""

    slug: str
    on_air: bool
    life: str
    name: str
    worldview: str
    values: list[str]
    being_himself: list[str]
    reading: list[str]
    communicating: list[str]
    words: list[str]
    never_says: list[str]
    loves: list[str]
    cannot_stand: str
    own_life: str
    never: list[str]
    details: list[str]
    tics: list[str]


class SwitchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    on: bool


class OnAirIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    personality: str


class NewPersonalityIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    copy_from: str | None = None


class NewPersonalityOut(BaseModel):
    slug: str


class PersonalityIn(BaseModel):
    """PUT /dj/personalities/{slug}: only the fields sent change. The values are checked, and
    the reason given, by the desk."""

    model_config = ConfigDict(extra="forbid")

    name: Any = None
    worldview: Any = None
    values: Any = None
    being_himself: Any = None
    reading: Any = None
    communicating: Any = None
    words: Any = None
    never_says: Any = None
    loves: Any = None
    cannot_stand: Any = None
    own_life: Any = None
    never: Any = None
    details: Any = None
    tics: Any = None


class LifeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str


def _refused(error: DjError) -> HTTPException:
    if isinstance(error, PersonalityNotFoundError):
        return HTTPException(status.HTTP_404_NOT_FOUND, detail=f"not found: {error}")
    if isinstance(error, PersonalityExistsError | PersonalityOnAirError):
        return HTTPException(status.HTTP_409_CONFLICT, detail=str(error))
    if isinstance(error, InvalidPersonalityError):
        where = ["body", error.field or "body"]
        reason = [{"loc": where, "msg": str(error), "type": "value_error"}]
        return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=reason)
    if isinstance(error, DjStorageError):
        return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(error))
    return HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(error))


def _summary(line: PersonalitySummary) -> PersonalitySummaryOut:
    return PersonalitySummaryOut(
        slug=line.slug,
        name=line.name,
        worldview=line.worldview,
        loves=list(line.loves),
        cannot_stand=line.cannot_stand,
        has_life=line.has_life,
        life_entries=line.life_entries,
        on_air=line.on_air,
    )


@router.get("/stations/{station_id}/dj", response_model=StationDjOut)
async def read_station_dj(station_id: UUID, desk: Desk, _: Token) -> StationDjOut:
    try:
        found = await run_in_threadpool(dj_desk.read_station, desk, station_id)
    except DjError as error:
        raise _refused(error) from error
    return StationDjOut(
        enabled=found.enabled,
        has_profile=found.has_profile,
        on=found.on,
        on_air=found.on_air,
        personalities=[_summary(line) for line in found.personalities],
    )


@router.put("/stations/{station_id}/dj/switch", status_code=status.HTTP_204_NO_CONTENT)
async def switch_station_dj(station_id: UUID, body: SwitchIn, desk: Desk, _: Token) -> Response:
    try:
        await run_in_threadpool(dj_desk.set_switch, desk, station_id, body.on)
    except DjError as error:
        raise _refused(error) from error
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/stations/{station_id}/dj/on-air", status_code=status.HTTP_204_NO_CONTENT)
async def put_on_air(station_id: UUID, body: OnAirIn, desk: Desk, _: Token) -> Response:
    try:
        await run_in_threadpool(dj_desk.put_on_air, desk, station_id, body.personality)
    except DjError as error:
        raise _refused(error) from error
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/dj/personalities/{slug}", response_model=PersonalityOut)
async def read_personality(slug: str, desk: Desk, _: Token) -> PersonalityOut:
    try:
        found = await run_in_threadpool(dj_desk.read_personality, desk, slug)
    except DjError as error:
        raise _refused(error) from error
    person = found.personality
    fields: dict[str, Any] = {name: getattr(person, name) for name in TEXT_FIELDS}
    fields.update({name: list(getattr(person, name)) for name in LIST_FIELDS})
    return PersonalityOut(slug=person.slug, on_air=found.on_air, life=found.life, **fields)


@router.post(
    "/dj/personalities", status_code=status.HTTP_201_CREATED, response_model=NewPersonalityOut
)
async def create_personality(body: NewPersonalityIn, desk: Desk, _: Token) -> NewPersonalityOut:
    try:
        slug = await run_in_threadpool(dj_desk.create_personality, desk, body.name, body.copy_from)
    except DjError as error:
        raise _refused(error) from error
    return NewPersonalityOut(slug=slug)


@router.put("/dj/personalities/{slug}", status_code=status.HTTP_204_NO_CONTENT)
async def save_personality(slug: str, body: PersonalityIn, desk: Desk, _: Token) -> Response:
    try:
        await run_in_threadpool(
            dj_desk.save_personality, desk, slug, body.model_dump(exclude_unset=True)
        )
    except DjError as error:
        raise _refused(error) from error
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/dj/personalities/{slug}/life", status_code=status.HTTP_204_NO_CONTENT)
async def save_life(slug: str, body: LifeIn, desk: Desk, _: Token) -> Response:
    try:
        await run_in_threadpool(dj_desk.save_life, desk, slug, body.text)
    except DjError as error:
        raise _refused(error) from error
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/dj/personalities/{slug}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_personality(slug: str, desk: Desk, _: Token) -> Response:
    try:
        await run_in_threadpool(dj_desk.delete_personality, desk, slug)
    except DjError as error:
        raise _refused(error) from error
    return Response(status_code=status.HTTP_204_NO_CONTENT)
