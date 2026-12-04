"""Throwaway: speak each break with ElevenLabs. Spends credits on the user's account.

Usage: python say_eleven.py PREP_JSON [TAKES]
Reads ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID from the environment (or the Windows user
variables). Writes out/voices/eleven_takeN/break_<log index>.wav. The key is never printed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
import winreg
from pathlib import Path

OUT = Path(__file__).parent / "out"


def setting(name: str) -> str:
    if os.environ.get(name):
        return os.environ[name]
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            return str(winreg.QueryValueEx(key, name)[0])
    except FileNotFoundError:
        raise SystemExit(f"{name} is not set in your Windows user variables") from None


def main() -> None:
    prep = json.loads(Path(sys.argv[1]).read_text("utf-8"))
    takes = int(sys.argv[2]) if len(sys.argv) > 2 else 2
    key, voice = setting("ELEVENLABS_API_KEY"), setting("ELEVENLABS_VOICE_ID")
    model = os.environ.get("ELEVENLABS_MODEL", "eleven_v4")
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=mp3_44100_128"
    print(f"{takes * sum(len(b['eleven_line']) for b in prep['breaks'])} characters to be sent")
    for take in range(1, takes + 1):
        label = os.environ.get("TAKE_LABEL", "eleven")
        folder = OUT / "voices" / f"{label}_take{take}"
        folder.mkdir(parents=True, exist_ok=True)
        for item in prep["breaks"]:
            body = json.dumps({"text": item["eleven_line"], "model_id": model}).encode()
            headers = {"xi-api-key": key, "Content-Type": "application/json"}
            request = urllib.request.Request(url, data=body, headers=headers)
            try:
                audio = urllib.request.urlopen(request, timeout=120).read()
            except urllib.error.HTTPError as error:
                detail = error.read().decode("utf-8", "replace")[:400]
                raise SystemExit(f"ElevenLabs said HTTP {error.code}: {detail}") from None
            mp3 = folder / f"break_{item['song']}.mp3"
            mp3.write_bytes(audio)
            wav = mp3.with_suffix(".wav")
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(mp3), str(wav)], check=True)
            print(f"take {take}, break {item['song']}: saved")


if __name__ == "__main__":
    main()
