"""Read-only: one station day's log, with resolved files and cues, as JSON.

Usage (RetroStation's venv): python pull.py OUT_JSON [CALL_LETTERS] [YYYY-MM-DD]
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

APP = "D:/PythonStuff/RetroStation"  # the main checkout, whose .env names the database
sys.path.insert(0, APP)


def main() -> None:
    target = Path(sys.argv[1]).resolve()
    call_letters = sys.argv[2] if len(sys.argv) > 2 else "WZOR"
    day = date.fromisoformat(sys.argv[3] if len(sys.argv) > 3 else "2004-12-04")
    os.chdir(APP)
    from backend.config import Settings
    from backend.db.repositories.playable_schedule import PgPlayableScheduleRepository

    url = Settings().database_url.replace("postgresql+psycopg", "postgresql")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        conn.read_only = True
        query = "select id from stations where call_letters = %s"
        station = conn.execute(query, (call_letters,)).fetchone()
        if station is None:
            raise SystemExit(f"no station {call_letters}")
        items = PgPlayableScheduleRepository(conn).get_day(station["id"], day)

    plays = []
    for index, item in enumerate(items):
        file = item.file
        cues = file.cues if file else None
        points = None
        if cues:
            points = [cues.cue_in_ms, cues.cue_out_ms, cues.fade_out_ms]
            points += [cues.start_next_ms, cues.gain_db]
        plays.append(
            {
                "i": index,
                "event_id": str(item.event_id),
                "station_id": str(station["id"]),
                "at": item.logged_at.strftime("%H:%M"),
                "artist": item.artist,
                "title": item.title,
                "path": file.path if file else None,
                "duration_ms": file.duration_ms if file else None,
                "ending": str(file.ending) if file and file.ending else None,
                "cues": points,
            }
        )
    target.write_text(json.dumps(plays, indent=1), "utf-8")
    print(f"{len(plays)} plays, {sum(1 for p in plays if p['path'])} with files")


if __name__ == "__main__":
    main()
