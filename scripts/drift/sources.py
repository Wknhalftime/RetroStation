"""Where the checks look in a tree: which files hold code comments, which hold tests, and the
comment and docstring text of a Python file.
"""

from __future__ import annotations

import io
import re
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass

from .tree import Tree

# The checker's own files quote the phrases it looks for, so it never reads itself.
_OWN_FILES = (
    "scripts/drift/",
    "scripts/drift_check.py",
    "tests/scripts/drift/",
    "docs/drift-check.md",
)
_CODE = re.compile(r"^(?:backend|scripts)/.+\.py$|^frontend/src/.+\.tsx?$")
_DOCS = ("ARCHITECTURE.md",)
_STRING_QUOTES = re.compile(r"^[A-Za-z]*(?:\"\"\"|'''|\"|')|(?:\"\"\"|'''|\"|')$")
_TEST = re.compile(r"^tests/.+\.py$|^frontend/src/.+\.test\.tsx?$")


@dataclass(frozen=True)
class Note:
    """A comment or string in a file, with the line it starts on."""

    path: str
    line: int
    text: str


def is_own(path: str) -> bool:
    """Whether *path* is one of the checker's own files."""
    return path.startswith(_OWN_FILES)


def code_paths(tree: Tree) -> list[str]:
    """Source files whose comments may make claims, plus ARCHITECTURE.md."""
    return sorted(
        p
        for p in tree.paths()
        if (_CODE.match(p) or p in _DOCS) and not is_own(p) and not _TEST.match(p)
    )


def test_paths(tree: Tree) -> list[str]:
    return sorted(p for p in tree.paths() if _TEST.match(p) and not is_own(p))


def _python_notes(path: str, text: str) -> Iterator[Note]:
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                yield Note(path, tok.start[0], tok.string)
            elif tok.type == tokenize.STRING:
                yield Note(path, tok.start[0], _STRING_QUOTES.sub("", tok.string))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        yield from _line_notes(path, text)


def _line_notes(path: str, text: str) -> Iterator[Note]:
    for number, line in enumerate(text.splitlines(), start=1):
        yield Note(path, number, line)


def notes(path: str, text: str) -> Iterator[Note]:
    """A Python file's comments and strings; any other file's lines."""
    if path.endswith(".py"):
        yield from _python_notes(path, text)
    else:
        yield from _line_notes(path, text)
