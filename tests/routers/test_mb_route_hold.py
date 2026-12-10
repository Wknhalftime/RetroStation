"""The panel's MusicBrainz search answers 503 naming the time while MusicBrainz's hold is in force
(AUD-R105; phase 4.1 S6; AUD-R090).

``GET /api/v1/matching/mb-artists`` is the only API route that calls MusicBrainz. While a hold
longer than ``mb_clock.HOLD_LIMIT_S`` is in force the client raises ``MusicBrainzHoldError``
without a request, and the route answers 503 with the error's words as its ``detail``, which the
panel shows (``ServerError`` takes a 503's ``detail`` as its message): "MusicBrainz asked us to
wait until 2026-12-09 14:05:00 UTC". Every other MusicBrainz error still answers 503
"unavailable" (the locked ``test_mb_routes_503.py``).

No database: the client is replaced through ``get_mb_client``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI

from backend.dependencies import get_current_token, get_mb_client
from backend.domain.system import MusicBrainzHoldError
from backend.routers.v1 import router as v1_router

MB_ARTISTS = "/api/v1/matching/mb-artists"
UNTIL = datetime(2026, 12, 9, 14, 5, tzinfo=UTC)


class HeldClient:
    live_fetches = 0
    cache_hits = 0

    def __init__(self) -> None:
        self.asked: list[str] = []

    def search_artist(self, name: str) -> list[Any]:
        self.asked.append(name)
        raise MusicBrainzHoldError(UNTIL)


def _app(client: HeldClient) -> FastAPI:
    app = FastAPI()
    app.include_router(v1_router)
    app.dependency_overrides[get_current_token] = lambda: "test-token"

    def mb_client() -> Iterator[HeldClient]:
        yield client

    app.dependency_overrides[get_mb_client] = mb_client
    return app


async def test_a_hold_answers_503_naming_the_time() -> None:
    client = HeldClient()
    transport = httpx.ASGITransport(app=_app(client), raise_app_exceptions=False)

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
        response = await http.get(MB_ARTISTS, params={"query": "Blondie"})

    assert client.asked == ["Blondie"]
    assert response.status_code == 503
    assert response.json() == {
        "detail": "MusicBrainz asked us to wait until 2026-12-09 14:05:00 UTC"
    }
