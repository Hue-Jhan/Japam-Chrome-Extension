import japam.asr as asr
from japam.asr import EngineManager


class Fake:
    def __init__(self, name="whisper-turbo"):
        self.name = name

    def transcribe(self, samples):
        return "x"


def test_switch_refused_when_model_does_not_fit(monkeypatch):
    monkeypatch.setattr(asr, "mem_available_gb", lambda: 1.0)   # 1 GB free + 2.1 freed by unloading turbo
    loads = []
    mgr = EngineManager(Fake(), factory=lambda i: loads.append(i) or Fake(i))
    mgr.switch("whisper-large")                                  # needs 3.7 GB
    assert loads == [] and mgr.loading is None
    assert "Not enough free RAM" in mgr.error and mgr.name == "whisper-turbo"


def test_switch_allowed_when_it_fits(monkeypatch):
    monkeypatch.setattr(asr, "mem_available_gb", lambda: 8.0)
    mgr = EngineManager(Fake(), factory=lambda i: Fake(i))
    mgr.switch("whisper-large")
    mgr._ready.wait(5)
    import time
    for _ in range(50):
        if not mgr.loading:
            break
        time.sleep(0.05)
    assert mgr.name == "whisper-large" and mgr.error is None


def test_unload_frees_and_next_use_reloads():
    loads = []
    mgr = EngineManager(Fake(), factory=lambda i: loads.append(i) or Fake(i))
    assert mgr.unload() and not mgr.loaded
    assert mgr.transcribe(None) == "x"
    assert loads == ["whisper-turbo"] and mgr.loaded
