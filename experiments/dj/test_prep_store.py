"""The saved show prep: the kind of each break, old files, and the order breaks were made in."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path

from prep_store import SavedBreak, day_breaks, save

OLD_SCHEMA = """
create table breaks (
    station_id text not null, event_id text not null, day text not null, line text,
    voice_file text, vocals_at_s real, sources text not null, invented text not null,
    memory text not null, created_at text not null default (datetime('now')),
    primary key (station_id, event_id)
)
"""


def a_break(event: str, **extra: object) -> SavedBreak:
    return SavedBreak("station", event, "2004-12-05", line=f"line {event}", **extra)  # type: ignore[arg-type]


def test_the_kind_of_a_break_is_kept(tmp_path: Path) -> None:
    save(tmp_path / "prep.db", a_break("a", kind="story"))
    assert day_breaks(tmp_path / "prep.db", "station", "2004-12-05")["a"].kind == "story"


def test_a_file_from_before_kinds_keeps_its_breaks_and_takes_new_ones(tmp_path: Path) -> None:
    path = tmp_path / "prep.db"
    conn = sqlite3.connect(path)
    with conn:
        conn.execute(OLD_SCHEMA)
        conn.execute(
            "insert into breaks (station_id, event_id, day, line, sources, invented, memory)"
            " values ('station', 'old', '2004-12-05', 'kept', '[]', '[]', '[]')"
        )
    conn.close()
    save(path, a_break("new", kind="spins"))
    saved = day_breaks(path, "station", "2004-12-05")
    assert (saved["old"].line, saved["old"].kind, saved["new"].kind) == ("kept", None, "spins")


def test_how_long_a_break_waits_for_its_song_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "prep.db"
    save(path, a_break("a", late_s=2.5))
    save(path, a_break("b"))
    saved = day_breaks(path, "station", "2004-12-05")
    assert (saved["a"].late_s, saved["b"].late_s) == (2.5, 0.0)


def test_a_file_from_before_late_starts_reads_every_break_as_leading_in(tmp_path: Path) -> None:
    path = tmp_path / "prep.db"
    conn = sqlite3.connect(path)
    with conn:
        conn.execute(OLD_SCHEMA)
        conn.execute("alter table breaks add column kind text")
        conn.execute(
            "insert into breaks (station_id, event_id, day, line, sources, invented, memory)"
            " values ('station', 'old', '2004-12-05', 'kept', '[]', '[]', '[]')"
        )
    conn.close()
    assert day_breaks(path, "station", "2004-12-05")["old"].late_s == 0.0


def test_saving_a_break_again_keeps_its_place(tmp_path: Path) -> None:
    path = tmp_path / "prep.db"
    first = a_break("a")
    save(path, first)
    save(path, a_break("b"))
    save(path, replace(first, voice_file="a.wav"))
    saved = day_breaks(path, "station", "2004-12-05")
    assert list(saved) == ["a", "b"]
    assert saved["a"].voice_file == "a.wav"
