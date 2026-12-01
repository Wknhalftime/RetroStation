"""In-memory fake of the drift checker's ``Tree`` port (scripts/drift/tree.py)."""

from __future__ import annotations

from collections.abc import Mapping


class FakeTree:
    """A tree of files held in a dict, path -> text."""

    def __init__(self, files: Mapping[str, str] | None = None) -> None:
        self._files = dict(files or {})

    def paths(self) -> frozenset[str]:
        return frozenset(self._files)

    def read(self, path: str) -> str | None:
        return self._files.get(path)
