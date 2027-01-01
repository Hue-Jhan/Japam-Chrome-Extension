"""Ahead mode: transcribe a video's own media URL (mp4 / HLS m3u8) ahead of the playhead.

Two lanes read the media independently:

* the **final** lane runs the selected model through the episode at whatever speed it manages
  (a strong Whisper on CPU may be slower than playback: press Start, wait a bit, then watch);
  it only jumps when the viewer seeks somewhere it hasn't covered.
* the **draft** lane (only for Whisper models) keeps the ~minute around the playhead covered with
  instant ReazonSpeech lines, so there's always something on screen. Final lines replace drafts.
"""
from __future__ import annotations

import logging
import threading
import time

import numpy as np

from .asr import SAMPLE_RATE
from .media import PcmStream
from .pipeline import Pipeline, clean, make_line

log = logging.getLogger("japam")
CHUNK = 3200            # samples per read (0.2 s)
BATCH_SECONDS = 22.0    # speech packed into one Whisper pass (it pads every call to 30 s)
FINAL_WINDOW = 3600.0   # the final lane may run this far past the playhead (= the whole episode)
DRAFT_WINDOW = 60.0     # the draft lane stays this far ahead


class Lane:
    def __init__(self, job: "AheadJob", kind: str):
        self.job, self.kind = job, kind
        self.gen = 0
        self.stream: PcmStream | None = None
        self.ranges: list[list[float]] = []
        self.running = False
        self.error: str | None = None
        self.started = 0.0          # wall clock of the current run
        self.run_from = 0.0         # media time the current run started at
        self.first_audio = threading.Event()

    @property
    def window(self) -> float:
        return FINAL_WINDOW if self.kind == "final" else DRAFT_WINDOW

    def start(self, pos: float) -> None:
        with self.job.lock:
            self.gen += 1
            gen = self.gen
            self._kill()
            self.running, self.error = True, None
            self.ranges.append([pos, pos])
            self.first_audio.clear()
        threading.Thread(target=self._run, args=(gen, pos), daemon=True, name=f"ahead-{self.kind}").start()

    def stop(self) -> None:
        with self.job.lock:
            self.gen += 1
            self._kill()
            self.running = False

    def covers(self, t: float, slack: float) -> bool:
        for i, (s, e) in enumerate(self.ranges):
            active = self.running and i == len(self.ranges) - 1
            if s - 0.5 <= t <= e + (slack if active else 0.5):
                return True
        return False

    def end_at(self, t: float) -> float | None:
        """End of the span the viewer is in, or, if they've overtaken the running span, its end
        (so the UI can say "best model at 0:12" instead of nothing)."""
        hit = next((e for s, e in self.ranges if s - 0.5 <= t <= e + 0.5), None)
        if hit is None and self.running and self.ranges and self.ranges[-1][0] - 0.5 <= t:
            return self.ranges[-1][1]
        return hit

    def speed(self) -> float | None:
        """Media seconds transcribed per wall second in the current run."""
        if not self.running or not self.ranges:
            return None
        wall = time.time() - self.started
        done = self.ranges[-1][1] - self.run_from
        return round(done / wall, 2) if wall > 5 and done > 0 else None

    def _kill(self) -> None:
        if self.stream:
            self.stream.kill()
        self.stream = None

    def _run(self, gen: int, pos: float) -> None:
        job = self.job
        try:
            stream = PcmStream(job.url, job.headers, pos)
        except Exception as e:
            log.warning("%s lane could not open the stream: %s", self.kind, e)
            with job.lock:
                if gen == self.gen:
                    self.running, self.error = False, str(e)[:300]
            self.first_audio.set()
            return
        with job.lock:
            if gen != self.gen:
                stream.kill()
                return
            self.stream = stream
            self.ranges[-1] = [stream.start, stream.start]
            self.run_from, self.started = stream.start, time.time()
            if stream.duration:
                job.duration = stream.duration
        start = stream.start
        vad = Pipeline(None, job.vad_path, offset=start)
        pending: list[dict] = []   # VAD segments waiting for a batched (Whisper) pass
        read = 0
        while gen == self.gen:
            while start + read / SAMPLE_RATE > job.playhead + self.window and gen == self.gen:
                time.sleep(0.5)    # paced: ffmpeg just blocks meanwhile
            buf = stream.read(CHUNK * 4)
            if not buf:
                break
            self.first_audio.set()
            samples = np.frombuffer(buf, dtype="<f4")
            read += len(samples)
            pending += [e for e in vad.feed(samples) if e["type"] == "segment"]
            pending = self._recognise(gen, pending, start + read / SAMPLE_RATE, final=False)
        if gen != self.gen:
            return
        pending += [e for e in vad.flush() if e["type"] == "segment"]
        self._recognise(gen, pending, start + read / SAMPLE_RATE, final=True)
        rc, err = stream.wait()
        with job.lock:
            if gen != self.gen:
                return
            self.running = False
            if read == 0 or (err and job.duration and start + read / SAMPLE_RATE < job.duration - 5):
                self.error = (err or f"ffmpeg exited {rc}")[:300]
                log.warning("%s lane stopped at %.0fs: %s", self.kind, start + read / SAMPLE_RATE, self.error)
        self.first_audio.set()

    def _engine(self):
        return self.job.engine if self.kind == "final" else self.job.engine.live

    def _recognise(self, gen: int, pending: list[dict], decoded_to: float, final: bool) -> list[dict]:
        """Turn VAD segments into lines. Returns segments still waiting for a batch."""
        engine = self._engine()
        if not engine.batched:
            for seg in pending:
                if gen != self.gen:
                    return []
                clock = time.perf_counter()
                ja = clean(engine.transcribe(seg["samples"]))
                ms = int((time.perf_counter() - clock) * 1000)
                t1 = seg["t0"] + len(seg["samples"]) / SAMPLE_RATE
                self.job._add(self, gen, [make_line(ja, seg["t0"], t1, ms)] if ja else [], decoded_to)
            if not pending:
                self.job._add(self, gen, [], decoded_to)
            return []
        # Whisper: pack ~BATCH_SECONDS of speech into one pass.
        total = sum(len(s["samples"]) for s in pending) / SAMPLE_RATE
        if not pending or (total < BATCH_SECONDS and not final):
            self.job._add(self, gen, [], pending[0]["t0"] if pending else decoded_to)
            return pending
        gap = np.zeros(int(0.25 * SAMPLE_RATE), dtype=np.float32)
        parts, spans, at = [], [], 0.0   # spans: (concat_start, concat_end, media_t0)
        for seg in pending:
            d = len(seg["samples"]) / SAMPLE_RATE
            spans.append((at, at + d, seg["t0"]))
            parts += [seg["samples"], gap]
            at += d + len(gap) / SAMPLE_RATE
        audio = np.concatenate(parts)

        def media(t: float) -> float:
            for cs, ce, m0 in spans:
                if t < ce:
                    return m0 + max(0.0, t - cs)
            cs, ce, m0 = spans[-1]
            return m0 + (ce - cs)

        clock = time.perf_counter()
        timed = engine.transcribe_timed(audio)
        ms = int((time.perf_counter() - clock) * 1000)
        lines = []
        for s, e, text in timed:
            ja = clean(text)
            if ja:
                t0, t1 = media(s), media(max(s + 0.3, e - 0.05))
                lines.append(make_line(ja, t0, max(t1, t0 + 0.5), ms // max(1, len(timed))))
        span_end = pending[-1]["t0"] + len(pending[-1]["samples"]) / SAMPLE_RATE
        # drafts out, final lines in, in one step, so a poll never sees the gap in between
        self.job._add(self, gen, lines, decoded_to, replace=(pending[0]["t0"] - 0.1, span_end + 0.1))
        return []


class AheadJob:
    def __init__(self, url: str, headers: dict[str, str], engine, vad_path: str):
        self.url, self.headers, self.engine, self.vad_path = url, headers, engine, vad_path
        self.lines: list[dict] = []
        self.epoch = 0
        self.playhead = 0.0
        self.duration: float | None = None
        self.lock = threading.RLock()
        self.final = Lane(self, "final")
        self.draft = Lane(self, "draft")
        self.last_poll = time.time()
        self._last_t: float | None = None
        self.stopped = False
        self._last_t_wall = time.time()

    # ---- compatibility / summary ----------------------------------------------
    @property
    def state(self) -> str:
        """running | error | done (final model reached the end) | idle"""
        f = self.final
        if f.running:
            return "running"
        if f.error and not self.lines:
            return "error"
        end = max((e for _, e in f.ranges), default=0.0)
        return "done" if f.ranges and (self.duration is None or end >= self.duration - 1) else "idle"

    @property
    def error(self) -> str | None:
        return self.final.error

    @property
    def ranges(self) -> list[list[float]]:
        return self.final.ranges

    @property
    def first_audio(self) -> threading.Event:
        return self.final.first_audio

    @property
    def uses_drafts(self) -> bool:
        return bool(getattr(self.engine, "batched", False))

    # ---- control ----------------------------------------------------------------
    def start_at(self, pos: float) -> None:
        self.final.start(pos)
        if self.uses_drafts:
            self.draft.start(pos)

    def stop(self) -> None:
        self.final.stop()
        self.draft.stop()
        self.stopped = True

    def reset(self) -> None:
        """New engine: forget lines and redo from just before the playhead."""
        with self.lock:
            self.epoch += 1
            self.lines = []
            self.final.ranges, self.draft.ranges = [], []
        self.draft.stop()
        self.start_at(max(0.0, self.playhead - 2))

    def update_playhead(self, t: float) -> None:
        now = time.time()
        prev, dt = self._last_t, now - self._last_t_wall
        self.playhead, self.last_poll, self._last_t, self._last_t_wall = t, now, t, now
        if self.stopped or (self.final.error and not self.lines):
            return
        jumped = prev is not None and abs(t - prev) > 8 + 4 * dt
        # Draft lane: always follows the viewer closely (it's fast).
        if self.uses_drafts and not self.draft.covers(t, slack=20):
            self.draft.start(max(0.0, t - 1.0))
        # Final lane: move it only when the viewer jumps somewhere it hasn't covered. If playback merely
        # overtakes a slow model, let it keep going (restarting throws its work away); drafts fill in.
        f = self.final
        if f.covers(t, slack=0):
            return
        if not f.running:
            f.start(max(0.0, t - 1.0))
        elif jumped:
            s, e = f.ranges[-1]
            if not (s - 0.5 <= t <= e + (15.0 if self.uses_drafts else 30.0)):
                f.start(max(0.0, t - 1.0))
        elif not self.uses_drafts and t > f.ranges[-1][1] + 30:
            f.start(max(0.0, t - 1.0))

    def wait_ready(self, timeout: float = 12.0) -> str | None:
        """Block until audio is flowing; returns an error string or None."""
        self.final.first_audio.wait(timeout)
        if self.final.error:
            return self.final.error
        return None if self.final.first_audio.is_set() else "timed out waiting for the media stream"

    def poll(self, have: int, epoch: int) -> dict:
        with self.lock:
            new = self.lines[have:] if epoch == self.epoch else list(self.lines)
            f_end = self.final.end_at(self.playhead)
            d_end = self.draft.end_at(self.playhead) if self.uses_drafts else None
            covered = max([x for x in (f_end, d_end) if x is not None], default=None)
            return {
                "epoch": self.epoch, "lines": new, "total": len(self.lines), "state": self.state,
                "error": self.error,
                # how far lines reach from the playhead (final or draft), and the final model alone
                "processed_until": round(covered if covered is not None else self.playhead, 1),
                "final_until": round(f_end, 1) if f_end is not None else None,
                "ranges": [[round(s, 1), round(e, 1)] for s, e in self.final.ranges if e > s],
                "draft_ranges": [[round(s, 1), round(e, 1)] for s, e in self.draft.ranges if e > s],
                "speed": self.final.speed(), "duration": self.duration,
                "model": getattr(self.engine, "name", None), "drafts": self.uses_drafts,
            }

    # ---- lines -------------------------------------------------------------------
    def _replace_drafts(self, start: float, end: float) -> None:
        with self.lock:
            keep = [x for x in self.lines if not (x.get("draft") and start <= x["t0"] <= end)]
            if len(keep) != len(self.lines):
                self.lines = keep
                self.epoch += 1  # clients re-fetch the whole list

    def _add(self, lane: Lane, gen: int, lines: list[dict], until: float, replace=None) -> None:
        with self.lock:
            if gen != lane.gen:
                return
            if replace:
                self._replace_drafts(*replace)
            is_draft = lane.kind == "draft"
            for ev in lines:
                if is_draft:
                    # no draft where the final model already has (or covers) this moment
                    if self.final.covers(ev["t0"], slack=0) or any(abs(x["t0"] - ev["t0"]) < 1.0 for x in self.lines):
                        continue
                    ev["draft"] = True
                elif any(abs(x["t0"] - ev["t0"]) < 0.4 and not x.get("draft") for x in self.lines):
                    continue  # already have it from an overlapping span
                ev["id"] = f"{self.epoch}:{'d' if is_draft else 'f'}{ev['t0']:.2f}"
                self.lines.append(ev)
            lane.ranges[-1][1] = max(lane.ranges[-1][1], until)


class AheadJobs:
    def __init__(self, engine, vad_path: str, keep: int = 6):
        self.engine, self.vad_path, self.keep = engine, vad_path, keep
        self.jobs: dict[str, AheadJob] = {}

    def start(self, url: str, headers: dict, playhead: float = 0.0) -> AheadJob:
        job = self.jobs.get(url)
        if job is None or (job.final.error and not job.lines):
            job = AheadJob(url, headers, self.engine, self.vad_path)
            self.jobs[url] = job
            while len(self.jobs) > self.keep:
                old = min(self.jobs.values(), key=lambda j: j.last_poll)
                old.stop()
                self.jobs.pop(old.url)
        job.headers = headers or job.headers
        job.stopped, job.playhead, job._last_t = False, playhead, None
        if job.final.running:
            pass                                   # already working
        elif job.final.covers(playhead, slack=0):
            job.final.first_audio.set()            # cached from earlier: nothing to wait for
        else:
            job.final.start(max(0.0, playhead - 1.0))
        if job.uses_drafts and not job.draft.running and not job.final.covers(playhead, slack=0):
            job.draft.start(max(0.0, playhead - 1.0))
        return job

    def busy(self) -> bool:
        return any(j.final.running or j.draft.running for j in self.jobs.values())

    def refresh(self, key: str, url: str, headers: dict) -> bool:
        """Sites with expiring signed stream URLs: use the browser's fresh URL for future reads."""
        job = self.jobs.get(key)
        if not job:
            return False
        job.url, job.headers = url, headers or job.headers
        for lane in (job.final, job.draft):
            lane.error = None
        return True

    def reset_all(self) -> None:
        for job in self.jobs.values():
            if not job.stopped:
                job.reset()
