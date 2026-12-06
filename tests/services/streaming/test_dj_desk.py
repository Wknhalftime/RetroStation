"""EXPERIMENTAL DJ desk: what a station's DJ tab reads and changes."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from backend.domain.dj import PersonalityNotFoundError, PersonalityOnAirError
from backend.services.streaming import dj_desk
from backend.services.streaming.dj_desk import DjDesk
from backend.services.streaming.dj_personalities import PersonalityStore, StationProfiles
from backend.services.streaming.dj_switch import DjSwitch

WZOR = UUID("f9b9082a-7d76-4589-a396-3cdebfc99a63")
NOW = datetime(2026, 12, 6, 14, 30, 5, tzinfo=UTC)


def person(name: str) -> str:
    return json.dumps({"name": name, "worldview": f"{name} sees it plainly."})


def make_desk(tmp_path: Path, *, enabled: bool = True) -> DjDesk:
    personas = tmp_path / "personas"
    personas.mkdir()
    for slug, name in (("ada_vance", "Ada Vance"), ("bo_rink", "Bo Rink")):
        (personas / f"{slug}.json").write_text(person(name), "utf-8")
    profile = {"call_letters": "WZOR", "station_id": str(WZOR), "persona": "ada_vance"}
    (tmp_path / "station_WZOR.json").write_text(json.dumps(profile), "utf-8")
    return DjDesk(
        personalities=PersonalityStore(personas, lambda text: None, lambda: NOW),
        profiles=StationProfiles(tmp_path),
        switch=DjSwitch(tmp_path / "state" / "dj_state.json"),
        enabled=enabled,
    )


def test_a_station_tab_lists_who_is_on_air_and_whether_the_dj_is_on(tmp_path: Path) -> None:
    status = dj_desk.read_station(make_desk(tmp_path), WZOR)
    assert (status.enabled, status.has_profile, status.on, status.on_air) == (
        True,
        True,
        True,
        "ada_vance",
    )
    assert [(p.slug, p.on_air) for p in status.personalities] == [
        ("ada_vance", True),
        ("bo_rink", False),
    ]


def test_a_station_with_no_dj_set_up_says_so_and_lists_the_personalities_anyway(
    tmp_path: Path,
) -> None:
    status = dj_desk.read_station(make_desk(tmp_path), UUID(int=1))
    assert (status.has_profile, status.on_air, status.on) == (False, None, False)
    assert len(status.personalities) == 2


def test_a_server_without_the_dj_switched_on_says_it_is_not_enabled(tmp_path: Path) -> None:
    assert dj_desk.read_station(make_desk(tmp_path, enabled=False), WZOR).enabled is False


def test_the_switch_is_turned_for_a_station_with_a_dj(tmp_path: Path) -> None:
    desk = make_desk(tmp_path)
    dj_desk.set_switch(desk, WZOR, False)
    assert dj_desk.read_station(desk, WZOR).on is False
    with pytest.raises(PersonalityNotFoundError):
        dj_desk.set_switch(desk, UUID(int=1), False)


def test_another_personality_can_go_on_air_and_one_that_is_not_there_cannot(
    tmp_path: Path,
) -> None:
    desk = make_desk(tmp_path)
    dj_desk.put_on_air(desk, WZOR, "bo_rink")
    assert dj_desk.read_station(desk, WZOR).on_air == "bo_rink"
    with pytest.raises(PersonalityNotFoundError):
        dj_desk.put_on_air(desk, WZOR, "ghost")
    assert dj_desk.read_station(desk, WZOR).on_air == "bo_rink"


def test_whoever_is_on_air_cannot_be_deleted_but_the_others_can(tmp_path: Path) -> None:
    desk = make_desk(tmp_path)
    with pytest.raises(PersonalityOnAirError):
        dj_desk.delete_personality(desk, "ada_vance")
    dj_desk.delete_personality(desk, "bo_rink")
    assert [p.slug for p in dj_desk.read_station(desk, WZOR).personalities] == ["ada_vance"]


def test_a_personality_is_read_with_its_life_and_whether_it_is_on_air(tmp_path: Path) -> None:
    desk = make_desk(tmp_path)
    detail = dj_desk.read_personality(desk, "ada_vance")
    assert (detail.personality.name, detail.life, detail.on_air) == ("Ada Vance", "", True)
    assert dj_desk.read_personality(desk, "bo_rink").on_air is False
