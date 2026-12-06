"""EXPERIMENTAL DJ desk against the real DJ program's files: the desk and the program agree.

The desk edits the files ``experiments/dj`` reads, so what it thinks a personality is has to be
what the program's README says, and what it calls a readable life has to be what ``life.py``
reads.
"""

from __future__ import annotations

import json
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from backend.domain.dj import PERSONALITY_FIELDS, InvalidPersonalityError
from backend.services.streaming.dj_life import life_checker
from backend.services.streaming.dj_personalities import PersonalityStore

PROGRAM = Path(__file__).resolve().parents[3] / "experiments" / "dj"
PERSONAS = PROGRAM / "personas"
NOW = datetime(2026, 12, 6, tzinfo=UTC)


def readme_fields() -> set[str]:
    """The names in the first column of the README's field table."""
    table = (PERSONAS / "README.md").read_text("utf-8").split("| field |", 1)[1]
    rows = [row for row in table.split("\n\n", 1)[0].splitlines() if row.startswith("| `")]
    return {name for row in rows for name in re.findall(r"`(\w+)`", row.split("|")[1])}


def test_the_desk_knows_the_fields_the_readme_documents() -> None:
    assert readme_fields() == set(PERSONALITY_FIELDS)


@pytest.fixture
def copied(tmp_path: Path) -> Path:
    folder = tmp_path / "personas"
    shutil.copytree(PERSONAS, folder)
    return folder


def real_store(folder: Path) -> PersonalityStore:
    return PersonalityStore(folder, life_checker(PROGRAM / "life.py"), lambda: NOW)


def test_every_real_personality_holds_only_fields_the_desk_knows(copied: Path) -> None:
    for path in copied.glob("*.json"):
        assert set(json.loads(path.read_text("utf-8"))) <= set(PERSONALITY_FIELDS), path.name


def test_saving_a_real_personality_unchanged_changes_nothing_the_program_reads(
    copied: Path,
) -> None:
    store = real_store(copied)
    for slug in store.slugs():
        before = json.loads((copied / f"{slug}.json").read_text("utf-8"))
        store.save(slug, {})
        assert json.loads((copied / f"{slug}.json").read_text("utf-8")) == before


def test_the_real_life_reads_and_a_life_without_a_birthday_does_not(copied: Path) -> None:
    store = real_store(copied)
    life = store.read_life("jason_mills")
    assert life
    store.save_life("jason_mills", life)
    assert store.read_life("jason_mills") == life.replace("\r\n", "\n").rstrip() + "\n"
    with pytest.raises(InvalidPersonalityError) as refused:
        store.save_life("jason_mills", "- 2001-01-01: no birthday\n")
    assert "Born" in str(refused.value)
    with pytest.raises(InvalidPersonalityError) as garbled:
        store.save_life("jason_mills", "Born: 1975-05-01\n- 2001-13-45 to somewhere: x\n")
    assert garbled.value.field == "life"
