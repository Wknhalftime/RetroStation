"""In-memory stand-in for the local MusicBrainz copy (AUD-R107): implements MirrorReaderPort.

Entities are canned by MBID in the shapes the API client returns. ``merged`` maps an old MBID to
its survivor: the direct lookups follow it, the by-MBID batches leave it out (as the search
index does). ``fail_with`` makes every read raise that error, as a broken or vanished mirror
does. ``calls`` records each read, ``closed`` whether ``close`` ran.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any


class FakeMirrorReader:
    def __init__(
        self,
        *,
        artists: dict[str, dict[str, Any]] | None = None,
        recordings: dict[str, dict[str, Any]] | None = None,
        search_recordings: dict[str, dict[str, Any]] | None = None,
        releases: dict[str, dict[str, Any]] | None = None,
        aliases: dict[str, list[dict[str, Any]]] | None = None,
        merged: dict[str, str] | None = None,
        replicated_at: datetime | None = None,
        fail_with: Exception | None = None,
    ) -> None:
        self._artists = artists or {}
        self._recordings = recordings or {}
        self._search_recordings = search_recordings or {}
        self._releases = releases or {}
        self._aliases = aliases or {}
        self._merged = merged or {}
        self._replicated_at = replicated_at
        self.fail_with = fail_with
        self.calls: list[str] = []
        self.closed = False

    def _read(self, call: str) -> None:
        self.calls.append(call)
        if self.fail_with is not None:
            raise self.fail_with

    def _survivor(self, mbid: str) -> str:
        return self._merged.get(mbid, mbid)

    def artist(self, mbid: str) -> dict[str, Any] | None:
        self._read(f"artist:{mbid}")
        return self._artists.get(self._survivor(mbid))

    def recording(self, mbid: str) -> dict[str, Any] | None:
        self._read(f"recording:{mbid}")
        return self._recordings.get(self._survivor(mbid))

    def release(self, mbid: str) -> dict[str, Any] | None:
        self._read(f"release:{mbid}")
        return self._releases.get(self._survivor(mbid))

    def recordings_by_mbids(self, mbids: Sequence[str]) -> dict[str, dict[str, Any]]:
        self._read("recordings_by_mbids:" + ",".join(mbids))
        return {m: self._search_recordings[m] for m in mbids if m in self._search_recordings}

    def artists_by_mbids(self, mbids: Sequence[str]) -> dict[str, dict[str, Any]]:
        self._read("artists_by_mbids:" + ",".join(mbids))
        return {m: self._artists[m] for m in mbids if m in self._artists}

    def aliases_by_mbids(self, mbids: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
        self._read("aliases_by_mbids:" + ",".join(mbids))
        return {m: self._aliases[m] for m in mbids if m in self._aliases}

    def replicated_at(self) -> datetime | None:
        self._read("replicated_at")
        return self._replicated_at

    def close(self) -> None:
        self.closed = True
