"""EXPERIMENTAL (branch experiment/dj): what a station's DJ tab reads and changes.

One function per thing the tab does. They work on the files only, never the database.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from backend.domain.dj import (
    PersonalityDetail,
    PersonalityNotFoundError,
    PersonalityOnAirError,
    StationDj,
)
from backend.services.streaming.dj_life import life_checker
from backend.services.streaming.dj_personalities import PersonalityStore, StationProfiles
from backend.services.streaming.dj_switch import DjSwitch


@dataclass(frozen=True)
class DjDesk:
    """The three places the DJ's state is kept, and whether the server runs a DJ at all."""

    personalities: PersonalityStore
    profiles: StationProfiles
    switch: DjSwitch
    enabled: bool
    """``DJ_VOICE_TRACKS`` and ``DJ_PREP`` are both on."""


def dj_program_folder() -> Path:
    """Where the DJ program, its personalities and its station profiles live."""
    return Path(__file__).resolve().parents[3] / "experiments" / "dj"


def dj_switch(work_dir: Path) -> DjSwitch:
    """The switch, kept beside the voice tracks under ``STREAM_WORK_DIR``."""
    return DjSwitch(work_dir / "dj" / "dj_state.json")


def build_desk(program: Path, work_dir: Path, enabled: bool) -> DjDesk:
    """The desk on the DJ program's files, as the routes use it."""
    return DjDesk(
        personalities=PersonalityStore(
            program / "personas", life_checker(program / "life.py"), lambda: datetime.now(UTC)
        ),
        profiles=StationProfiles(program),
        switch=dj_switch(work_dir),
        enabled=enabled,
    )


def read_station(desk: DjDesk, station_id: UUID) -> StationDj:
    on_air = desk.profiles.persona_of(station_id)
    return StationDj(
        enabled=desk.enabled,
        has_profile=on_air is not None,
        on=on_air is not None and desk.switch.is_on(station_id),
        on_air=on_air,
        personalities=tuple(desk.personalities.summaries(on_air)),
    )


def set_switch(desk: DjDesk, station_id: UUID, on: bool) -> None:
    if desk.profiles.persona_of(station_id) is None:
        raise PersonalityNotFoundError(f"no DJ is set up for station {station_id}")
    desk.switch.set_on(station_id, on)


def put_on_air(desk: DjDesk, station_id: UUID, slug: str) -> None:
    desk.personalities.read(slug)  # it has to be there
    desk.profiles.put_on_air(station_id, slug)


def read_personality(desk: DjDesk, slug: str) -> PersonalityDetail:
    return PersonalityDetail(
        personality=desk.personalities.read(slug),
        life=desk.personalities.read_life(slug),
        on_air=slug in desk.profiles.on_air_anywhere(),
    )


def create_personality(desk: DjDesk, name: str, copy_from: str | None) -> str:
    """Make a personality, blank or a copy of another; its slug."""
    return desk.personalities.create(name, copy_from).slug


def save_personality(desk: DjDesk, slug: str, fields: Mapping[str, object]) -> None:
    desk.personalities.save(slug, fields)


def save_life(desk: DjDesk, slug: str, text: str) -> None:
    desk.personalities.save_life(slug, text)


def delete_personality(desk: DjDesk, slug: str) -> None:
    """Move a personality to the trash, unless some station airs it."""
    if slug in desk.profiles.on_air_anywhere():
        raise PersonalityOnAirError(f"{slug} is on the air; put someone else on first")
    desk.personalities.trash(slug)
