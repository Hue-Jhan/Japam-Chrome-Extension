"""Audio frames -> VAD segments -> (optionally) ASR -> line events."""
from __future__ import annotations

import time

import numpy as np

from .asr import SAMPLE_RATE
from .text import romaji_line, tokenize_line

STRIP = str.maketrans("", "", "［］[]")
PUNCT_ONLY = set("。、！？!?…・ 　「」『』〜ー.,")


def clean(ja: str) -> str:
    ja = ja.translate(STRIP).strip()
    return "" if not ja or set(ja) <= PUNCT_ONLY else ja


def make_line(ja: str, t0: float, t1: float, asr_ms: int, line_id=None) -> dict:
    tokens = tokenize_line(ja)
    return {"type": "line", "id": line_id, "ja": ja, "romaji": romaji_line(tokens), "tokens": tokens,
            "asr_ms": asr_ms, "dur": round(t1 - t0, 2), "t0": round(t0, 2), "t1": round(t1, 2)}


class Pipeline:
    """With an engine: emits speech_start / speech_end / line events.
    Without one (engine=None): emits {"type": "segment", "t0", "samples"} for the caller to recognise."""

    def __init__(self, engine, vad_model: str, *, threshold: float = 0.5, min_silence: float = 0.3,
                 min_speech: float = 0.25, max_speech: float = 8.0, offset: float = 0.0):
        import sherpa_onnx

        cfg = sherpa_onnx.VadModelConfig()
        cfg.silero_vad.model = vad_model
        cfg.silero_vad.threshold = threshold
        cfg.silero_vad.min_silence_duration = min_silence
        cfg.silero_vad.min_speech_duration = min_speech
        cfg.silero_vad.max_speech_duration = max_speech
        cfg.silero_vad.window_size = 512
        cfg.sample_rate = SAMPLE_RATE
        self.vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)
        self.engine = engine
        self.window = 512
        self.buf = np.zeros(0, dtype=np.float32)
        self.in_speech = False
        self.next_id = 1
        self.offset = offset  # media time (s) of the first sample fed

    def feed(self, samples: np.ndarray) -> list[dict]:
        """Accept float32 16 kHz mono samples, return events."""
        self.buf = np.concatenate([self.buf, samples.astype(np.float32, copy=False)])
        events: list[dict] = []
        while len(self.buf) >= self.window:
            self.vad.accept_waveform(self.buf[: self.window])
            self.buf = self.buf[self.window:]
            speaking = self.vad.is_speech_detected()
            if speaking and not self.in_speech and self.engine is not None:
                events.append({"type": "speech_start"})
            self.in_speech = speaking
            events.extend(self._drain())
        return events

    def flush(self) -> list[dict]:
        self.vad.flush()
        self.in_speech = False
        return self._drain()

    def _drain(self) -> list[dict]:
        events = []
        while not self.vad.empty():
            seg = np.array(self.vad.front.samples, dtype=np.float32)
            t0 = self.offset + self.vad.front.start / SAMPLE_RATE
            self.vad.pop()
            if self.engine is None:
                events.append({"type": "segment", "t0": t0, "samples": seg})
                continue
            clock = time.perf_counter()
            ja = clean(self.engine.transcribe(seg))
            asr_ms = int((time.perf_counter() - clock) * 1000)
            if not ja:
                events.append({"type": "speech_end"})
                continue
            events.append(make_line(ja, t0, t0 + len(seg) / SAMPLE_RATE, asr_ms, self.next_id))
            self.next_id += 1
        return events
