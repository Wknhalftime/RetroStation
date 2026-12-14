"""Lookups by MBID from the local MusicBrainz copy first, the API client after (AUD-R107).

``MirrorFirstClient`` wraps the client a task already builds and answers its lookups by MBID
from the copy. Everything else goes to the wrapped client, which is unchanged:

- a local miss is never an answer: the MBID goes to the API, which alone decides "unknown"
  and writes its markers (D1);
- name searches never open the copy (D2);
- a malformed MBID goes to the API unread, so its 400 and its logs stay as they were;
- local answers are not cached (D4), not paced and not held by a Retry-After: every API
  request still goes through the client's ``_fetch`` (AUD-R105).

The copy is opened on the first lookup. A refused connect marks it down for the client's life
(INFO ``mb_mirror_unavailable``); any later mirror error does the same (WARNING
``mb_mirror_failed`` with its ``kind``), and the API answers from then on. Any other error
surfaces.

``mirror_first(api)`` is the switch: outside every open ``mirror_enabled`` scope it returns
``api`` itself, so a task's patched client is entered exactly as before. Only the Huey worker's
own entry module opens a scope.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, cast

import structlog

from backend.domain.catalog import MusicBrainzId
from backend.domain.system import (
    MirrorUnavailableError,
    MusicBrainzMirrorError,
    MusicBrainzSource,
    StorageUnavailableError,
)
from backend.services.mb_client import MusicBrainzClientProtocol, Progress
from backend.services.mb_mirror import MirrorConfig, MirrorReaderPort, PgMirrorReader
from backend.services.mb_types import (
    MbAlias,
    MbArtist,
    MbArtistResult,
    MbNameTitleResult,
    MbRecording,
    MbRelease,
)

logger = structlog.get_logger()

type OpenReader = Callable[[], MirrorReaderPort]
type ReadSource = Callable[[], MusicBrainzSource]


class _NoMirror:
    """The copy can't be asked: down, or it failed on this read."""


_NO_MIRROR = _NoMirror()


def _well_formed(mbid: str) -> bool:
    return MusicBrainzId.parse(mbid) is not None


class MirrorFirstClient:
    """``MusicBrainzClientProtocol`` answering lookups by MBID from the copy first."""

    def __init__(self, api: MusicBrainzClientProtocol, open_reader: OpenReader) -> None:
        self._api = api
        self._open_reader = open_reader
        self._reader: MirrorReaderPort | None = None
        self._down = False
        self.mirror_hits = 0

    # --- The API client's own counters (live requests, cache reads) --------------------------

    @property
    def live_fetches(self) -> int:
        return self._api.live_fetches

    @live_fetches.setter
    def live_fetches(self, value: int) -> None:
        self._api.live_fetches = value

    @property
    def cache_hits(self) -> int:
        return self._api.cache_hits

    @cache_hits.setter
    def cache_hits(self, value: int) -> None:
        self._api.cache_hits = value

    # --- Lifetime ----------------------------------------------------------------------------

    def __enter__(self) -> MirrorFirstClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Close the copy if it was opened, even after a failure, then the API client."""
        try:
            if self._reader is not None:
                self._reader.close()
        finally:
            close_api = getattr(self._api, "__exit__", None)
            if close_api is not None:
                close_api(*exc_info)

    def _open(self) -> MirrorReaderPort | None:
        """The open reader, opening it on the first call; None once the copy is down."""
        if self._down:
            return None
        if self._reader is not None:
            return self._reader
        try:
            self._reader = self._open_reader()
        except MirrorUnavailableError as refused:
            self._down = True
            logger.info("mb_mirror_unavailable", error=str(refused))
            return None
        except MusicBrainzMirrorError as broken:
            self._fail(broken)
            return None
        try:
            replicated = self._reader.replicated_at()
        except MusicBrainzMirrorError as broken:
            self._fail(broken)
            return None
        logger.info(
            "mb_mirror_open", replicated_at=None if replicated is None else replicated.isoformat()
        )
        return self._reader

    def _fail(self, error: MusicBrainzMirrorError) -> None:
        """Mark the copy down for this client's life, logging it once."""
        self._down = True
        logger.warning("mb_mirror_failed", kind=type(error).__name__, error=str(error))

    def _read[T](self, read: Callable[[MirrorReaderPort], T]) -> T | _NoMirror:
        reader = self._open()
        if reader is None:
            return _NO_MIRROR
        try:
            return read(reader)
        except MusicBrainzMirrorError as broken:
            self._fail(broken)
            return _NO_MIRROR

    def _direct(
        self,
        mbid: str,
        read: Callable[[MirrorReaderPort], dict[str, Any] | None],
        ask_api: Callable[[str], Any],
    ) -> Any:
        """One entity: the copy's answer, or the API's for a miss or a malformed MBID."""
        if not _well_formed(mbid):
            return ask_api(mbid)
        found = self._read(read)
        if isinstance(found, _NoMirror) or found is None:
            return ask_api(mbid)
        self.mirror_hits += 1
        return found

    def _batch[T](
        self,
        mbids: Sequence[str],
        read_many: Callable[[MirrorReaderPort, list[str]], dict[str, T]],
        ask_api: Callable[[list[str]], dict[str, T]],
    ) -> tuple[dict[str, T], list[str]]:
        """The copy's answers for the well-formed MBIDs, and every other distinct MBID in input
        order, for the API."""
        distinct = list(dict.fromkeys(mbids))
        well_formed = [m for m in distinct if _well_formed(m)]
        local: dict[str, T] | _NoMirror = {}
        if well_formed:
            local = self._read(lambda reader: read_many(reader, well_formed))
        found: dict[str, T] = {} if isinstance(local, _NoMirror) else dict(local)
        self.mirror_hits += len(found)
        misses = [m for m in distinct if m not in found]
        if misses:
            found.update(ask_api(misses))
        return found, misses

    # --- Lookups by MBID: the copy first -----------------------------------------------------

    def lookup_artist(self, mbid: str) -> MbArtist | None:
        return cast(
            MbArtist | None, self._direct(mbid, lambda r: r.artist(mbid), self._api.lookup_artist)
        )

    def lookup_recording(self, mbid: str) -> MbRecording | None:
        return cast(
            MbRecording | None,
            self._direct(mbid, lambda r: r.recording(mbid), self._api.lookup_recording),
        )

    def lookup_release(self, mbid: str) -> MbRelease | None:
        return cast(
            MbRelease | None,
            self._direct(mbid, lambda r: r.release(mbid), self._api.lookup_release),
        )

    def lookup_release_for_links(self, mbid: str) -> MbRelease | None:
        return cast(
            MbRelease | None,
            self._direct(mbid, lambda r: r.release(mbid), self._api.lookup_release_for_links),
        )

    def _local_recording(self, mbid: str) -> dict[str, object] | None | _NoMirror:
        def read(reader: MirrorReaderPort) -> dict[str, object] | None:
            return reader.recording(mbid)

        return self._read(read)

    def lookup_recordings(
        self, mbids: Sequence[str], *, on_progress: Progress | None = None
    ) -> dict[str, MbRecording | None]:
        """Each distinct recording from the copy, the misses from the API in one call.
        ``on_progress`` fires once per distinct MBID, numbered 1..n over the whole call."""
        distinct = list(dict.fromkeys(mbids))
        total = len(distinct)
        result: dict[str, MbRecording | None] = {}
        misses: list[str] = []
        for mbid in distinct:
            found = self._local_recording(mbid) if _well_formed(mbid) else _NO_MIRROR
            if isinstance(found, _NoMirror) or found is None:
                misses.append(mbid)
                continue
            self.mirror_hits += 1
            result[mbid] = cast(MbRecording, found)
            if on_progress is not None:
                on_progress(len(result), total, mbid)
        if misses:
            hits = len(result)

            def api_progress(index: int, _: int, mbid: str) -> None:
                if on_progress is not None:
                    on_progress(hits + index, total, mbid)

            result.update(self._api.lookup_recordings(misses, on_progress=api_progress))
        return result

    def search_recordings_by_mbids(self, mbids: Sequence[str]) -> dict[str, MbRecording]:
        found, _ = self._batch(
            mbids,
            lambda r, wanted: cast(dict[str, MbRecording], r.recordings_by_mbids(wanted)),
            self._api.search_recordings_by_mbids,
        )
        return found

    def search_artists_by_mbids(
        self, mbids: Sequence[str], *, on_progress: Progress | None = None
    ) -> dict[str, MbArtist]:
        """The copy's artists, the rest from the API. ``on_progress`` fires once per distinct
        well-formed MBID: the copy's first, then the API's as it reports them."""
        total = len({m for m in mbids if _well_formed(m)})
        reported = 0

        def api_progress(index: int, _: int, mbid: str) -> None:
            if on_progress is not None:
                on_progress(reported + index, total, mbid)

        def ask_api(misses: list[str]) -> dict[str, MbArtist]:
            return self._api.search_artists_by_mbids(misses, on_progress=api_progress)

        def read_many(reader: MirrorReaderPort, wanted: list[str]) -> dict[str, MbArtist]:
            nonlocal reported
            found = cast(dict[str, MbArtist], reader.artists_by_mbids(wanted))
            for mbid in wanted:
                if mbid in found:
                    reported += 1
                    if on_progress is not None:
                        on_progress(reported, total, mbid)
            return found

        found, _ = self._batch(mbids, read_many, ask_api)
        return found

    def search_artist_aliases_by_mbids(self, mbids: Sequence[str]) -> dict[str, list[MbAlias]]:
        found, _ = self._batch(
            mbids,
            lambda r, wanted: cast(dict[str, list[MbAlias]], r.aliases_by_mbids(wanted)),
            self._api.search_artist_aliases_by_mbids,
        )
        return found

    # --- Name searches: the API's alone (D2) -------------------------------------------------

    def search_artist(self, name: str) -> list[MbArtistResult]:
        return self._api.search_artist(name)

    def search_recording(self, artist_mbid: str, title: str, limit: int = 10) -> list[MbRecording]:
        return self._api.search_recording(artist_mbid, title, limit)

    def search_recordings_by_name_title(
        self, name_words: Sequence[str], title: str
    ) -> MbNameTitleResult:
        return self._api.search_recordings_by_name_title(name_words, title)


# --- The switch ------------------------------------------------------------------------------


@dataclass(frozen=True, eq=False)
class _Scope:
    config: MirrorConfig
    read_source: ReadSource


# The open scopes that have a config. The copy is on while any is open, whatever order they
# close in: Huey runs its hooks once per worker, so with more than one worker the exits can come
# out of order, and "restore the earlier state" would switch it off under a running worker.
_open_scopes: list[_Scope] = []


@contextmanager
def mirror_enabled(config: MirrorConfig | None, read_source: ReadSource) -> Iterator[None]:
    """Switch the copy on for ``mirror_first`` while the scope is open. A scope with no config
    adds nothing. ``read_source`` is the Settings page's choice, read on every wrap."""
    if config is None:
        yield
        return
    scope = _Scope(config, read_source)
    _open_scopes.append(scope)
    try:
        yield
    finally:
        _open_scopes.remove(scope)


def _opener(config: MirrorConfig) -> OpenReader:
    def open_reader() -> MirrorReaderPort:
        return PgMirrorReader.open(config)

    return open_reader


def mirror_first[C: MusicBrainzClientProtocol](api: C) -> C | MirrorFirstClient:
    """*api* wrapped to read the copy first, when a scope is open and the Settings page says
    "Local MusicBrainz DB"; otherwise *api* itself. The choice is read once per wrap, that is
    once per task run. A choice that can't be read (the app database is down) sends that task
    to the API with a WARNING; any other error surfaces."""
    if not _open_scopes:
        return api
    scope = _open_scopes[-1]
    try:
        source = scope.read_source()
    except StorageUnavailableError as unreadable:
        logger.warning("mb_source_unreadable", error=str(unreadable))
        return api
    if source is not MusicBrainzSource.LOCAL_DB:
        return api
    return MirrorFirstClient(api, _opener(scope.config))
