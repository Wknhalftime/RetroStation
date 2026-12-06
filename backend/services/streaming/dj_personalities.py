"""EXPERIMENTAL (branch experiment/dj): the DJ personalities as files, and who each station airs.

A personality is ``<slug>.json`` plus an optional ``<slug>_life.md`` in the DJ program's
``personas`` folder, the very files the writer reads, so an edit here reaches the next break
the program prepares. The one a station airs is the ``persona`` named in its profile
(``station_*.json`` beside the program). Nothing is erased: a deleted personality moves to
``_trash``.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import structlog

from backend.domain.dj import (
    LIST_FIELDS,
    MAX_ITEM,
    MAX_ITEMS,
    MAX_LIFE,
    MAX_NAME,
    MAX_TEXT,
    PERSONALITY_FIELDS,
    TEXT_FIELDS,
    DjStorageError,
    InvalidPersonalityError,
    Personality,
    PersonalityExistsError,
    PersonalityNotFoundError,
    PersonalitySummary,
)

logger = structlog.get_logger(__name__)

LifeCheck = Callable[[str], None]
"""Raises ``ValueError`` with the reason when a life file's text would not read."""

_SLUG = re.compile(r"[a-z][a-z0-9_]{0,39}")
_LIFE_ENTRY = re.compile(r"- \d{4}-\d{2}-\d{2}")
_PERSONA_WORD = re.compile(r'("persona"\s*:\s*")[^"]*(")')


def _write(path: Path, data: bytes) -> None:
    """Write whole or not at all; the file is never seen half written."""
    scratch = path.with_name(path.name + ".partial")
    try:
        scratch.write_bytes(data)
        os.replace(scratch, path)
    except OSError as failed:
        raise DjStorageError(f"could not write {path.name}: {failed}") from failed


def _text(text: str) -> bytes:
    return text.encode("utf-8")


def _json(data: Mapping[str, Any]) -> bytes:
    return _text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _items(value: object) -> tuple[str, ...]:
    return tuple(str(item) for item in value) if isinstance(value, list) else ()


def _personality(slug: str, data: Mapping[str, Any]) -> Personality:
    fields: dict[str, Any] = {name: str(data.get(name) or "") for name in TEXT_FIELDS}
    fields.update({name: _items(data.get(name)) for name in LIST_FIELDS})
    fields["name"] = fields["name"] or slug
    return Personality(slug=slug, **fields)


def _clean_text(field: str, value: object, limit: int) -> str:
    if not isinstance(value, str):
        raise InvalidPersonalityError(f"{field} must be text", field)
    text = " ".join(value.split()) if field == "name" else value.strip()
    if len(text) > limit:
        raise InvalidPersonalityError(f"{field} is longer than {limit} characters", field)
    return text


def _clean_list(field: str, value: object) -> list[str]:
    if not isinstance(value, list | tuple) or not all(isinstance(item, str) for item in value):
        raise InvalidPersonalityError(f"{field} must be a list of text", field)
    kept = list(dict.fromkeys(item.strip() for item in value if item.strip()))
    if len(kept) > MAX_ITEMS:
        raise InvalidPersonalityError(f"{field} has more than {MAX_ITEMS} items", field)
    if any(len(item) > MAX_ITEM for item in kept):
        raise InvalidPersonalityError(f"{field} has an item over {MAX_ITEM} characters", field)
    return kept


def _slug_of(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40].strip("_")
    if not slug:
        raise InvalidPersonalityError("the name needs letters or numbers", "name")
    return slug if slug[0].isalpha() else f"dj_{slug}"[:40]


class PersonalityStore:
    """The personality files in one folder. Reads and writes files: call it off the event loop."""

    def __init__(self, folder: Path, check_life: LifeCheck, clock: Callable[[], datetime]) -> None:
        self._folder = folder
        self._check_life = check_life
        self._clock = clock

    def slugs(self) -> list[str]:
        found = (path.stem for path in self._folder.glob("*.json"))
        return sorted(stem for stem in found if _SLUG.fullmatch(stem))

    def read(self, slug: str) -> Personality:
        return _personality(slug, self._raw(slug))

    def read_life(self, slug: str) -> str:
        self._raw(slug)
        try:
            return self._life_file(slug).read_text("utf-8")
        except FileNotFoundError:
            return ""
        except OSError as failed:
            raise DjStorageError(f"could not read {slug}'s life: {failed}") from failed

    def summaries(self, on_air: str | None) -> list[PersonalitySummary]:
        found = []
        for slug in self.slugs():
            try:
                personality, life = self.read(slug), self.read_life(slug)
            except DjStorageError as unreadable:
                logger.warning("dj_personality_unreadable", slug=slug, error=str(unreadable))
                continue
            entries = sum(bool(_LIFE_ENTRY.match(line)) for line in life.splitlines())
            found.append(
                PersonalitySummary(
                    slug=slug,
                    name=personality.name,
                    worldview=personality.worldview,
                    loves=personality.loves,
                    cannot_stand=personality.cannot_stand,
                    has_life=bool(life),
                    life_entries=entries,
                    on_air=slug == on_air,
                )
            )
        return found

    def create(self, name: str, copy_from: str | None) -> Personality:
        clean = _clean_text("name", name, MAX_NAME)
        slug = _slug_of(clean)
        if self._json_file(slug).exists():
            raise PersonalityExistsError(f"there is already a personality called {slug}")
        data: dict[str, Any] = {} if copy_from is None else dict(self._raw(copy_from))
        data["name"] = clean
        life = "" if copy_from is None else self.read_life(copy_from)
        _write(self._json_file(slug), _json(data))
        if life:
            _write(self._life_file(slug), _text(life))
        return _personality(slug, data)

    def save(self, slug: str, fields: Mapping[str, object]) -> Personality:
        data = dict(self._raw(slug))
        changes: dict[str, Any] = {}
        for field, value in fields.items():
            if field not in PERSONALITY_FIELDS:
                raise InvalidPersonalityError(f"{field} is not a personality field", field)
            if field in LIST_FIELDS:
                changes[field] = _clean_list(field, value)
            else:
                changes[field] = _clean_text(
                    field, value, MAX_NAME if field == "name" else MAX_TEXT
                )
        if "name" in changes and not changes["name"]:
            raise InvalidPersonalityError("a personality needs a name", "name")
        data.update(changes)
        _write(self._json_file(slug), _json(data))
        return _personality(slug, data)

    def save_life(self, slug: str, text: str) -> None:
        self._raw(slug)
        if not text.strip():
            self._life_file(slug).unlink(missing_ok=True)
            return
        if len(text) > MAX_LIFE:
            raise InvalidPersonalityError("the life is too long", "life")
        whole = text.replace("\r\n", "\n").rstrip() + "\n"
        try:
            self._check_life(whole)
        except ValueError as unreadable:
            raise InvalidPersonalityError(str(unreadable), "life") from unreadable
        _write(self._life_file(slug), _text(whole))

    def trash(self, slug: str) -> None:
        self._raw(slug)
        stamp = self._clock().strftime("%Y%m%d-%H%M%S")
        bin_ = self._folder / "_trash"
        try:
            bin_.mkdir(exist_ok=True)
            os.replace(self._json_file(slug), bin_ / f"{slug}-{stamp}.json")
            if self._life_file(slug).exists():
                os.replace(self._life_file(slug), bin_ / f"{slug}-{stamp}_life.md")
        except OSError as failed:
            raise DjStorageError(f"could not move {slug} to the trash: {failed}") from failed

    def _json_file(self, slug: str) -> Path:
        return self._folder / f"{slug}.json"

    def _life_file(self, slug: str) -> Path:
        return self._folder / f"{slug}_life.md"

    def _raw(self, slug: str) -> dict[str, Any]:
        if not _SLUG.fullmatch(slug):
            raise PersonalityNotFoundError(slug)
        try:
            data = json.loads(self._json_file(slug).read_text("utf-8"))
        except FileNotFoundError:
            raise PersonalityNotFoundError(slug) from None
        except (OSError, ValueError) as unreadable:
            raise DjStorageError(f"could not read {slug}: {unreadable}") from unreadable
        if not isinstance(data, dict):
            raise DjStorageError(f"{slug} is not a personality file")
        return data


class StationProfiles:
    """The station profiles (``station_*.json``): which personality each station airs."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def persona_of(self, station_id: UUID) -> str | None:
        found = self._find(station_id)
        return None if found is None else found[1]

    def put_on_air(self, station_id: UUID, slug: str) -> None:
        found = self._find(station_id)
        if found is None:
            raise PersonalityNotFoundError(f"no DJ is set up for station {station_id}")
        path = found[0]
        text, changed = _PERSONA_WORD.subn(
            lambda m: f"{m[1]}{slug}{m[2]}", path.read_bytes().decode("utf-8")
        )
        if changed != 1:
            raise DjStorageError(f"{path.name} has no single persona to change")
        _write(path, _text(text))

    def on_air_anywhere(self) -> set[str]:
        return {persona for _, _, persona in self._profiles()}

    def _find(self, station_id: UUID) -> tuple[Path, str] | None:
        for path, found_id, persona in self._profiles():
            if found_id == str(station_id):
                return path, persona
        return None

    def _profiles(self) -> list[tuple[Path, str, str]]:
        found = []
        for path in sorted(self._folder.glob("station_*.json")):
            try:
                data = json.loads(path.read_text("utf-8"))
                found.append((path, str(data["station_id"]), str(data["persona"])))
            except (OSError, ValueError, KeyError, TypeError) as unreadable:
                logger.warning("dj_profile_unreadable", file=path.name, error=str(unreadable))
        return found
