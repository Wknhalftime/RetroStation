"""Throwaway: speak each break line with Kokoro. Run with out/venv's python.

Usage: python say.py PREP_JSON VOICE [VOICE ...]
Writes out/voices/<voice>/break_<log index>.wav.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy
import soundfile
from kokoro_onnx import Kokoro

OUT = Path(__file__).parent / "out"


def breath(rate: int, dtype: numpy.dtype) -> numpy.ndarray:
    """A soft in-breath: band-limited noise that swells and stops."""
    size = int(0.28 * rate)
    spectrum = numpy.fft.rfft(numpy.random.default_rng(7).standard_normal(size))
    hz = numpy.fft.rfftfreq(size, 1 / rate)
    spectrum *= numpy.exp(-(((hz - 1800) / 1300) ** 2))
    noise = numpy.fft.irfft(spectrum, size)
    swell = numpy.sin(numpy.linspace(0, numpy.pi, size) ** 1.3 / numpy.pi**0.3) ** 2
    return (0.045 * swell * noise / numpy.abs(noise).max()).astype(dtype)


def speak(kokoro: Kokoro, voice: object, phrases: list, speed: float = 1.05) -> tuple:
    """Speak phrase by phrase, so each pause is the one the prep asks for."""
    parts: list = []
    rate = 24000  # Kokoro's output rate
    for text, pause_s in phrases:
        if text == "<breath>":  # never first, so the rate and dtype are known
            parts.append(breath(rate, parts[0].dtype))
            parts.append(numpy.zeros(int(pause_s * rate), dtype=parts[0].dtype))
            continue
        samples, rate = kokoro.create(text, voice=voice, speed=speed, lang="en-us")
        loud = numpy.flatnonzero(numpy.abs(samples) > 0.01)
        parts.append(samples[loud[0] : loud[-1] + int(0.06 * rate)])
        parts.append(numpy.zeros(int(pause_s * rate), dtype=samples.dtype))
    return numpy.concatenate(parts), rate


def main() -> None:
    prep = json.loads(Path(sys.argv[1]).read_text("utf-8"))
    kokoro = Kokoro(str(OUT / "kokoro/kokoro-v1.0.onnx"), str(OUT / "kokoro/voices-v1.0.bin"))
    for voice in sys.argv[2:]:
        folder = OUT / "voices" / voice
        folder.mkdir(parents=True, exist_ok=True)
        for item in prep["breaks"]:
            samples, rate = speak(kokoro, voice, item["phrases"])
            soundfile.write(folder / f"break_{item['song']}.wav", samples, rate)
            print(voice, item["song"], f"{len(samples) / rate:.1f}s")


if __name__ == "__main__":
    main()
