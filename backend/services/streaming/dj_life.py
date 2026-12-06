"""EXPERIMENTAL (branch experiment/dj): whether a DJ's life text reads, by the program's own reader.

The DJ program's ``life.py`` is the one place that knows the life file's format, so the check is
made from it, loaded from its file on first use. A program that cannot be loaded fails the check
with its reason rather than letting an unchecked life be saved.
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

_MODULE = "dj_program_life"


def _load(life_py: Path) -> ModuleType:
    if _MODULE in sys.modules:
        return sys.modules[_MODULE]
    spec = importlib.util.spec_from_file_location(_MODULE, life_py)
    if spec is None or spec.loader is None:
        raise ValueError(f"the DJ program's life reader is not at {life_py}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE] = module  # its dataclasses look their module up here
    try:
        spec.loader.exec_module(module)
    except (OSError, SyntaxError, ImportError) as broken:
        del sys.modules[_MODULE]
        raise ValueError(f"the DJ program's life reader would not load: {broken}") from broken
    return module


def life_checker(life_py: Path) -> Callable[[str], None]:
    """A check that raises ``ValueError`` with the reason when ``text`` is not a readable life."""

    def check(text: str) -> None:
        reader = _load(life_py)
        with tempfile.TemporaryDirectory() as scratch:
            file = Path(scratch) / "life.md"
            file.write_text(text, "utf-8")
            reader.read_life(file)

    return check
