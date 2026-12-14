"""Acceptance tests: MirrorFirstClient, lookups from the local MusicBrainz copy first (AUD-R107).

Lance, 2026-12-13: "I don't want to replace my API for MusicBrainz but I have a local copy of
the database via docker that you can use for fast responses". Design:
docs/superpowers/specs/2026-12-13-mb-mirror-first-lookup-design.md (draft 3).

The client answers MBID lookups from the mirror and hands everything else to the API client,
which it wraps unchanged:

- a local miss is never an answer: the API decides "unknown" (D1);
- name searches never touch the mirror (D2);
- malformed MBIDs go to the API exactly as today, so its errors and logs are unchanged;
- a mirror error of either kind marks the mirror down for the client's life, logs once, and
  the API answers; a refused connect does the same at INFO;
- the mirror is opened on the first lookup, never for a search-only client;
- ``mirror_hits`` counts mirror answers; ``live_fetches`` and ``cache_hits`` are the API
  client's own.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from structlog.testing import capture_logs

from backend.domain.system import (
    MirrorSchemaError,
    MirrorUnavailableError,
    MusicBrainzMirrorError,
)
from backend.services.mb_mirror_first import MirrorFirstClient
from tests.fakes.mb_client import FakeMbClient
from tests.fakes.mb_mirror import FakeMirrorReader

A = "00000000-0000-4000-8000-00000000000a"
B = "00000000-0000-4000-8000-00000000000b"
C = "00000000-0000-4000-8000-00000000000c"
OLD = "00000000-0000-4000-8000-0000000000d0"
MALFORMED = "not-a-uuid"


def _artist(mbid: str, name: str) -> dict[str, Any]:
    return {"id": mbid, "name": name, "sort-name": name}


def _recording(mbid: str, title: str) -> dict[str, Any]:
    return {"id": mbid, "title": title, "artist-credit": [], "relations": []}


def _release(mbid: str, title: str) -> dict[str, Any]:
    return {"id": mbid, "title": title, "artist-credit": [], "media": []}


class _Opener:
    """The client's ``open_reader``: counts opens, hands back *reader* or raises *error*."""

    def __init__(
        self, reader: FakeMirrorReader | None = None, error: Exception | None = None
    ) -> None:
        self.reader = reader if reader is not None else FakeMirrorReader()
        self.error = error
        self.opens = 0

    def __call__(self) -> FakeMirrorReader:
        self.opens += 1
        if self.error is not None:
            raise self.error
        return self.reader


def _client(
    reader: FakeMirrorReader | None = None,
    api: FakeMbClient | None = None,
    opener: _Opener | None = None,
) -> tuple[MirrorFirstClient, FakeMirrorReader, FakeMbClient, _Opener]:
    opener = opener if opener is not None else _Opener(reader)
    api = api if api is not None else FakeMbClient()
    return MirrorFirstClient(api, opener), opener.reader, api, opener


# --- Direct lookups --------------------------------------------------------------------------


def test_a_mirror_hit_answers_without_the_api() -> None:
    reader = FakeMirrorReader(artists={A: _artist(A, "Local")})
    client, _, api, _ = _client(reader, FakeMbClient(artists={A: _artist(A, "Remote")}))

    assert client.lookup_artist(A) == _artist(A, "Local")
    assert api.calls == []
    assert client.mirror_hits == 1


@pytest.mark.parametrize(
    ("method", "reader_kw", "api_kw", "make"),
    [
        ("lookup_artist", "artists", "artists", _artist),
        ("lookup_recording", "recordings", "recordings", _recording),
        ("lookup_release", "releases", "releases", _release),
        ("lookup_release_for_links", "releases", "releases", _release),
    ],
)
def test_each_direct_lookup_reads_the_mirror_first(
    method: str, reader_kw: str, api_kw: str, make: Callable[[str, str], dict[str, Any]]
) -> None:
    reader = FakeMirrorReader(**{reader_kw: {A: make(A, "Local")}})
    client, _, api, _ = _client(reader, FakeMbClient(**{api_kw: {A: make(A, "Remote")}}))

    assert getattr(client, method)(A) == make(A, "Local")
    assert api.calls == []


@pytest.mark.parametrize(
    ("method", "api_kw", "make"),
    [
        ("lookup_artist", "artists", _artist),
        ("lookup_recording", "recordings", _recording),
        ("lookup_release", "releases", _release),
        ("lookup_release_for_links", "releases", _release),
    ],
)
def test_a_local_miss_goes_to_the_api(
    method: str, api_kw: str, make: Callable[[str, str], dict[str, Any]]
) -> None:
    """D1: the mirror may be older than the entity; only the API decides "unknown"."""
    client, _, api, _ = _client(FakeMirrorReader(), FakeMbClient(**{api_kw: {A: make(A, "New")}}))

    assert getattr(client, method)(A) == make(A, "New")
    assert api.calls == [f"{method}:{A}"]
    assert client.mirror_hits == 0


@pytest.mark.parametrize(
    "method", ["lookup_artist", "lookup_recording", "lookup_release", "lookup_release_for_links"]
)
def test_unknown_to_both_is_the_apis_none(method: str) -> None:
    client, _, api, _ = _client(FakeMirrorReader(), FakeMbClient())

    assert getattr(client, method)(A) is None
    assert api.calls == [f"{method}:{A}"]


def test_a_merged_mbid_returns_the_survivor_from_the_mirror() -> None:
    """The API follows a merge's 301 to the survivor; the mirror follows its gid redirect."""
    reader = FakeMirrorReader(recordings={A: _recording(A, "Survivor")}, merged={OLD: A})
    client, _, api, _ = _client(reader)

    survivor = client.lookup_recording(OLD)

    assert survivor is not None
    assert survivor["id"] == A
    assert api.calls == []


@pytest.mark.parametrize(
    "method", ["lookup_artist", "lookup_recording", "lookup_release", "lookup_release_for_links"]
)
def test_a_malformed_mbid_goes_to_the_api_unread(method: str) -> None:
    """Today's 400 and its handling stay the API client's: the mirror is not asked."""
    api = FakeMbClient(bad_request_mbids={MALFORMED})
    client, reader, _, opener = _client(FakeMirrorReader(), api)

    with pytest.raises(Exception) as raised:
        getattr(client, method)(MALFORMED)

    assert type(raised.value).__name__ == "HTTPStatusError"
    assert reader.calls == []
    assert opener.opens == 0


# --- lookup_recordings -----------------------------------------------------------------------


def test_lookup_recordings_takes_hits_locally_and_asks_the_api_for_misses() -> None:
    reader = FakeMirrorReader(recordings={A: _recording(A, "Local")})
    api = FakeMbClient(recordings={B: _recording(B, "Remote")})
    client, _, _, _ = _client(reader, api)

    result = client.lookup_recordings([A, B, C, A])

    assert result == {A: _recording(A, "Local"), B: _recording(B, "Remote"), C: None}
    assert api.calls == [f"lookup_recordings:{B},{C}"]
    assert client.mirror_hits == 1


def test_lookup_recordings_reports_each_distinct_mbid_once() -> None:
    reader = FakeMirrorReader(recordings={A: _recording(A, "Local")})
    client, _, _, _ = _client(reader, FakeMbClient(recordings={B: _recording(B, "Remote")}))
    seen: list[tuple[int, int, str]] = []

    client.lookup_recordings([A, B, C, A], on_progress=lambda i, n, m: seen.append((i, n, m)))

    assert sorted(m for _, _, m in seen) == sorted([A, B, C])
    assert [i for i, _, _ in seen] == [1, 2, 3]
    assert {n for _, n, _ in seen} == {3}


# --- By-MBID batches -------------------------------------------------------------------------


def test_recordings_by_mbids_merges_local_hits_with_the_apis_answer_for_misses() -> None:
    reader = FakeMirrorReader(search_recordings={A: {"id": A, "title": "Local"}})
    api = FakeMbClient(recordings={B: {"id": B, "title": "Remote"}})
    client, _, _, _ = _client(reader, api)

    found = client.search_recordings_by_mbids([A, B, C])

    assert found == {A: {"id": A, "title": "Local"}, B: {"id": B, "title": "Remote"}}
    assert api.calls == [f"search_recordings_by_mbids:{B},{C}"]
    assert client.mirror_hits == 1


def test_a_batch_with_every_mbid_local_sends_nothing_to_the_api() -> None:
    reader = FakeMirrorReader(artists={A: _artist(A, "a"), B: _artist(B, "b")})
    client, _, api, _ = _client(reader)

    assert set(client.search_artists_by_mbids([A, B])) == {A, B}
    assert api.calls == []
    assert client.mirror_hits == 2


def test_a_merged_mbid_is_left_out_of_a_batch_by_the_mirror() -> None:
    """As the search index does today; the caller's direct-lookup fallback is unchanged."""
    reader = FakeMirrorReader(artists={A: _artist(A, "Survivor")}, merged={OLD: A})
    client, _, api, _ = _client(reader)

    found = client.search_artists_by_mbids([OLD])

    assert OLD not in found
    assert api.calls == [f"search_artists_by_mbids:{OLD}"]


def test_artists_by_mbids_reports_each_distinct_mbid_once() -> None:
    reader = FakeMirrorReader(artists={A: _artist(A, "a")})
    client, _, _, _ = _client(reader, FakeMbClient(artists={B: _artist(B, "b")}))
    seen: list[tuple[int, int, str]] = []

    client.search_artists_by_mbids([A, B, A], on_progress=lambda i, n, m: seen.append((i, n, m)))

    assert sorted(m for _, _, m in seen) == sorted([A, B])
    assert [i for i, _, _ in seen] == [1, 2]
    assert {n for _, n, _ in seen} == {2}


def test_aliases_by_mbids_reads_the_mirror_first() -> None:
    alias = {
        "name": "Metallica",
        "sort-name": "Metallica",
        "type": None,
        "locale": None,
        "primary": None,
    }
    reader = FakeMirrorReader(aliases={A: [alias]})
    client, _, api, _ = _client(reader, FakeMbClient(aliases={B: []}))

    assert client.search_artist_aliases_by_mbids([A, B]) == {A: [alias], B: []}
    assert api.calls == [f"search_artist_aliases_by_mbids:{B}"]


def test_malformed_mbids_in_a_batch_go_to_the_api_unread() -> None:
    reader = FakeMirrorReader(artists={A: _artist(A, "a")})
    client, _, api, _ = _client(reader)

    client.search_artists_by_mbids([A, MALFORMED])

    assert f"artists_by_mbids:{A}" in reader.calls
    assert all(MALFORMED not in call for call in reader.calls)
    assert api.calls == [f"search_artists_by_mbids:{MALFORMED}"]


# --- Searches stay on the API (D2) -----------------------------------------------------------


def test_name_searches_never_open_the_mirror() -> None:
    client, _, api, opener = _client(FakeMirrorReader(artists={A: _artist(A, "Local")}))

    client.search_artist("Metallica")
    client.search_recording(A, "Enter Sandman")
    client.search_recordings_by_name_title(["metallica"], "Enter Sandman")

    assert opener.opens == 0
    assert len(api.calls) == 3


# --- Opening, failure and fallback -----------------------------------------------------------


def test_the_mirror_opens_once_on_the_first_lookup() -> None:
    reader = FakeMirrorReader(artists={A: _artist(A, "a"), B: _artist(B, "b")})
    client, _, _, opener = _client(reader)
    assert opener.opens == 0

    client.lookup_artist(A)
    client.lookup_artist(B)

    assert opener.opens == 1


def test_the_first_open_logs_the_mirrors_age() -> None:
    replicated = datetime(2026, 12, 13, 3, 0, tzinfo=UTC)
    reader = FakeMirrorReader(artists={A: _artist(A, "a")}, replicated_at=replicated)
    client, _, _, _ = _client(reader)

    with capture_logs() as logs:
        client.lookup_artist(A)

    opened = [e for e in logs if e["event"] == "mb_mirror_open"]
    assert len(opened) == 1
    assert opened[0]["replicated_at"] == replicated.isoformat()


def test_a_refused_connect_falls_back_to_the_api_and_logs_at_info() -> None:
    opener = _Opener(error=MirrorUnavailableError("connection refused"))
    client, _, api, _ = _client(api=FakeMbClient(artists={A: _artist(A, "Remote")}), opener=opener)

    with capture_logs() as logs:
        first = client.lookup_artist(A)
        client.lookup_artist(A)

    assert first == _artist(A, "Remote")
    assert opener.opens == 1  # marked down: not retried for the client's life
    unavailable = [e for e in logs if e["event"] == "mb_mirror_unavailable"]
    assert len(unavailable) == 1
    assert unavailable[0]["log_level"] == "info"
    assert api.calls == [f"lookup_artist:{A}", f"lookup_artist:{A}"]


@pytest.mark.parametrize(
    "error", [MirrorUnavailableError("server closed"), MirrorSchemaError("column gone")]
)
def test_a_mirror_error_mid_run_falls_back_for_good_and_warns_once(
    error: MusicBrainzMirrorError,
) -> None:
    reader = FakeMirrorReader(artists={A: _artist(A, "Local")})
    client, _, api, _ = _client(reader, FakeMbClient(artists={B: _artist(B, "Remote")}))
    assert client.lookup_artist(A) == _artist(A, "Local")

    reader.fail_with = error
    with capture_logs() as logs:
        assert client.lookup_artist(B) == _artist(B, "Remote")
        client.lookup_artist(B)
    reader.fail_with = None
    client.lookup_artist(A)  # down for good: the healed mirror is not asked again

    failed = [e for e in logs if e["event"] == "mb_mirror_failed"]
    assert len(failed) == 1
    assert failed[0]["log_level"] == "warning"
    assert failed[0]["kind"] == type(error).__name__
    assert reader.calls.count(f"artist:{B}") == 1
    assert api.calls == [f"lookup_artist:{B}", f"lookup_artist:{B}", f"lookup_artist:{A}"]


def test_a_mirror_error_in_a_batch_sends_the_whole_batch_to_the_api() -> None:
    reader = FakeMirrorReader(fail_with=MirrorSchemaError("relation gone"))
    client, _, api, _ = _client(reader, FakeMbClient(artists={A: _artist(A, "a")}))

    assert client.search_artists_by_mbids([A, B]) == {A: _artist(A, "a")}
    assert api.calls == [f"search_artists_by_mbids:{A},{B}"]


def test_any_other_error_is_not_swallowed() -> None:
    """Only the mirror family falls back: a bug in our own code still surfaces."""
    reader = FakeMirrorReader(fail_with=KeyError("bug"))
    client, _, _, _ = _client(reader)

    with pytest.raises(KeyError):
        client.lookup_artist(A)


# --- Counters and lifetime -------------------------------------------------------------------


def test_network_counters_are_the_api_clients_own() -> None:
    api = FakeMbClient()
    api.live_fetches = 7
    api.cache_hits = 3
    client, _, _, _ = _client(FakeMirrorReader(), api)

    assert (client.live_fetches, client.cache_hits) == (7, 3)
    api.live_fetches = 8
    assert client.live_fetches == 8


class _ApiWithExit(FakeMbClient):
    """The API client as a context manager, recording its exit (the real one closes httpx)."""

    def __init__(self) -> None:
        super().__init__()
        self.exited = 0

    def __enter__(self) -> _ApiWithExit:
        return self

    def __exit__(self, *_: object) -> None:
        self.exited += 1


def test_exit_closes_the_mirror_and_the_api_client() -> None:
    api = _ApiWithExit()
    reader = FakeMirrorReader(artists={A: _artist(A, "a")})
    with MirrorFirstClient(api, _Opener(reader)) as client:
        client.lookup_artist(A)

    assert reader.closed
    assert api.exited == 1


def test_exit_without_a_lookup_opens_nothing_and_still_closes_the_api() -> None:
    api = _ApiWithExit()
    opener = _Opener(FakeMirrorReader())
    with MirrorFirstClient(api, opener):
        pass

    assert opener.opens == 0
    assert api.exited == 1


def test_exit_after_a_mirror_failure_still_closes_both() -> None:
    api = _ApiWithExit()
    reader = FakeMirrorReader(fail_with=MirrorUnavailableError("gone"))
    with MirrorFirstClient(api, _Opener(reader)) as client:
        client.lookup_artist(A)

    assert reader.closed
    assert api.exited == 1
