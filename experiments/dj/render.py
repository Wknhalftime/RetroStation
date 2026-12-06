"""Throwaway practice render: a stretch of the log as one MP3, with talk-over breaks.

Usage: python render.py DAY_JSON PREP_JSON [VOICE_DIR]
VOICE_DIR may hold break_<log index>.wav files; a missing one is spoken by the Windows
placeholder voice. Music files are only read.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

OUT = Path(__file__).parent / "out"
LEAD_S = 1.5  # the voice starts this long before its song
DUCK_DB = -9.0
RAMP_S = 0.4
CLEAR_S = 0.3  # voice must end this long before the vocals


def voice_ends_s(length_s: float, after_s: float) -> float:
    """How far into its song a break ends. ``after_s`` 0 is the usual lead-in."""
    return after_s + length_s if after_s > 0 else length_s - LEAD_S


def run(args: list[str]) -> str:
    done = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", check=False)
    if done.returncode != 0:
        raise RuntimeError(f"{args[0]} failed: {done.stderr[-2000:]}")
    return done.stdout + done.stderr


def duration(path: Path) -> float:
    probe = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0"]
    return float(run([*probe, str(path)]).strip())


def placeholder_voice(line: str, wav: Path) -> None:
    text = wav.with_suffix(".txt")
    text.write_text(line, "utf-8")
    command = (
        "Add-Type -AssemblyName System.Speech;"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.Rate = 1;"
        f"$s.SetOutputToWaveFile('{wav}');"
        f"$s.Speak((Get-Content -Raw -Encoding UTF8 '{text}')); $s.Dispose()"
    )
    run(["powershell", "-NoProfile", "-Command", command])


def trimmed_voice(raw: Path, wav: Path) -> None:
    """Cut leading and trailing silence and level the voice to -16 LUFS."""
    edge = "silenceremove=start_periods=1:start_threshold=-50dB"
    radio = "highpass=f=80,acompressor=threshold=-20dB:ratio=3:attack=5:release=120"
    chain = f"{edge},areverse,{edge},areverse,{radio},loudnorm=I=-16:TP=-2:LRA=7"
    run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-af", chain, "-ar", "44100", str(wav)])


def duck(start: float, end: float) -> str:
    low = 10 ** (DUCK_DB / 20)
    env = f"clip((t-{start - RAMP_S})/{RAMP_S},0,1)*clip(({end + RAMP_S}-t)/{RAMP_S},0,1)"
    return f"volume=eval=frame:volume='1-{1 - low:.4f}*{env}'"


def main() -> None:
    day = json.loads(Path(sys.argv[1]).read_text("utf-8"))
    prep = json.loads(Path(sys.argv[2]).read_text("utf-8"))
    voices = Path(sys.argv[3]) if len(sys.argv) > 3 else None
    OUT.mkdir(exist_ok=True)
    breaks = {b["song"]: b for b in prep["breaks"]}
    first, last = prep["log_index"]
    inputs: list[str] = []
    graph: list[str] = []
    labels: list[str] = []
    clock = 0.0

    def add(path: Path | str, filters: str, at: float) -> None:
        number = len(labels)
        inputs.extend(["-i", str(path)])
        delay = f"adelay={int(at * 1000)}:all=1"
        graph.append(f"[{number}:a]{filters},{delay}[a{number}]")
        labels.append(f"[a{number}]")

    stereo = "aresample=44100,aformat=channel_layouts=stereo"
    spoken_wavs: dict[int, tuple[Path, float]] = {}
    for index, item in breaks.items():
        given = voices / f"break_{index}.wav" if voices else None
        raw = given if given and given.exists() else OUT / f"raw_{index}.wav"
        if raw != given:
            placeholder_voice(item["line"], raw)
        voice = OUT / f"voice_{index}.wav"
        trimmed_voice(raw, voice)
        end = duration(voice) - LEAD_S  # seconds into the song
        spare = item["vocals_at_s"] - day[index]["cues"][0] / 1000 - end
        verdict = "fits" if spare >= CLEAR_S else "TOO LONG, left out"
        print(f"{item['title']}: voice ends {end:.1f}s into song, spare {spare:.1f}s, {verdict}")
        if spare >= CLEAR_S:
            spoken_wavs[index] = (voice, end)

    for index in range(first, last + 1):
        song = day[index]
        cue_in, cue_out, fade_out, start_next, gain = song["cues"]
        span = (cue_out - cue_in) / 1000
        step = span - start_next / 1000
        filters = f"{stereo},atrim={cue_in / 1000}:{cue_out / 1000},asetpts=PTS-STARTPTS"
        filters += f",volume={gain}dB"
        if fade_out:
            filters += f",afade=t=out:st={span - fade_out / 1000}:d={fade_out / 1000}"
        if index in spoken_wavs:
            voice, end = spoken_wavs[index]
            filters += "," + duck(-LEAD_S, end)
            stamp = clock - LEAD_S
            print(f"{song['title']}: break starts at {int(stamp // 60)}:{stamp % 60:04.1f}")
            add(voice, f"{stereo},volume=-2dB", stamp)
        if index + 1 in spoken_wavs:
            filters += "," + duck(step - LEAD_S, span)
        add(song["path"], filters, clock)
        clock += step

    mix = "".join(labels) + f"amix=inputs={len(labels)}:normalize=0:duration=longest"
    graph.append(mix + ",alimiter=limit=0.8:level=false[out]")
    target = OUT / "practice_01.mp3"
    encode = ["-map", "[out]", "-b:a", "192k", str(target)]
    run(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", ";".join(graph), *encode])
    print(f"{target} {duration(target) / 60:.1f} min {target.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
