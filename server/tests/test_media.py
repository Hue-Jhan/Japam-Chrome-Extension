import os
import subprocess
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import pytest

from japam.ahead import AheadJobs
from japam.asr import EngineManager
from japam.media import PcmStream, parse_media_playlist, pick_media_playlist
from japam.models import VAD_PATH

WAV = Path(__file__).parent / "fixtures/speech.wav"


def duration(path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return float(out)


CLIP = duration(WAV)          # one copy: ~1 s silence, speech, ~1 s silence
TOTAL = 4 * CLIP


def test_master_prefers_japanese_audio_rendition():
    master = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",LANGUAGE="en",NAME="English",DEFAULT=YES,URI="en/a.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",LANGUAGE="ja",NAME="日本語",URI="ja/a.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=5000000,AUDIO="aud"
1080/v.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=800000,AUDIO="aud"
360/v.m3u8
"""
    assert pick_media_playlist(master, "https://cdn.x/show/master.m3u8") == "https://cdn.x/show/ja/a.m3u8"


def test_master_without_audio_groups_picks_lowest_bandwidth():
    master = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=5000000\nhi.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=900000\nlo.m3u8\n"
    assert pick_media_playlist(master, "https://cdn.x/a/m.m3u8") == "https://cdn.x/a/lo.m3u8"


def test_media_playlist_timeline_and_odd_extensions():
    text = """#EXTM3U
#EXT-X-MEDIA-SEQUENCE:5
#EXT-X-KEY:METHOD=AES-128,URI="key.bin",IV=0x000102030405060708090a0b0c0d0e0f
#EXTINF:4.0,
seg0.jpg
#EXTINF:4.0,
https://other.cdn/seg1.html
#EXTINF:2.5,
seg2.ts
#EXT-X-ENDLIST
"""
    pl = parse_media_playlist(text, "https://cdn.x/p/index.m3u8")
    assert [s.start for s in pl.segments] == [0.0, 4.0, 8.0]
    assert pl.segments[0].uri == "https://cdn.x/p/seg0.jpg" and pl.segments[1].uri == "https://other.cdn/seg1.html"
    assert pl.segments[2].seq == 7 and pl.segments[0].key["uri"] == "https://cdn.x/p/key.bin"
    assert pl.index_at(5.0) == 1 and pl.index_at(99) == 2


@pytest.fixture(scope="module")
def hls_server(tmp_path_factory):
    d = tmp_path_factory.mktemp("hls")
    # 4x the speech clip -> ~13 s, 2 s segments; one plain and one AES-128 encrypted rendition
    src = d / "long.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-stream_loop", "3", "-i", str(WAV), str(src)], check=True)
    for name, extra in [("plain", []), ("enc", ["-hls_key_info_file", str(d / "keyinfo")])]:
        (d / name).mkdir()
        if extra:
            (d / "enc.key").write_bytes(os.urandom(16))
            (d / "keyinfo").write_text(f"enc.key\n{d / 'enc.key'}\n")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-c:a", "aac", "-f", "hls",
                        "-hls_time", "2", "-hls_playlist_type", "vod", *extra, str(d / name / "index.m3u8")],
                       check=True)
    if (d / "enc.key").exists():
        (d / "enc" / "enc.key").write_bytes((d / "enc.key").read_bytes())
    srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(d)))
    srv.RequestHandlerClass.log_message = lambda *a: None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def read_all(stream: PcmStream) -> np.ndarray:
    chunks = []
    while buf := stream.read(1 << 16):
        chunks.append(buf)
    return np.frombuffer(b"".join(chunks), dtype="<f4")


@pytest.mark.parametrize("name", ["plain", "enc"])
def test_hls_stream_decodes_from_python_download(hls_server, name):
    s = PcmStream(f"{hls_server}/{name}/index.m3u8", {"Referer": hls_server}, 0.0)
    audio = read_all(s)
    assert s.start == 0.0 and s.error is None
    assert abs(len(audio) / 16000 - TOTAL) < 0.5 and np.abs(audio).max() > 0.05


def test_hls_seek_starts_at_segment_boundary(hls_server):
    s = PcmStream(f"{hls_server}/plain/index.m3u8", {"Referer": hls_server}, 17.0)
    audio = read_all(s)
    assert 15.0 <= s.start <= 17.0
    assert abs((s.start + len(audio) / 16000) - TOTAL) < 0.5


class FakeWhisper:
    name = "whisper-fake"

    def __init__(self):
        self.calls = 0

    def transcribe(self, samples):
        return "x"

    def transcribe_timed(self, samples):
        self.calls += 1
        return [(0.0, 1.0, "最初")]  # one line at the very start of each packed batch


@pytest.mark.skipif(not VAD_PATH.exists(), reason="VAD model not downloaded")
def test_whisper_engines_are_batched_and_mapped_to_media_time(hls_server):
    eng = FakeWhisper()
    jobs = AheadJobs(EngineManager(eng), str(VAD_PATH))
    job = jobs.start(f"{hls_server}/plain/index.m3u8", {"Referer": hls_server})
    end = time.time() + 20
    while job.state != "done" and time.time() < end:
        time.sleep(0.1)
    assert job.state == "done", job.error
    speech_per_copy = CLIP - 2.0
    assert eng.calls <= int(4 * speech_per_copy / 22.0) + 1  # packed, not one call per utterance
    assert not any(l.get("draft") for l in job.lines)  # instant drafts were replaced by the batch result
    # each batch's first line maps back to where speech starts in some copy (~1 s into it)
    for line in job.lines:
        k = round((line["t0"] - 1.0) / CLIP)
        assert abs(line["t0"] - (k * CLIP + 1.0)) < 0.6, (line["t0"], CLIP)


class SlowWhisper(FakeWhisper):
    def __init__(self, delay, text="遅い"):
        super().__init__()
        self.delay, self.text = delay, text

    def transcribe_timed(self, samples):
        self.calls += 1
        time.sleep(self.delay)
        return [(0.0, 1.0, self.text)]


@pytest.mark.skipif(not VAD_PATH.exists(), reason="VAD model not downloaded")
def test_slow_model_overtaken_by_playback_keeps_going_and_drafts_cover(hls_server):
    """The reported bug: with a slow model, playback overtaking it made it restart forever (no subs)."""
    eng = SlowWhisper(delay=8.0)
    jobs = AheadJobs(EngineManager(eng), str(VAD_PATH))
    job = jobs.start(f"{hls_server}/plain/index.m3u8", {"Referer": hls_server})
    assert job.wait_ready() is None
    t = 0.0
    for _ in range(20):          # play at ~5x speed: far faster than the 8 s-per-batch model
        time.sleep(0.2)
        t += 1.0
        job.update_playhead(t)
    assert len(job.final.ranges) == 1, job.final.ranges   # never restarted
    near = [l for l in job.lines if l.get("draft") and t - 20 <= l["t0"] <= t + 5]
    assert near, "drafts should cover the playhead while the slow model works"


@pytest.mark.skipif(not VAD_PATH.exists(), reason="VAD model not downloaded")
def test_switching_model_never_holds_two_models(hls_server):
    """Switching waits for the old model's pass, frees it, then loads the new one (RAM: one model)."""
    from japam.asr import EngineManager as EM
    events = []

    class Old(SlowWhisper):
        def transcribe_timed(self, samples):
            events.append("old-pass-start")
            time.sleep(2.0)
            events.append("old-pass-end")
            return [(0.0, 1.0, "古い")]

    def factory(_id):
        events.append("load-new")
        new = SlowWhisper(delay=0.0, text="新しい")
        new.name = _id
        return new

    old = Old(0)
    old.name = "old"
    mgr = EM(old, factory=factory)
    jobs = AheadJobs(mgr, str(VAD_PATH))
    mgr.on_switch.append(jobs.reset_all)
    job = jobs.start(f"{hls_server}/plain/index.m3u8", {"Referer": hls_server})
    assert job.wait_ready() is None
    end = time.time() + 10
    while "old-pass-start" not in events and time.time() < end:
        time.sleep(0.05)
    mgr.switch("whisper-small")
    end = time.time() + 15
    while time.time() < end and not any(l["ja"] == "新しい" for l in job.lines):
        time.sleep(0.1)
    assert events.index("load-new") > events.index("old-pass-end"), events
    assert any(l["ja"] == "新しい" for l in job.lines)
    assert not any(l["ja"] == "古い" for l in job.lines)


def test_playlist_cannot_read_local_files():
    from japam.media import fetch, parse_media_playlist
    pl = parse_media_playlist("#EXTM3U\n#EXTINF:6,\nfile:///etc/passwd\n", "https://cdn.example/a/index.m3u8")
    with pytest.raises(RuntimeError, match="non-http"):
        fetch(pl.segments[0].uri, {})
    with pytest.raises(RuntimeError, match="non-http"):
        fetch("ftp://x/y", {})


def test_public_page_cannot_reach_local_network(hls_server):
    from japam.media import _Guard, fetch, lan_allowed
    url = f"{hls_server}/plain/index.m3u8"
    # no Referer, or a public one: localhost / LAN links are refused
    for h in ({}, {"Referer": "https://8.8.8.8/watch"}):
        assert not lan_allowed(h)
        with pytest.raises(RuntimeError, match="local network"):
            fetch(url, h, lan=lan_allowed(h))
    for bad in ("http://192.168.1.1/admin", "http://10.0.0.5/x", "http://[::1]:8765/storage", "http://169.254.169.254/"):
        with pytest.raises(RuntimeError, match="local network"):
            fetch(bad, {})
    # a local page (home media server, test pages) may use local links
    assert lan_allowed({"Referer": hls_server}) and fetch(url, {}, lan=True).startswith(b"#EXTM3U")
    # redirects are checked too: a public link can't bounce to a local address
    with pytest.raises(RuntimeError, match="local network"):
        _Guard(False).redirect_request(None, None, 302, "", {}, "http://127.0.0.1:8765/favorites")


def test_plain_file_goes_through_relay_and_seeks(hls_server):
    # ffmpeg reads plain files only via the 127.0.0.1 relay (it never goes online itself), seeking included
    whole = read_all(s := PcmStream(f"{hls_server}/long.wav", {"Referer": hls_server}, 0.0))
    rc, err = s.wait()
    assert rc == 0, err
    assert s.relay and s.relay.url.startswith("http://127.0.0.1:") and "long.wav" not in s.relay.url
    part = read_all(s2 := PcmStream(f"{hls_server}/long.wav", {"Referer": hls_server}, 6.0))
    s2.wait()
    assert 10 * 16000 < len(whole) and abs(len(part) - (len(whole) - 6 * 16000)) < 16000


def test_plain_file_from_public_page_cannot_reach_local_network(hls_server):
    with pytest.raises(RuntimeError, match="local network"):
        PcmStream(f"{hls_server}/long.wav", {"Referer": "https://8.8.8.8/"}, 0.0)


def test_connect_guard_checks_the_real_address():
    # even if the name looked public when checked, the connection itself refuses local addresses
    from japam.media import _guarded_connect
    with pytest.raises(RuntimeError, match="local network"):
        _guarded_connect(False)(("localhost", 9), 2)


def test_downloads_are_size_capped(hls_server):
    from japam.media import fetch
    with pytest.raises(RuntimeError, match="too big"):
        fetch(f"{hls_server}/long.wav", {}, lan=True, cap=1000)


def test_fake_mp4_playlist_cannot_make_ffmpeg_fetch_urls():
    # a ".mp4" that is really an HLS playlist (with the HLS content type) must not make ffmpeg open
    # the URLs inside it by itself
    hits = []

    class Canary(SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            hits.append(self.path); self.send_response(404); self.end_headers()
    canary = ThreadingHTTPServer(("127.0.0.1", 0), Canary)
    threading.Thread(target=canary.serve_forever, daemon=True).start()
    body = (f'#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-KEY:METHOD=AES-128,URI="http://127.0.0.1:'
            f'{canary.server_address[1]}/key"\n#EXTINF:1,\nhttp://127.0.0.1:{canary.server_address[1]}/s.ts\n').encode()

    class Evil(SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            self.send_response(200); self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    evil = ThreadingHTTPServer(("127.0.0.1", 0), Evil)
    threading.Thread(target=evil.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{evil.server_address[1]}"
    s = PcmStream(f"{base}/v.mp4", {"Referer": base}, 0.0)
    read_all(s)
    s.wait()
    time.sleep(0.3)
    canary.shutdown(); evil.shutdown()
    assert hits == []


def test_lan_needs_a_literal_local_address_not_dns():
    from japam.media import lan_allowed
    assert lan_allowed({"Referer": "http://127.0.0.1:8701/"}) and lan_allowed({"Referer": "http://192.168.1.5/"})
    assert lan_allowed({"Referer": "http://localhost:3000/"}) and lan_allowed({"Origin": "http://[::1]:8080"})
    # a DNS name never enables it, even one that resolves to a local address (a site controls its DNS)
    assert not lan_allowed({"Referer": "http://localhost.evil.example/"})
    assert not lan_allowed({"Referer": "http://127.0.0.1.nip.io/"})
    assert not lan_allowed({"Referer": "https://8.8.8.8/"}) and not lan_allowed({})
