import time
from pathlib import Path

import pytest

from japam.ahead import AheadJobs
from japam.asr import EngineManager
from japam.models import VAD_PATH

pytestmark = pytest.mark.skipif(not VAD_PATH.exists(), reason="VAD model not downloaded")
WAV = str(Path(__file__).parent / "fixtures/speech.wav")  # 1 s silence, speech, 1 s silence


class Fake:
    name = "fake"

    def __init__(self, text="食べちゃった"):
        self.text = text

    def transcribe(self, samples):
        return self.text


def wait(cond, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_lines_have_media_timestamps():
    jobs = AheadJobs(EngineManager(Fake()), str(VAD_PATH))
    job = jobs.start(WAV, {})
    assert job.wait_ready() is None
    assert wait(lambda: job.state == "done")
    r = job.poll(0, 0)
    assert r["lines"], r
    first = r["lines"][0]
    assert 0.7 < first["t0"] < 1.5 and first["t1"] > first["t0"]
    assert first["romaji"] == "tabechatta"
    assert job.poll(r["total"], r["epoch"])["lines"] == []  # incremental


def test_bad_url_reports_error():
    jobs = AheadJobs(EngineManager(Fake()), str(VAD_PATH))
    job = jobs.start("/nonexistent/file.mp4", {})
    err = job.wait_ready(5)
    assert err and job.state == "error"


def test_engine_reset_bumps_epoch_and_redoes():
    jobs = AheadJobs(EngineManager(Fake()), str(VAD_PATH))
    job = jobs.start(WAV, {})
    assert wait(lambda: job.state == "done")
    job.engine.engine = Fake("別の")
    jobs.reset_all()
    assert wait(lambda: job.state == "done" and job.lines)
    r = job.poll(5, 0)  # stale epoch -> full list
    assert r["epoch"] == 1 and r["lines"][0]["ja"] == "別の"


def test_seek_outside_coverage_restarts_there():
    jobs = AheadJobs(EngineManager(Fake()), str(VAD_PATH))
    job = jobs.start(WAV, {}, playhead=2.5)
    assert wait(lambda: job.state == "done")
    assert job.ranges[0][0] == pytest.approx(1.5)
    job.update_playhead(0.0)  # rewind before the transcribed span
    assert wait(lambda: len(job.ranges) == 2 and job.state == "done")
    assert job.ranges[1][0] == 0.0
