"""Record a stretch of one day's log through the real player (session.liq), voice tracks on.

Usage (RetroStation's venv): python listen.py DAY_JSON PREP_JSON TAKES_DIR OUT_MP3
A stand-in backend serves the log items; the database is only read and nothing of the live
station is touched. Liners are not part of this: it plays songs and voice tracks only.
TAKES_DIR holds break_<log index>.wav. The recording runs in real time.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

APP = "D:/PythonStuff/RetroStation"  # the main checkout, whose .env names the database
ROOT = Path(__file__).resolve().parents[2]  # this worktree: its backend and player
sys.path.insert(0, str(ROOT))
OUT = Path(__file__).resolve().parent / "out"
ENGINE = "D:/liquidsoap/liquidsoap-spike.exe"
HARBOR = 18766


def main() -> None:
    day_json, prep_json, takes, target = (Path(a).resolve() for a in sys.argv[1:5])
    prep = json.loads(prep_json.read_text("utf-8"))
    day = date.fromisoformat(prep["replay"][:10])
    os.chdir(APP)
    from backend.config import Settings
    from backend.db.repositories.playable_schedule import PgPlayableScheduleRepository
    from backend.domain.streaming import StreamTiming
    from backend.services.streaming.payload import item_payload
    from backend.services.streaming.voice_tracks import FolderVoiceTracks
    from experiments.dj.render import trimmed_voice

    url = Settings().database_url.replace("postgresql+psycopg", "postgresql")
    with psycopg.connect(url, row_factory=dict_row) as conn:
        conn.read_only = True
        query = "select id from stations where call_letters = %s"
        station = conn.execute(query, ("WZOR",)).fetchone()
        assert station is not None
        items = PgPlayableScheduleRepository(conn).get_day(station["id"], day)

    voices = OUT / "dj_voice"
    folder = voices / str(station["id"])
    folder.mkdir(parents=True, exist_ok=True)
    for spoken in prep["breaks"]:
        item = items[spoken["song"]]
        trimmed_voice(takes / f"break_{spoken['song']}.wav", folder / f"{item.event_id}.wav")
        about = json.dumps(
            {"vocals_at_s": spoken["vocals_at_s"], "after_s": spoken.get("after_s", 0.0)}
        )
        (folder / f"{item.event_id}.json").write_text(about, "utf-8")

    first, last = prep["log_index"]
    tracks = FolderVoiceTracks(voices)
    served: list[dict[str, object]] = []
    for item in items[first : last + 1]:
        if item.file is None:
            continue
        payload = item_payload(len(served), item, 0, StreamTiming())
        annotations = dict(payload.annotations)
        voice = tracks.for_song(station["id"], item) if served else None
        if voice:
            annotations.update(voice.annotations())
        print(f"{item.title}: {'VOICE' if voice else 'no voice'}", flush=True)
        served.append({"path": payload.path, "annotations": annotations})

    record(served, target)


def record(served: list[dict[str, object]], target: Path) -> None:
    class Stub(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            seq = int(self.path.rsplit("/", 1)[1])
            self.send_response(200 if seq < len(served) else 410)
            self.end_headers()
            if seq < len(served):
                self.wfile.write(json.dumps(served[seq]).encode())

        def do_POST(self) -> None:
            self.send_response(204)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    filler = OUT / "filler.wav"
    silence = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
    subprocess.run([*silence, "-t", "2", str(filler)], check=True)
    env = dict(
        os.environ,
        SESSION_ID="dj",
        HARBOR_PORT=str(HARBOR),
        BACKEND_URL=f"http://127.0.0.1:{server.server_port}",
        SESSION_TOKEN="listen",
        FILLER=str(filler),
        INTRO_SFX="",
        NO_CLIENT_EXIT_S="60",
    )
    script = ROOT / "backend" / "playout" / "session.liq"
    with (OUT / "listen.log").open("w", encoding="utf-8") as log:
        # cwd=OUT keeps the engine's script cache out of the repository.
        engine = subprocess.Popen(
            [ENGINE, str(script)], cwd=OUT, env=env, stdout=log, stderr=subprocess.STDOUT
        )
        try:
            capture(f"http://127.0.0.1:{HARBOR}/stream", target)
        finally:
            engine.kill()
            server.shutdown()


def capture(url: str, target: Path) -> None:
    for _ in range(600):
        try:
            stream = urllib.request.urlopen(url, timeout=30)
            break
        except OSError:
            time.sleep(0.2)
    else:
        raise SystemExit("the player never opened its stream")
    with stream, target.open("wb") as out:
        try:
            while chunk := stream.read(16384):
                out.write(chunk)
        except OSError as ended:
            print(f"stream ended: {ended}")
    print(f"{target} {target.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
