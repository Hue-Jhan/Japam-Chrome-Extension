"""Debug tool: run the live pipeline over an audio file (any format ffmpeg reads).

    .venv/bin/python -m japam.transcribe_file clip.mp3 [--engine whisper] [--seconds 60]
"""
from __future__ import annotations

import argparse
import subprocess
import time

import numpy as np

from .asr import SAMPLE_RATE, make_engine
from .models import VAD_PATH
from .pipeline import Pipeline


def load_audio(path: str, seconds: float | None = None) -> np.ndarray:
    cmd = ["ffmpeg", "-loglevel", "error", "-i", path]
    if seconds:
        cmd += ["-t", str(seconds)]
    cmd += ["-f", "f32le", "-ac", "1", "-ar", str(SAMPLE_RATE), "-"]
    return np.frombuffer(subprocess.run(cmd, check=True, capture_output=True).stdout, dtype=np.float32)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--engine", default="reazonspeech",
                    help="reazonspeech, whisper-small, kotoba-v2, whisper-turbo, whisper-large")
    ap.add_argument("--seconds", type=float)
    a = ap.parse_args()
    audio = load_audio(a.path, a.seconds)
    p = Pipeline(make_engine(a.engine), str(VAD_PATH))
    t0, total_asr, n = time.time(), 0, 0
    pos = 0
    for i in range(0, len(audio), 1600):
        pos = i / SAMPLE_RATE
        for ev in p.feed(audio[i:i + 1600]):
            if ev["type"] == "line":
                n += 1
                total_asr += ev["asr_ms"]
                print(f"[{pos:6.1f}s {ev['asr_ms']:4d}ms] {ev['ja']}\n{'':15}{ev['romaji']}")
    for ev in p.flush():
        if ev["type"] == "line":
            print(f"[  end  ] {ev['ja']}\n{'':15}{ev['romaji']}")
    print(f"\n{n} lines, avg ASR {total_asr // max(n, 1)} ms, wall {time.time() - t0:.1f}s for {len(audio) / SAMPLE_RATE:.0f}s audio")


if __name__ == "__main__":
    main()
