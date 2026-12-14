"""The MusicBrainz source route over HTTP (AUD-R107, draft 6, "The source choice").

``GET /api/v1/musicbrainz/source`` answers what the Settings page shows: ``{"source",
"configured", "status", "replicated_at"}``. It needs the token (H1). The route calls one service
function, which the ``get_musicbrainz_source_status`` dependency hands it, so these tests never
touch the copy. Saving the choice goes through the existing ``PUT /api/v1/settings/{key}``.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime

import httpx
from fastapi import FastAPI

from backend.dependencies import get_current_token, get_musicbrainz_source_status
from backend.domain.system import MusicBrainzSource
from backend.routers.v1 import router as v1_router
from backend.services.mb_source import SourceState, SourceStatus

SOURCE = "/api/v1/musicbrainz/source"


class _Status:
    def __init__(self, status: SourceStatus) -> None:
        self.status = status
        self.reads = 0

    def __call__(self) -> SourceStatus:
        self.reads += 1
        return self.status


def _app(status: _Status, *, token: bool = True) -> FastAPI:
    app = FastAPI()
    app.include_router(v1_router)
    app.dependency_overrides[get_musicbrainz_source_status] = lambda: status
    if token:
        app.dependency_overrides[get_current_token] = lambda: "test-token"
    return app


async def _get(app: FastAPI) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
        return await http.get(SOURCE)


async def test_an_available_copy_is_json_in_the_pages_shape() -> None:
    status = _Status(
        SourceStatus(
            source=MusicBrainzSource.LOCAL_DB,
            configured=True,
            state=SourceState.AVAILABLE,
            replicated_at=datetime(2026, 12, 13, 3, 0, tzinfo=UTC),
        )
    )
    response = await _get(_app(status))

    assert response.status_code == 200
    assert response.json() == {
        "source": "local_db",
        "configured": True,
        "status": "available",
        "replicated_at": "2026-12-13T03:00:00Z",
    }
    assert status.reads == 1


async def test_an_install_without_a_copy_reads_api_and_not_configured() -> None:
    status = _Status(
        SourceStatus(
            source=MusicBrainzSource.API,
            configured=False,
            state=SourceState.NOT_CONFIGURED,
            replicated_at=None,
        )
    )
    response = await _get(_app(status))

    assert response.status_code == 200
    assert response.json() == {
        "source": "api",
        "configured": False,
        "status": "not_configured",
        "replicated_at": None,
    }


async def test_the_body_carries_no_connection_detail() -> None:
    """Host, user and password stay in .env: the page gets the source and its state only."""
    status = _Status(
        SourceStatus(
            source=MusicBrainzSource.LOCAL_DB,
            configured=True,
            state=SourceState.UNAVAILABLE,
            replicated_at=None,
        )
    )
    response = await _get(_app(status))

    assert set(response.json()) == {"source", "configured", "status", "replicated_at"}
    for detail in ("host", "port", "user", "password", "dbname"):
        assert detail not in response.text


async def test_the_status_read_runs_off_the_event_loop() -> None:
    """The read may wait out a 3 s connect timeout: it runs in a worker thread
    (``asyncio.to_thread``, as /mb-artists does), never on the loop that serves every request."""
    status = _Status(
        SourceStatus(
            source=MusicBrainzSource.LOCAL_DB,
            configured=True,
            state=SourceState.AVAILABLE,
            replicated_at=None,
        )
    )
    read_on: list[int] = []

    def recording_status() -> SourceStatus:
        read_on.append(threading.get_ident())
        return status()

    app = FastAPI()
    app.include_router(v1_router)
    app.dependency_overrides[get_musicbrainz_source_status] = lambda: recording_status
    app.dependency_overrides[get_current_token] = lambda: "test-token"
    loop_thread = threading.get_ident()

    response = await _get(app)

    assert response.status_code == 200
    assert len(read_on) == 1
    assert read_on[0] != loop_thread


async def test_the_route_needs_the_token() -> None:
    status = _Status(
        SourceStatus(
            source=MusicBrainzSource.API,
            configured=False,
            state=SourceState.NOT_CONFIGURED,
            replicated_at=None,
        )
    )
    response = await _get(_app(status, token=False))

    assert response.status_code == 401
    assert status.reads == 0
