"""Gate test: the local MusicBrainz copy answers as the recorded API did (AUD-R107).

OPT-IN. It runs only with ``MB_MIRROR_PARITY=1`` and a reachable mirror (MB_MIRROR_* in .env),
so a plain ``uv run pytest`` never runs it, even on Lance's machine with the mirror up. Run it
at the gate, single-process:

    MB_MIRROR_PARITY=1 uv run pytest tests/services/test_mb_mirror_parity.py -n 0 -m mirror_parity

It is offline: the API side is read from the recorded responses in
``cassettes/test_mb_client_cassettes/``, never fetched. For each recorded MBID it compares a
pinned set of fields, after putting the recorded answer through the client's own slim shape.
A difference fails unless ``KNOWN_DIFFERENCES`` names it with the MusicBrainz edit that made
it; a new one is a review, not a quick edit.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from backend.config import get_settings
from backend.domain.system import MirrorUnavailableError
from backend.services.mb_client import _slim_aliases, _slim_artist, _slim_recording
from backend.services.mb_mirror import MirrorReaderPort, PgMirrorReader, mirror_config
from backend.services.mb_types import MbArtist, MbArtistAliases, MbRecording

pytestmark = [
    pytest.mark.mirror_parity,
    pytest.mark.skipif(
        os.environ.get("MB_MIRROR_PARITY") != "1", reason="opt-in: set MB_MIRROR_PARITY=1"
    ),
]

CASSETTES = Path(__file__).parent / "cassettes" / "test_mb_client_cassettes"

METALLICA = "65f4f0c5-ef9e-490c-aee3-909e7ae6b2ab"
ENTER_SANDMAN = "3edac058-cf57-4175-8650-a74ca61652a4"
MASTER_OF_PUPPETS = "31de97e3-6c53-4ca6-a00d-152642eb7e4a"
MERGED_RELEASE = "b07b4d2f-bd70-46c7-b208-2d9438fc1511"
UNKNOWN = "d0c2a6b4-3f1e-4b8a-9c7d-2e5f6a1b3c4d"

# (cassette stem, MBID, field) -> the MusicBrainz edit that explains the difference, e.g.
# "https://musicbrainz.org/edit/123456789". Filled at the gate; empty until then.
KNOWN_DIFFERENCES: dict[tuple[str, str, str], str] = {}


@pytest.fixture(scope="module")
def reader() -> Iterator[MirrorReaderPort]:
    config = mirror_config(get_settings())
    if config is None:
        pytest.skip("no MB_MIRROR_* settings")
    try:
        opened = PgMirrorReader.open(config)
    except MirrorUnavailableError as exc:
        pytest.skip(f"mirror unreachable: {exc}")
    yield opened
    opened.close()


def _recorded(stem: str, uri_part: str) -> dict[str, Any]:
    """The JSON body of the cassette's first interaction whose URI contains *uri_part*."""
    data = yaml.safe_load((CASSETTES / f"{stem}.yaml").read_text(encoding="utf-8"))
    for interaction in data["interactions"]:
        if uri_part in interaction["request"]["uri"]:
            return cast(dict[str, Any], json.loads(interaction["response"]["body"]["string"]))
    raise AssertionError(f"{stem}: no interaction for {uri_part}")


def _credits(entity: dict[str, Any]) -> list[tuple[Any, ...]]:
    """What enrichment and the credit backfill read from a credit (``joinphrase`` is pinned too:
    the name + title search's credit keeps it, and a local shape should not lose it)."""
    return [
        (
            c.get("name"),
            c.get("joinphrase") or "",
            (c.get("artist") or {}).get("id"),
            (c.get("artist") or {}).get("name"),
            (c.get("artist") or {}).get("sort-name"),
        )
        for c in entity.get("artist-credit", [])
    ]


def _disambiguation(entity: dict[str, Any]) -> str:
    """The API omits an empty one in slim shapes and sends "" in full ones: both mean none."""
    return str(entity.get("disambiguation") or "")


def _work_relations(recording: dict[str, Any]) -> list[tuple[Any, ...]]:
    return sorted(
        (
            r.get("type"),
            tuple(sorted(r.get("attributes", []))),
            (r.get("work") or {}).get("id"),
            (r.get("work") or {}).get("title"),
        )
        for r in recording.get("relations", [])
        if r.get("work")
    )


def _recording_fields(recording: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": recording.get("id"),
        "title": recording.get("title"),
        "length": recording.get("length"),
        "disambiguation": _disambiguation(recording),
        "artist-credit": _credits(recording),
        "relations": _work_relations(recording),
    }


def _track_recording_fields(recording: dict[str, Any]) -> tuple[Any, ...]:
    """A release track's recording, as enrichment reads it (``lookup_release`` path)."""
    return (
        recording.get("id"),
        recording.get("title"),
        recording.get("length"),
        _disambiguation(recording),
        tuple(_credits(recording)),
        tuple(_work_relations(recording)),
    )


def _release_fields(release: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": release.get("id"),
        "title": release.get("title"),
        "artist-credit": _credits(release),
        "media": [
            (
                medium.get("position"),
                medium.get("format"),
                [
                    _track_recording_fields(track.get("recording") or {})
                    for track in medium.get("tracks", [])
                ],
            )
            for medium in release.get("media", [])
        ],
    }


def _assert_same(stem: str, mbid: str, recorded: dict[str, Any], local: dict[str, Any]) -> None:
    unexplained = [
        (field, recorded[field], local.get(field))
        for field in recorded
        if recorded[field] != local.get(field) and (stem, mbid, field) not in KNOWN_DIFFERENCES
    ]
    assert not unexplained, f"{stem} {mbid}: unexplained differences {unexplained}"


# --- Direct lookups --------------------------------------------------------------------------


def test_artist_matches_the_recorded_lookup(reader: MirrorReaderPort) -> None:
    """Artists compare whole, as ``_slim_artist`` shapes them (an empty disambiguation is left
    out): ``lookup_artist`` and the batch share one cache row shape, so the mirror must too."""
    stem = "test_lookup_artist_returns_core_fields"
    recorded = dict(_slim_artist(cast(MbArtist, _recorded(stem, f"/artist/{METALLICA}"))))
    local = reader.artist(METALLICA)

    assert local is not None
    _assert_same(stem, METALLICA, recorded, dict(local))


def test_recording_matches_the_recorded_lookup(reader: MirrorReaderPort) -> None:
    stem = "test_lookup_recording_performance_relation_yields_work"
    recorded = _recording_fields(_recorded(stem, f"/recording/{ENTER_SANDMAN}"))
    local = reader.recording(ENTER_SANDMAN)

    assert local is not None
    _assert_same(stem, ENTER_SANDMAN, recorded, _recording_fields(dict(local)))


@pytest.mark.parametrize(
    "stem",
    [
        "test_lookup_release_nests_recordings_under_media_tracks",
        "test_lookup_release_track_performance_relation_yields_work",
    ],
)
def test_release_matches_the_recorded_lookup(reader: MirrorReaderPort, stem: str) -> None:
    recorded = _release_fields(_recorded(stem, f"/release/{MASTER_OF_PUPPETS}"))
    local = reader.release(MASTER_OF_PUPPETS)

    assert local is not None
    _assert_same(stem, MASTER_OF_PUPPETS, recorded, _release_fields(dict(local)))


def test_a_merged_release_resolves_to_the_recorded_survivor(reader: MirrorReaderPort) -> None:
    stem = "test_lookup_merged_release_returns_the_survivor"
    survivor = _recorded(stem, "/release/e572bae7")["id"]
    local = reader.release(MERGED_RELEASE)

    assert local is not None
    assert local["id"] == survivor


@pytest.mark.parametrize("entity", ["artist", "recording", "release"])
def test_the_recorded_unknown_mbid_is_unknown_locally(
    reader: MirrorReaderPort, entity: str
) -> None:
    assert getattr(reader, entity)(UNKNOWN) is None


# --- By-MBID batches -------------------------------------------------------------------------


def test_recordings_by_mbids_match_the_recorded_batch(reader: MirrorReaderPort) -> None:
    stem = "test_search_recordings_by_mbids_carries_enrichment_fields"
    hits = _recorded(stem, "rid%3A")["recordings"]
    recorded = {h["id"]: _slim_recording(cast(MbRecording, h)) for h in hits}
    local = reader.recordings_by_mbids(list(recorded))

    for mbid, slim in recorded.items():
        assert mbid in local, f"{stem}: {mbid} missing locally"
        mine = dict(local[mbid])
        assert "score" not in mine
        fields = ("id", "title", "length")
        _assert_same(
            stem,
            mbid,
            {f: slim.get(f) for f in fields}
            | {
                "disambiguation": _disambiguation(dict(slim)),
                "artist-credit": _credits(dict(slim)),
            },
            {f: mine.get(f) for f in fields}
            | {"disambiguation": _disambiguation(mine), "artist-credit": _credits(mine)},
        )
        # The mirror may know releases added since the recording; it must know these.
        recorded_releases = {r["id"] for r in slim.get("releases", [])}
        local_releases = {r["id"] for r in mine.get("releases", [])}
        if (stem, mbid, "releases") not in KNOWN_DIFFERENCES:
            assert recorded_releases <= local_releases, f"{stem} {mbid}: releases missing"


def test_artists_by_mbids_match_the_recorded_batch(reader: MirrorReaderPort) -> None:
    stem = "test_search_artists_by_mbids_carries_sort_name_and_disambiguation"
    hits = _recorded(stem, "arid%3A")["artists"]
    recorded = {h["id"]: dict(_slim_artist(cast(MbArtist, h))) for h in hits}
    local = reader.artists_by_mbids(list(recorded))

    for mbid, slim in recorded.items():
        assert mbid in local, f"{stem}: {mbid} missing locally"
        assert "score" not in local[mbid]
        _assert_same(stem, mbid, slim, dict(local[mbid]))


def test_aliases_by_mbids_match_the_recorded_batch(reader: MirrorReaderPort) -> None:
    stem = "test_aliases_by_mbids_carry_alias_names"
    hits = _recorded(stem, "arid%3A")["artists"]
    recorded = {h["id"]: _slim_aliases(cast(MbArtistAliases, h))["aliases"] for h in hits}
    local = reader.aliases_by_mbids(list(recorded))

    def as_set(aliases: list[Any]) -> set[tuple[Any, ...]]:
        return {(a["name"], a["sort-name"], a["type"], a["locale"], a["primary"]) for a in aliases}

    for mbid, aliases in recorded.items():
        assert mbid in local, f"{stem}: {mbid} missing locally"
        if (stem, mbid, "aliases") not in KNOWN_DIFFERENCES:
            assert as_set(aliases) == as_set(list(local[mbid])), f"{stem} {mbid}: aliases differ"
    assert UNKNOWN not in local
