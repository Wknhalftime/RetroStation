"""Acceptance tests: the cache fill reads the local search service first, when chosen (AUD-R108),
on PostgreSQL through ``cache_fill_rig``.

Lance, 2026-12-14: "Ok go ahead and set up a local db search option but allow the old APi code to
stay. If there is a pythonic way to do that please do it". Design:
docs/superpowers/specs/2026-12-14-mb-local-search-design.md (draft 1).

Each batch reads the choice on its own connection: ``MB_LOCAL_SEARCH_URL`` from its settings,
and the copy's ``musicbrainz_search_source`` row. So the run-7 driver (in process), staging's
worker and the dev worker all reach it, with no Huey hook or scope.

- **No URL, no row, or the API chosen:** today's code path. One ``MusicBrainzApiClient`` is built
  with no endpoint, and every request goes to musicbrainz.org.
- **Local chosen:**
  - a second client is built through the same module-level name, with the local endpoint;
  - the payoff's name searches go to the local service, and the alias step to the website;
  - answers land under the fill's own keys, and a local empty answer is kept 7 days;
  - each row's ``source`` says which service answered it: "local" or "musicbrainz.org" (ask 7,
    Lance: "Add a source column");
  - a local service that is down fails the batch with a clear error. There's no pause, no
    cut-off, no next batch and no website name search.

The rig's ``MbServer`` stands in for each service; a client goes to the local one when it is built
with an unpaced endpoint.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row
from structlog.testing import capture_logs

from backend.config import get_settings
from backend.domain.system import LocalSearchUnavailableError
from backend.services.mb_client import MusicBrainzApiClient
from backend.services.mb_endpoint import MbEndpoint, local_endpoint
from backend.tasks import cache_fill_tasks
from tests.integration.cache_fill_rig import (
    Conn,
    Fill,
    MbServer,
    cache_keys,
    catalog_artist,
    key,
    library_file,
    line,
    log_name,
)

pytestmark = pytest.mark.integration

LOCAL = "http://127.0.0.1:5000/ws/2"
FILL_TTL_DAYS = 3650
BOSTON = "a3b2c1d0-0000-4000-8000-000000000040"
HIT = "b1a9c0e9-d987-4042-ae91-78d6a3267d69"


class TwoServices:
    """The rig with two stand-ins: the website (the rig's own server) and the local service.
    Every client the fill builds is noted with the endpoint it was given (None: none given)."""

    def __init__(self, fill: Fill, monkeypatch: pytest.MonkeyPatch) -> None:
        self.website = fill.server
        self.local = MbServer(fill.server.observer)
        self.built: list[MbEndpoint | None] = []
        monkeypatch.setattr(cache_fill_tasks, "MusicBrainzApiClient", self._client)

    def _client(self, cache_repo: Any, *args: Any, **kwargs: Any) -> MusicBrainzApiClient:
        endpoint: MbEndpoint | None = kwargs.get("endpoint")
        self.built.append(endpoint)
        ttl_days = kwargs.get("ttl_days", args[0] if args else 30)
        if endpoint is not None and not endpoint.paced:
            return MusicBrainzApiClient(
                cache_repo,
                ttl_days=ttl_days,
                transport=httpx.MockTransport(self.local),
                endpoint=endpoint,
            )
        return MusicBrainzApiClient(
            cache_repo,
            ttl_days=ttl_days,
            transport=httpx.MockTransport(self.website),
            wait_turn=lambda: None,
        )


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, row_factory=dict_row) as connection:
        yield connection


@pytest.fixture
def fill(conn: Conn, migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Fill]:
    rig = Fill(conn, migrated_db, monkeypatch)
    yield rig
    rig.close()


@pytest.fixture
def services(fill: Fill, monkeypatch: pytest.MonkeyPatch) -> TwoServices:
    return TwoServices(fill, monkeypatch)


@pytest.fixture
def search_url(monkeypatch: pytest.MonkeyPatch, fill: Fill) -> Iterator[None]:
    """This machine has a local search service (``MB_LOCAL_SEARCH_URL``)."""
    monkeypatch.setenv("MB_LOCAL_SEARCH_URL", LOCAL)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def no_search_url(monkeypatch: pytest.MonkeyPatch, fill: Fill) -> Iterator[None]:
    """Every other install: an empty value overrides whatever a .env holds."""
    monkeypatch.setenv("MB_LOCAL_SEARCH_URL", "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def choose(conn: Conn, value: str) -> None:
    """The copy's stored choice, written as the settings route would store it."""
    conn.execute(
        """INSERT INTO user_settings (key, value) VALUES ('musicbrainz_search_source', %s)
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""",
        (value,),
    )
    conn.commit()


def payoffs(conn: Conn) -> None:
    """Two payoff pairs, ALPHA's "Song 1" the most played, and an artist for the alias step."""
    for original, title, plays in (("ALPHA", "Song 1", 10), ("BRAVO", "Song 2", 5)):
        name = log_name(conn, original)
        line(conn, name, title, plays=plays)
        library_file(conn, title, mbids=[str(uuid4())])
    catalog_artist(conn, "Boston", BOSTON)
    conn.commit()


def found(title: str) -> dict[str, Any]:
    return {
        "count": 1,
        "recordings": [
            {
                "id": HIT,
                "score": 100,
                "title": title,
                "artist-credit": [{"name": "Alpha", "artist": {"id": BOSTON, "name": "Alpha"}}],
            }
        ],
    }


def sources(conn: Conn) -> dict[str, str]:
    """Each cache row's source: the service that answered it (ask 7)."""
    rows = conn.execute("SELECT cache_key, source FROM mb_cache").fetchall()
    return {row["cache_key"]: row["source"] for row in rows}


def lifetime(conn: Conn, cache_key: str) -> timedelta:
    row = conn.execute(
        "SELECT expires_at - cached_at AS kept FROM mb_cache WHERE cache_key = %s", (cache_key,)
    ).fetchone()
    assert row is not None, cache_key
    kept: timedelta = row["kept"]
    return kept


# --- Local chosen --------------------------------------------------------------------------------


@pytest.mark.usefixtures("search_url")
def test_with_local_chosen_the_name_searches_go_local_and_the_alias_step_to_the_website(
    conn: Conn, fill: Fill, services: TwoServices
) -> None:
    payoffs(conn)
    choose(conn, "local_db")

    fill.run()

    assert [a.title for a in services.local.asked("name_title")] == ["Song 1", "Song 2"]
    assert services.local.asked("aliases") == []
    assert services.website.asked("name_title") == []
    assert len(services.website.asked("aliases")) == 1


@pytest.mark.usefixtures("search_url")
def test_each_batch_builds_todays_client_and_a_local_one_beside_it(
    conn: Conn, fill: Fill, services: TwoServices
) -> None:
    payoffs(conn)
    choose(conn, "local_db")

    fill.run()

    assert services.built == [None, local_endpoint(LOCAL)]


@pytest.mark.usefixtures("search_url")
def test_local_answers_land_under_the_fills_own_keys(
    conn: Conn, fill: Fill, services: TwoServices
) -> None:
    payoffs(conn)
    choose(conn, "local_db")
    services.local.found["Song 1"] = found("Song 1")

    fill.run()

    assert cache_keys(conn, "recording-name-title:") == {
        key("ALPHA", "Song 1"),
        key("BRAVO", "Song 2"),
    }
    entry = conn.execute(
        "SELECT entity_type, response_data FROM mb_cache WHERE cache_key = %s",
        (key("ALPHA", "Song 1"),),
    ).fetchone()
    assert entry is not None
    assert entry["entity_type"] == "recording-name-title"
    assert entry["response_data"]["count"] == 1
    assert [hit["id"] for hit in entry["response_data"]["recordings"]] == [HIT]


@pytest.mark.usefixtures("search_url")
def test_a_local_empty_answer_is_kept_7_days_and_a_found_one_the_fills_ttl(
    conn: Conn, fill: Fill, services: TwoServices
) -> None:
    payoffs(conn)
    choose(conn, "local_db")
    services.local.found["Song 1"] = found("Song 1")  # "Song 2" is answered empty

    fill.run()

    assert lifetime(conn, key("ALPHA", "Song 1")) == timedelta(days=FILL_TTL_DAYS)
    assert lifetime(conn, key("BRAVO", "Song 2")) == timedelta(days=7)


@pytest.mark.usefixtures("search_url")
def test_each_row_says_which_service_answered_it(
    conn: Conn, fill: Fill, services: TwoServices
) -> None:
    """Ask 7, Lance: "Add a source column". A local answer's row, found or empty, says "local";
    the alias step's rows, from the website, say "musicbrainz.org"."""
    payoffs(conn)
    choose(conn, "local_db")
    services.local.found["Song 1"] = found("Song 1")  # "Song 2" is answered empty

    fill.run()

    rows = sources(conn)
    assert rows[key("ALPHA", "Song 1")] == "local"
    assert rows[key("BRAVO", "Song 2")] == "local"
    website = {s for k, s in rows.items() if not k.startswith("recording-name-title:")}
    assert website == {"musicbrainz.org"}


@pytest.mark.usefixtures("search_url")
def test_each_batch_logs_where_its_searches_go(
    conn: Conn, fill: Fill, services: TwoServices
) -> None:
    payoffs(conn)
    choose(conn, "local_db")

    with capture_logs() as logs:
        fill.run()

    [logged] = [e for e in logs if e["event"] == "mb_cache_fill_search_source"]
    assert logged["source"] == "local_db"
    assert logged["url"] == LOCAL


# --- A local service that is down: the run stops ------------------------------------------------


@pytest.mark.usefixtures("search_url")
@pytest.mark.parametrize("outcome", ["connect", "timeout", "503"])
def test_a_local_outage_stops_the_run_with_a_clear_error_and_no_website_search(
    conn: Conn, fill: Fill, services: TwoServices, outcome: str
) -> None:
    payoffs(conn)
    choose(conn, "local_db")
    services.local.down = outcome

    with pytest.raises(LocalSearchUnavailableError, match="127.0.0.1:5000"):
        fill.run()

    assert len(services.local.requests) == 1  # one try, then the stop: no cut-off of five
    assert services.website.asked("name_title") == []
    assert services.local.pauses == [] and services.website.pauses == []
    assert fill.last()["status"] == "failed"
    assert fill.batches_waiting() == []


@pytest.mark.usefixtures("search_url")
def test_calls_made_before_a_local_outage_stay(
    conn: Conn, fill: Fill, services: TwoServices
) -> None:
    payoffs(conn)
    choose(conn, "local_db")
    services.local.script = [None, "connect"]

    with pytest.raises(LocalSearchUnavailableError):
        fill.run()

    assert cache_keys(conn, "recording-name-title:") == {key("ALPHA", "Song 1")}


# --- The website, as today ----------------------------------------------------------------------


@pytest.mark.usefixtures("search_url")
def test_with_no_row_the_fill_stays_on_the_website(
    conn: Conn, fill: Fill, services: TwoServices
) -> None:
    """The search choice defaults to the API: nothing goes local until Lance chooses it, after
    parity."""
    payoffs(conn)

    fill.run()

    assert services.local.requests == []
    assert [a.title for a in services.website.asked("name_title")] == ["Song 1", "Song 2"]
    assert services.built == [None]
    assert set(sources(conn).values()) == {"musicbrainz.org"}


@pytest.mark.usefixtures("search_url")
def test_with_the_api_chosen_the_fill_stays_on_the_website(
    conn: Conn, fill: Fill, services: TwoServices
) -> None:
    payoffs(conn)
    choose(conn, "api")

    fill.run()

    assert services.local.requests == []
    assert services.built == [None]


@pytest.mark.usefixtures("no_search_url")
def test_without_the_search_url_a_stored_local_choice_is_ignored(
    conn: Conn, fill: Fill, services: TwoServices
) -> None:
    """A row copied from another install can't switch a machine with no local service."""
    payoffs(conn)
    choose(conn, "local_db")

    fill.run()

    assert services.local.requests == []
    assert services.built == [None]


@pytest.mark.usefixtures("search_url")
def test_the_lookup_choice_moves_no_search(conn: Conn, fill: Fill, services: TwoServices) -> None:
    """R107's ``musicbrainz_source`` row (lookups by MBID) doesn't switch the fill's searches."""
    payoffs(conn)
    conn.execute("INSERT INTO user_settings (key, value) VALUES ('musicbrainz_source', 'local_db')")
    conn.commit()

    fill.run()

    assert services.local.requests == []
