import wave
from pathlib import Path

import numpy as np
import pytest

from japam.models import VAD_PATH, reazon_files

pytestmark = pytest.mark.skipif(not all(p.exists() for p in reazon_files().values()),
                                reason="models not downloaded (run ./start.sh once)")


@pytest.fixture(scope="module")
def pipeline_factory():
    from japam.asr import ReazonSpeechEngine
    from japam.pipeline import Pipeline
    eng = ReazonSpeechEngine()
    return lambda: Pipeline(eng, str(VAD_PATH))


def run(p, audio):
    ev = []
    for i in range(0, len(audio), 1600):
        ev += p.feed(audio[i:i + 1600])
    return ev + p.flush()


def test_speech_produces_line_with_tokens(pipeline_factory):
    w = wave.open(str(Path(__file__).parent / "fixtures/speech.wav"))
    audio = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    ev = run(pipeline_factory(), audio)
    assert ev[0]["type"] == "speech_start"
    lines = [e for e in ev if e["type"] == "line"]
    assert lines and lines[0]["romaji"] and lines[0]["tokens"]
    assert lines[0]["asr_ms"] < 2000


def test_silence_and_noise_produce_no_lines(pipeline_factory):
    rng = np.random.default_rng(0)
    audio = np.concatenate([np.zeros(16000 * 3), rng.normal(0, 0.01, 16000 * 3)]).astype(np.float32)
    assert [e for e in run(pipeline_factory(), audio) if e["type"] == "line"] == []
