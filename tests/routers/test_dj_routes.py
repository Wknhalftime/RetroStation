"""EXPERIMENTAL DJ desk over HTTP: a station's DJ tab and the personalities, under ``/api/v1``.

The desk is built on a temporary folder; every route needs ``X-Airwave-Token``. Errors map as
the liner routes' do: not there 404, name taken or on the air 409, a value refused 422 in
FastAPI's list shape, a disk failure 503.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI

from backend.dependencies import get_current_token, get_dj_desk
from backend.routers.v1 import router as v1_router
from backend.services.streaming.dj_desk import DjDesk
from backend.services.streaming.dj_personalities import PersonalityStore, StationProfiles
from backend.services.streaming.dj_switch import DjSwitch

WZOR = UUID("f9b9082a-7d76-4589-a396-3cdebfc99a63")
NOW = datetime(2026, 12, 6, 14, 30, 5, tzinfo=UTC)
LIFE = "Born: 1975-05-01\n- 2002-09-14 big: Met Kris.\n"


def check_life(text: str) -> None:
    if "Born: " not in text:
        raise ValueError("no 'Born: YYYY-MM-DD' line")


class World:
    def __init__(self, root: Path, *, enabled: bool = True) -> None:
        self.personas = root / "personas"
        self.personas.mkdir()
        ada = {
            "name": "Ada Vance",
            "worldview": "Plain.",
            "loves": ["Heavy music"],
            "tics": ["man"],
        }
        (self.personas / "ada_vance.json").write_text(json.dumps(ada), "utf-8")
        (self.personas / "ada_vance_life.md").write_text(LIFE, "utf-8")
        (self.personas / "bo_rink.json").write_text('{"name": "Bo Rink"}', "utf-8")
        profile = {"call_letters": "WZOR", "station_id": str(WZOR), "persona": "ada_vance"}
        (root / "station_WZOR.json").write_text(json.dumps(profile), "utf-8")
        self.desk = DjDesk(
            PersonalityStore(self.personas, check_life, lambda: NOW),
            StationProfiles(root),
            DjSwitch(root / "state" / "dj_state.json"),
            enabled,
        )

    def app(self, *, token: bool = True) -> FastAPI:
        app = FastAPI()
        app.include_router(v1_router)
        app.dependency_overrides[get_dj_desk] = lambda: self.desk
        if token:
            app.dependency_overrides[get_current_token] = lambda: "test-token"
        return app


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


async def send(
    app: FastAPI, method: str, path: str, body: dict[str, object] | None = None
) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
        return await http.request(method, f"/api/v1{path}", json=body)


def tab(station_id: UUID = WZOR) -> str:
    return f"/stations/{station_id}/dj"


async def test_a_station_tab_says_who_is_on_air_and_lists_everyone(world: World) -> None:
    reply = await send(world.app(), "GET", tab())
    assert reply.status_code == 200
    page = reply.json()
    assert (page["enabled"], page["has_profile"], page["on"], page["on_air"]) == (
        True,
        True,
        True,
        "ada_vance",
    )
    ada, bo = page["personalities"]
    assert ada == {
        "slug": "ada_vance",
        "name": "Ada Vance",
        "worldview": "Plain.",
        "loves": ["Heavy music"],
        "cannot_stand": "",
        "has_life": True,
        "life_entries": 1,
        "on_air": True,
    }
    assert (bo["slug"], bo["on_air"], bo["has_life"]) == ("bo_rink", False, False)


async def test_a_station_with_no_dj_set_up_is_a_page_not_an_error(world: World) -> None:
    reply = await send(world.app(), "GET", tab(UUID(int=1)))
    assert reply.status_code == 200
    assert (reply.json()["has_profile"], reply.json()["on"]) == (False, False)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", tab(), None),
        ("PUT", f"{tab()}/switch", {"on": False}),
        ("PUT", f"{tab()}/on-air", {"personality": "bo_rink"}),
        ("GET", "/dj/personalities/ada_vance", None),
        ("POST", "/dj/personalities", {"name": "New"}),
        ("PUT", "/dj/personalities/ada_vance", {"worldview": "x"}),
        ("PUT", "/dj/personalities/ada_vance/life", {"text": LIFE}),
        ("DELETE", "/dj/personalities/bo_rink", None),
    ],
)
async def test_every_route_needs_the_token(
    world: World, method: str, path: str, body: dict[str, object] | None
) -> None:
    assert (await send(world.app(token=False), method, path, body)).status_code == 401


async def test_the_dj_is_switched_off_and_on_for_a_station(world: World) -> None:
    app = world.app()
    assert (await send(app, "PUT", f"{tab()}/switch", {"on": False})).status_code == 204
    assert (await send(app, "GET", tab())).json()["on"] is False
    assert (await send(app, "PUT", f"{tab()}/switch", {"on": True})).status_code == 204
    assert (await send(app, "GET", tab())).json()["on"] is True
    assert (await send(app, "PUT", f"{tab(UUID(int=1))}/switch", {"on": False})).status_code == 404


async def test_someone_else_goes_on_air_unless_they_are_not_there(world: World) -> None:
    app = world.app()
    assert (
        await send(app, "PUT", f"{tab()}/on-air", {"personality": "bo_rink"})
    ).status_code == 204
    assert (await send(app, "GET", tab())).json()["on_air"] == "bo_rink"
    assert (await send(app, "PUT", f"{tab()}/on-air", {"personality": "ghost"})).status_code == 404


async def test_a_personality_is_read_whole_with_its_life(world: World) -> None:
    reply = await send(world.app(), "GET", "/dj/personalities/ada_vance")
    body = reply.json()
    assert (body["slug"], body["name"], body["life"], body["on_air"]) == (
        "ada_vance",
        "Ada Vance",
        LIFE,
        True,
    )
    assert body["tics"] == ["man"] and body["values"] == [] and body["cannot_stand"] == ""
    assert (await send(world.app(), "GET", "/dj/personalities/ghost")).status_code == 404


async def test_a_personality_is_made_from_a_name_or_copied(world: World) -> None:
    app = world.app()
    made = await send(app, "POST", "/dj/personalities", {"name": "Cy Dunn"})
    assert (made.status_code, made.json()) == (201, {"slug": "cy_dunn"})
    copy = await send(
        app, "POST", "/dj/personalities", {"name": "Ada Two", "copy_from": "ada_vance"}
    )
    assert copy.status_code == 201
    two = (await send(app, "GET", "/dj/personalities/ada_two")).json()
    assert (two["worldview"], two["life"]) == ("Plain.", LIFE)


async def test_a_name_taken_is_409_a_blank_one_422_and_a_copy_of_nobody_404(world: World) -> None:
    app = world.app()
    assert (await send(app, "POST", "/dj/personalities", {"name": "Ada Vance"})).status_code == 409
    blank = await send(app, "POST", "/dj/personalities", {"name": "  "})
    assert blank.status_code == 422
    assert blank.json()["detail"][0]["loc"] == ["body", "name"]
    ghost = await send(app, "POST", "/dj/personalities", {"name": "X Y", "copy_from": "ghost"})
    assert ghost.status_code == 404


async def test_fields_are_saved_and_the_ones_not_sent_stay(world: World) -> None:
    app = world.app()
    fields = {"worldview": "New idea.", "never_says": ["epic", "awesome"]}
    assert (await send(app, "PUT", "/dj/personalities/ada_vance", fields)).status_code == 204
    saved = (await send(app, "GET", "/dj/personalities/ada_vance")).json()
    assert (saved["worldview"], saved["never_says"], saved["tics"]) == (
        "New idea.",
        ["epic", "awesome"],
        ["man"],
    )


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"name": " "}, "name"),
        ({"tics": "man"}, "tics"),
        ({"worldview": "x" * 2001}, "worldview"),
        ({"nonsense": "x"}, "nonsense"),
    ],
)
async def test_a_value_refused_is_422_naming_its_field(
    world: World, body: dict[str, object], field: str
) -> None:
    reply = await send(world.app(), "PUT", "/dj/personalities/ada_vance", body)
    assert reply.status_code == 422
    assert reply.json()["detail"][0]["loc"] == ["body", field]


async def test_a_life_is_saved_when_it_reads_and_refused_with_the_reason_when_not(
    world: World,
) -> None:
    app = world.app()
    good = "Born: 1980-01-02\n- 2001-01-01: Started.\n"
    assert (
        await send(app, "PUT", "/dj/personalities/bo_rink/life", {"text": good})
    ).status_code == 204
    assert (await send(app, "GET", "/dj/personalities/bo_rink")).json()["life"] == good
    bad = await send(app, "PUT", "/dj/personalities/bo_rink/life", {"text": "- 2001-01-01: x"})
    assert bad.status_code == 422
    assert bad.json()["detail"][0]["loc"] == ["body", "life"]
    assert "Born" in bad.json()["detail"][0]["msg"]


async def test_the_one_on_air_cannot_go_to_the_trash_but_the_others_can(world: World) -> None:
    app = world.app()
    assert (await send(app, "DELETE", "/dj/personalities/ada_vance")).status_code == 409
    assert (await send(app, "DELETE", "/dj/personalities/bo_rink")).status_code == 204
    assert (await send(app, "GET", "/dj/personalities/bo_rink")).status_code == 404
    assert (world.personas / "_trash").is_dir()
    assert (await send(app, "DELETE", "/dj/personalities/bo_rink")).status_code == 404


async def test_a_disk_that_will_not_write_is_a_503(world: World) -> None:
    world.personas.rename(world.personas.with_name("gone"))  # nowhere to write into
    reply = await send(world.app(), "POST", "/dj/personalities", {"name": "Cy Dunn"})
    assert reply.status_code == 503
