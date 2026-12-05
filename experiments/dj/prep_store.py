"""Saved show prep, so a day heard once is never researched, written or voiced again.

One SQLite file of the experiment's own: no migration of RetroStation's database, and deleting
the file forgets everything. A break belongs to the play it was inserted before (the log's
event id). A play looked at and left quiet is saved too, so it is not prepared again.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

_SCHEMA = """
create table if not exists breaks (
    station_id text not null,
    event_id text not null,
    day text not null,
    line text,
    voice_file text,
    vocals_at_s real,
    sources text not null,
    invented text not null,
    memory text not null,
    created_at text not null default (datetime('now')),
    primary key (station_id, event_id)
)
"""


@dataclass(frozen=True)
class SavedBreak:
    """What was prepared before one play; ``line`` is ``None`` for a play left quiet."""

    station_id: str
    event_id: str
    day: str
    line: str | None = None
    voice_file: str | None = None
    vocals_at_s: float | None = None
    sources: tuple[str, ...] = ()
    """Where the facts said on air were checked."""
    invented: tuple[str, ...] = ()
    """What was made up (callers, studio bits), so it is not used twice."""
    memory: tuple[str, ...] = ()
    """What the DJ must stick to for the rest of the day (picks, promises)."""


@contextmanager
def _open(path: Path) -> Iterator[sqlite3.Connection]:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        with conn:
            conn.execute(_SCHEMA)
            yield conn
    finally:
        conn.close()


def save(path: Path, item: SavedBreak) -> None:
    """Store ``item``, replacing what was saved for the same play."""
    row = (
        item.station_id,
        item.event_id,
        item.day,
        item.line,
        item.voice_file,
        item.vocals_at_s,
        json.dumps(item.sources),
        json.dumps(item.invented),
        json.dumps(item.memory),
    )
    with _open(path) as conn:
        conn.execute(
            "insert or replace into breaks (station_id, event_id, day, line, voice_file,"
            " vocals_at_s, sources, invented, memory) values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )


def day_breaks(path: Path, station_id: str, day: str) -> dict[str, SavedBreak]:
    """Everything saved for one station's day, by event id, in the order it was prepared."""
    with _open(path) as conn:
        rows = conn.execute(
            "select event_id, line, voice_file, vocals_at_s, sources, invented, memory"
            " from breaks where station_id = ? and day = ? order by rowid",
            (station_id, day),
        ).fetchall()
    return {
        event_id: SavedBreak(
            station_id,
            event_id,
            day,
            line,
            voice_file,
            vocals_at_s,
            tuple(json.loads(sources)),
            tuple(json.loads(invented)),
            tuple(json.loads(memory)),
        )
        for event_id, line, voice_file, vocals_at_s, sources, invented, memory in rows
    }
