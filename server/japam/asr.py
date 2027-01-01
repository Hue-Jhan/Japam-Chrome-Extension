"""Speech-to-text engines. Each has transcribe(samples: float32 16 kHz mono) -> str."""
from __future__ import annotations

import os

import numpy as np

SAMPLE_RATE = 16000
THREADS = max(2, min(8, (os.cpu_count() or 4) // 2))


class ReazonSpeechEngine:
    name = "reazonspeech"

    def __init__(self):
        import sherpa_onnx

        from .models import ensure_reazonspeech, reazon_files

        ensure_reazonspeech()
        f = reazon_files()
        self.rec = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(f["encoder"]), decoder=str(f["decoder"]), joiner=str(f["joiner"]),
            tokens=str(f["tokens"]), num_threads=THREADS, sample_rate=SAMPLE_RATE,
            feature_dim=80, decoding_method="greedy_search",
        )

    def transcribe(self, samples: np.ndarray) -> str:
        s = self.rec.create_stream()
        s.accept_waveform(SAMPLE_RATE, samples)
        self.rec.decode_stream(s)
        return s.result.text.strip()


# Phrases Whisper invents on music/silence (trained on YouTube outros).
WHISPER_HALLUCINATIONS = ("ご視聴ありがとうございました", "チャンネル登録", "おやすみなさい。", "字幕", "ありがとうございました。")


class WhisperEngine:
    def __init__(self, repo: str, name: str = "whisper", opts: dict | None = None):
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:  # pragma: no cover
            raise RuntimeError("faster-whisper not installed (pip install faster-whisper)") from e
        self.name = name
        self.opts = opts or {}
        # Already downloaded -> load strictly offline (no "is there a newer revision?" call home).
        offline = engine_installed(name) if name in ENGINES else False
        self.model = WhisperModel(repo, device="cpu", compute_type="int8", cpu_threads=THREADS,
                                  local_files_only=offline)

    def transcribe(self, samples: np.ndarray) -> str:
        segs, _ = self.model.transcribe(
            samples, language="ja", beam_size=1, vad_filter=False,
            condition_on_previous_text=False, without_timestamps=True, **self.opts,
        )
        text = "".join(s.text for s in segs if s.no_speech_prob < 0.6).strip()
        if any(h in text for h in WHISPER_HALLUCINATIONS):
            return ""
        return text

    def transcribe_timed(self, samples: np.ndarray) -> list[tuple[float, float, str]]:
        """One pass over up to ~30 s of audio -> [(start_s, end_s, text)].
        Whisper pads every call to 30 s, so packing many lines into one call is ~10x cheaper."""
        segs, _ = self.model.transcribe(
            samples, language="ja", beam_size=1, vad_filter=False,
            condition_on_previous_text=False, without_timestamps=False, **self.opts,
        )
        out = []
        for s in segs:
            text = s.text.strip()
            if s.no_speech_prob >= 0.6 or not text or any(h in text for h in WHISPER_HALLUCINATIONS):
                continue
            out.append((s.start, s.end, text))
        return out


# id -> (label, speed hint, whisper repo or None for ReazonSpeech, approx download)
# accuracy: 1-5 (judged on Japanese dialogue); speed: measured x real time on an i7-13620H, ahead mode
ENGINES: dict[str, dict] = {
    "whisper-turbo": {"label": "Whisper turbo", "hint": "Best balance. Catches everything, adds punctuation.",
                      "repo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo", "size": "1.6 GB", "accuracy": 5, "speed": "3.2×", "ram": "2.1 GB"},
    "kotoba-v2": {"label": "Kotoba-Whisper v2", "hint": "Whisper distilled on Japanese. Slower, a bit worse here.",
                  "repo": "kotoba-tech/kotoba-whisper-v2.0-faster", "size": "1.5 GB", "accuracy": 4, "speed": "2.6×", "ram": "1.9 GB"},
    "whisper-large": {"label": "Whisper large-v3", "hint": "Strongest on paper. May not keep up with playback.",
                      "repo": "Systran/faster-whisper-large-v3", "size": "3 GB", "accuracy": 5, "speed": "slow", "ram": "3.7 GB"},
    "whisper-small": {"label": "Whisper small", "hint": "Light, but misreads a lot.",
                      "repo": "Systran/faster-whisper-small", "size": "480 MB", "accuracy": 2, "speed": "~2×", "ram": "0.8 GB"},
    "reazonspeech": {"label": "ReazonSpeech", "hint": "Instant. Good kanji, but silently skips some speech.",
                     "repo": None, "size": "150 MB", "accuracy": 3, "speed": "26×", "ram": "0.5 GB"},
}
ALIASES = {"whisper": "whisper-turbo", "kotoba": "kotoba-v2", "turbo": "whisper-turbo"}


def ram_gb(engine_id: str) -> float:
    return float(ENGINES[engine_id]["ram"].split()[0])


def mem_available_gb() -> float:
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1048576
    except OSError:
        pass
    return 99.0


HEADROOM_GB = 1.5  # always leave this much for the browser & desktop


def engine_installed(engine_id: str) -> bool:
    repo = ENGINES[engine_id]["repo"]
    if repo is None:
        from .models import reazon_files
        return all(p.exists() for p in reazon_files().values())
    try:
        from huggingface_hub import try_to_load_from_cache
        return isinstance(try_to_load_from_cache(repo, "model.bin"), str)
    except Exception:
        return False


def make_engine(engine_id: str):
    engine_id = ALIASES.get(engine_id, engine_id)
    if engine_id not in ENGINES:
        raise ValueError(f"unknown engine {engine_id!r}; choose from {', '.join(ENGINES)}")
    repo = ENGINES[engine_id]["repo"]
    eng = ReazonSpeechEngine() if repo is None else WhisperEngine(repo, engine_id, ENGINES[engine_id].get("opts"))
    eng.name = engine_id
    return eng


class EngineManager:
    """Holds the active engine. Switching frees the old model *before* loading the new one, so only one
    Whisper model is ever in RAM (two of them can exceed what a 16 GB laptop has free)."""

    @classmethod
    def lazy(cls, engine_id: str, factory=make_engine) -> "EngineManager":
        """Nothing in RAM until the first transcription (listing favourites etc. stays light)."""
        class _Name:
            name = engine_id
        mgr = cls(_Name(), factory)
        mgr.engine = None
        mgr._batched = ENGINES[engine_id]["repo"] is not None
        return mgr

    def __init__(self, engine, factory=make_engine):
        import threading

        self.engine, self.factory = engine, factory
        self.lock = threading.Lock()
        self.loading: str | None = None
        self.error: str | None = None
        self.on_switch: list = []
        self._live = None
        self._locks: dict[int, object] = {}
        self._ready = threading.Event()
        self._ready.set()
        self._batched = hasattr(engine, "transcribe_timed")
        self._name = engine.name

    @property
    def name(self) -> str:
        return self._name  # stays valid while the engine slot is empty mid-switch

    def _locked(self):
        import threading

        self._ready.wait()            # during a switch, callers wait for the new model
        with self.lock:
            if self.engine is None:   # not loaded yet / unloaded while idle: bring it in
                name = self._name
                if name in ENGINES and ram_gb(name) > mem_available_gb() - HEADROOM_GB:
                    self.error = (f"Not enough free RAM for {ENGINES[name]['label']} ({ram_gb(name):.1f} GB needed, "
                                  f"{mem_available_gb():.1f} GB free), using ReazonSpeech instead.")
                    name = self._name = "reazonspeech"
                    self._batched = False
                self.engine = self.factory(name)
            eng = self.engine
        return eng, self._locks.setdefault(id(eng), threading.Lock())

    @property
    def loaded(self) -> bool:
        return self.engine is not None

    def unload(self) -> bool:
        """Free the model(s) from RAM; they reload by themselves on the next transcription."""
        import gc
        with self.lock:
            if self.engine is None and self._live is None:
                return False
            eng = self.engine
            if eng is not None:
                lock = self._locks.pop(id(eng), None)
                if lock and not lock.acquire(timeout=0.1):
                    return False      # mid-pass: try again later
                if lock:
                    lock.release()
            self.engine = eng = None
            if self._live is not None:
                self._live.unload()
                self._live = None
        gc.collect()
        try:
            __import__("ctypes").CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass
        return True

    def transcribe(self, samples):
        eng, lock = self._locked()
        with lock:
            return eng.transcribe(samples)

    @property
    def batched(self) -> bool:
        return self._batched

    def transcribe_timed(self, samples):
        eng, lock = self._locked()
        if not hasattr(eng, "transcribe_timed"):
            return []  # stale call from a lane that started before a switch to a non-Whisper model
        with lock:
            return eng.transcribe_timed(samples)

    @property
    def live(self):
        """Engine for live mode and instant drafts. Whisper takes ~9 s per line on CPU, which is useless
        live, so this is ReazonSpeech whatever is selected for ahead mode."""
        if not self.batched:
            return self
        if self._live is None:
            self._live = EngineManager(ReazonSpeechEngine())
        return self._live

    def status(self) -> dict:
        return {"active": self.name, "loading": self.loading, "error": self.error, "loaded": self.loaded,
                "free_gb": round(mem_available_gb(), 1),
                "engines": [{"id": k, **{f: v[f] for f in ("label", "hint", "size", "accuracy", "speed", "ram")},
                             "installed": engine_installed(k)} for k, v in ENGINES.items()]}

    def switch(self, engine_id: str) -> None:
        import gc
        import threading

        engine_id = ALIASES.get(engine_id, engine_id)
        if engine_id not in ENGINES:
            raise ValueError(f"unknown engine {engine_id!r}")
        if self.loading or engine_id == self.name:
            return
        # Refuse models that don't fit: a model that pushes the machine into swap freezes everything.
        freed = ram_gb(self.name) if (self.loaded and self.name in ENGINES) else 0.0
        free = mem_available_gb() + freed
        if ram_gb(engine_id) > free - HEADROOM_GB:
            self.error = (f"Not enough free RAM for {ENGINES[engine_id]['label']}: it needs "
                          f"{ram_gb(engine_id):.1f} GB, about {max(0.0, free - HEADROOM_GB):.1f} GB is available. "
                          f"Close some tabs/apps or pick a smaller model.")
            return
        self.loading, self.error = engine_id, None

        def load():
            old = self.engine
            old_id = self._name
            try:
                self._ready.clear()
                lock = self._locks.get(id(old)) if old is not None else None
                if lock:
                    with lock:          # let the old model finish its current pass…
                        pass
                self._locks.pop(id(old), None)
                self.engine = old = None  # …then free it before loading the new one
                gc.collect()
                try:  # hand the freed pages back to the OS (glibc keeps them otherwise)
                    __import__("ctypes").CDLL("libc.so.6").malloc_trim(0)
                except Exception:
                    pass
                try:
                    new = self.factory(engine_id)
                except Exception as e:
                    self.error = f"{engine_id}: {e}"
                    new = self.factory(old_id)  # fall back to what we had
                self.engine = new
                self._name = new.name
                self._batched = hasattr(new, "transcribe_timed")
                if not self._batched:
                    self._live = None  # ReazonSpeech itself is active: drop the extra draft copy
            finally:
                self._ready.set()
                self.loading = None
            for cb in self.on_switch:
                cb()

        threading.Thread(target=load, daemon=True).start()
