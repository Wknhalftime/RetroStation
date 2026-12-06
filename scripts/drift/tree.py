"""Reading a tree of files: a git ref, the working tree, or a plain folder (the SPECs).

The checks see only the ``Tree`` port, so a test hands them an in-memory tree and the command can
read ``origin/feat/artist-model`` without checking it out (``git ls-tree`` and one long-lived
``git cat-file --batch``). Paths are POSIX and relative to the tree's root.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import IO, Protocol


class TreeError(Exception):
    """A tree could not be listed or read."""


class Tree(Protocol):
    def paths(self) -> frozenset[str]:
        """Every file in the tree."""
        ...

    def read(self, path: str) -> str | None:
        """The file's text, or None when the tree has no such file."""
        ...


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", check=False
    )
    if done.returncode != 0:
        raise TreeError(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout


class GitTree:
    """The files of one commit, read through git and never checked out."""

    def __init__(self, repo: Path, ref: str) -> None:
        self._repo = repo
        self._ref = ref
        self._paths: frozenset[str] | None = None
        self._cache: dict[str, str | None] = {}
        self._batch: subprocess.Popen[bytes] | None = None

    def paths(self) -> frozenset[str]:
        if self._paths is None:
            listing = _git(self._repo, "ls-tree", "-r", "--name-only", "-z", self._ref)
            self._paths = frozenset(p for p in listing.split("\0") if p)
        return self._paths

    def read(self, path: str) -> str | None:
        if path not in self._cache:
            self._cache[path] = self._cat(path) if path in self.paths() else None
        return self._cache[path]

    def _cat(self, path: str) -> str | None:
        stdin, stdout = self._pipes()
        stdin.write(f"{self._ref}:{path}\n".encode())
        stdin.flush()
        header = stdout.readline().decode("utf-8", "replace").split()
        if len(header) != 3 or header[1] != "blob":  # "<name> missing", or a submodule
            return None
        body = stdout.read(int(header[2]))
        stdout.read(1)  # the newline after each object
        return body.decode("utf-8", "replace")

    def _pipes(self) -> tuple[IO[bytes], IO[bytes]]:
        if self._batch is None:
            self._batch = subprocess.Popen(
                ["git", "cat-file", "--batch"],
                cwd=self._repo,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
            )
        if self._batch.stdin is None or self._batch.stdout is None:
            raise TreeError("git cat-file --batch has no pipes")
        return self._batch.stdin, self._batch.stdout

    def __enter__(self) -> GitTree:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._batch is not None and self._batch.stdin is not None:
            self._batch.stdin.close()
            self._batch.wait()
            self._batch = None


class DirTree:
    """The files on disk under a folder: the working tree (git's file list), or the SPECs."""

    def __init__(self, root: Path, *, git_listed: bool) -> None:
        self._root = root
        self._git_listed = git_listed
        self._paths: frozenset[str] | None = None

    def paths(self) -> frozenset[str]:
        if self._paths is None:
            if self._git_listed:
                listing = _git(self._root, "ls-files", "-co", "--exclude-standard", "-z")
                self._paths = frozenset(p for p in listing.split("\0") if p)
            elif self._root.is_dir():
                self._paths = frozenset(
                    p.relative_to(self._root).as_posix()
                    for p in self._root.rglob("*")
                    if p.is_file()
                )
            else:
                self._paths = frozenset()
        return self._paths

    def read(self, path: str) -> str | None:
        if path not in self.paths():
            return None
        file = self._root / path
        return file.read_text(encoding="utf-8", errors="replace") if file.is_file() else None


def changed_paths(repo: Path, base: str, ref: str | None) -> frozenset[str]:
    """The files that differ between *base*'s merge base and *ref* (the working tree if None)."""
    if ref is None:
        tracked = _git(repo, "diff", "--name-only", "-z", "--merge-base", base)
        untracked = _git(repo, "ls-files", "-o", "--exclude-standard", "-z")
        listing = tracked + "\0" + untracked
    else:
        listing = _git(repo, "diff", "--name-only", "-z", f"{base}...{ref}")
    return frozenset(p for p in listing.split("\0") if p)
