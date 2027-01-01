import json
import wave
from pathlib import Path

import numpy as np
import pytest

from japam.server import make_app


class FakeDict:
    def lookup(self, word, lemma=None):
        return [{"kanji": ["食べる"], "glosses": ["to eat"]}] if "食" in word else []


class FakeEngine:
    name = "fake"

    def transcribe(self, samples):
        return "食べちゃった"


@pytest.fixture
async def client(aiohttp_client, tmp_path):
    from japam.favorites import Favorites
    from japam.models import VAD_PATH
    if not VAD_PATH.exists():
        pytest.skip("VAD model not downloaded")
    return await aiohttp_client(make_app(FakeEngine(), str(VAD_PATH), FakeDict(), Favorites(tmp_path / "f.sqlite")))


async def test_health_and_lookup(client):
    assert (await (await client.get("/health")).json())["engine"] == "fake"
    assert (await (await client.get("/lookup", params={"word": "食べちゃった"})).json())[0]["glosses"] == ["to eat"]
    assert await (await client.get("/lookup", params={"word": "zzz"})).json() == []


async def test_foreign_origin_rejected_extension_allowed(client):
    assert (await client.get("/health", headers={"Origin": "https://evil.example"})).status == 403
    r = await client.get("/health", headers={"Origin": "chrome-extension://abc"})
    assert r.status == 200 and r.headers["Access-Control-Allow-Origin"] == "chrome-extension://abc"


async def test_favorites_roundtrip(client):
    i = (await (await client.post("/favorites", json={"word": "猫", "lemma": "猫", "romaji": "neko",
                                                      "meanings": "cat"})).json())["id"]
    assert [f["id"] for f in await (await client.get("/favorites", params={"q": "cat"})).json()] == [i]
    await client.delete(f"/favorites/{i}")
    assert await (await client.get("/favorites")).json() == []


async def test_ws_speech_yields_line(client):
    w = wave.open(str(Path(__file__).parent / "fixtures/speech.wav"))
    speech = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    ws = await client.ws_connect("/ws")
    assert json.loads((await ws.receive()).data)["type"] == "ready"
    for i in range(0, len(speech), 1600):
        await ws.send_bytes(speech[i:i + 1600].astype("<f4").tobytes())
    await ws.send_str(json.dumps({"type": "flush"}))
    seen = []
    while not any(e["type"] == "line" for e in seen):
        seen.append(json.loads((await ws.receive(timeout=10)).data))
    line = [e for e in seen if e["type"] == "line"][0]
    assert line["ja"] == "食べちゃった" and line["romaji"] == "tabechatta"
    await ws.close()


async def test_engines_listing(client):
    st = await (await client.get("/engines")).json()
    assert st["active"] == "fake"
    assert {e["id"] for e in st["engines"]} >= {"reazonspeech", "kotoba-v2", "whisper-turbo"}
    assert (await client.post("/engine", json={"id": "nope"})).status == 400


async def test_ahead_rejects_non_http(client):
    r = await (await client.post("/ahead/start", json={"url": "/etc/passwd"})).json()
    assert "error" in r


async def test_ahead_start_and_poll(aiohttp_client, tmp_path):
    from japam.favorites import Favorites
    from japam.models import VAD_PATH
    c = await aiohttp_client(make_app(FakeEngine(), str(VAD_PATH), FakeDict(), Favorites(tmp_path / "f.sqlite"),
                                      allow_files=True))
    wav = str(Path(__file__).parent / "fixtures/speech.wav")
    assert (await (await c.post("/ahead/start", json={"url": wav})).json())["ok"]
    import asyncio
    for _ in range(100):
        r = await (await c.get("/ahead/poll", params={"key": wav, "have": 0, "epoch": 0, "t": 0})).json()
        if r["state"] == "done":
            break
        await asyncio.sleep(0.05)
    assert r["lines"][0]["romaji"] == "tabechatta" and r["lines"][0]["t0"] > 0.5


async def test_status_while_switching_does_not_crash(aiohttp_client, tmp_path):
    import asyncio
    from japam.asr import EngineManager
    from japam.favorites import Favorites
    from japam.models import VAD_PATH

    def slow_factory(_id):
        import time
        time.sleep(1.0)
        e = FakeEngine()
        e.name = _id
        return e

    mgr = EngineManager(FakeEngine(), factory=slow_factory)
    c = await aiohttp_client(make_app(mgr, str(VAD_PATH), FakeDict(), Favorites(tmp_path / "f.sqlite")))
    await c.post("/engine", json={"id": "whisper-small"})
    for _ in range(5):
        r = await c.get("/engines")
        assert r.status == 200
        await asyncio.sleep(0.1)
    for _ in range(30):
        st = await (await c.get("/engines")).json()
        if not st["loading"]:
            break
        await asyncio.sleep(0.1)
    assert st["active"] == "whisper-small"


async def test_token_required_when_set(aiohttp_client, tmp_path, monkeypatch):
    from japam.favorites import Favorites
    from japam.models import VAD_PATH
    monkeypatch.setenv("JAPAM_TOKEN", "s3cret")
    c = await aiohttp_client(make_app(FakeEngine(), str(VAD_PATH), FakeDict(), Favorites(tmp_path / "f.sqlite")))
    assert (await c.get("/health")).status == 401
    assert (await c.get("/health", headers={"X-Japam-Token": "nope"})).status == 401
    assert (await c.get("/health", headers={"X-Japam-Token": "s3cret"})).status == 200
    assert (await c.get("/health", params={"token": "s3cret"})).status == 200   # WebSocket style


async def test_dns_rebinding_host_rejected(client):
    assert (await client.get("/health", headers={"Host": "evil.example:8765"})).status == 403
    assert (await client.get("/health", headers={"Host": "localhost:8765"})).status == 200


async def test_favorites_order_and_bulk_delete(client):
    ids = []
    for w in ("猫", "犬", "鳥"):
        ids.append((await (await client.post("/favorites", json={"word": w, "lemma": w})).json())["id"])
    # newest on top by default
    assert [f["word"] for f in await (await client.get("/favorites")).json()] == ["鳥", "犬", "猫"]
    await client.post("/favorites/order", json={"ids": [ids[0], ids[2], ids[1]]})
    assert [f["word"] for f in await (await client.get("/favorites")).json()] == ["猫", "鳥", "犬"]
    r = await (await client.post("/favorites/delete", json={"ids": [ids[0], ids[1]]})).json()
    assert r["deleted"] == 2
    assert [f["word"] for f in await (await client.get("/favorites")).json()] == ["鳥"]


async def test_storage_report(client):
    r = await (await client.get("/storage")).json()
    assert r["data_dir"] and {f["id"] for f in r["files"]} >= {"favorites", "log"}
    assert any(m["id"] == "reazonspeech" and not m["deletable"] for m in r["models"])
    assert (await client.post("/storage/reveal", json={"what": "/etc"})).status == 400
    assert (await client.post("/storage/delete-model", json={"id": "reazonspeech"})).status == 400


async def test_only_our_extension_when_started_by_helper(client, monkeypatch):
    monkeypatch.setenv("JAPAM_ORIGIN", "chrome-extension://ours")
    assert (await client.get("/health", headers={"Origin": "chrome-extension://other"})).status == 403
    assert (await client.get("/health", headers={"Origin": "chrome-extension://ours"})).status == 200


async def test_bad_input_is_400_not_crash(client):
    assert (await client.get("/ahead/poll?key=x")).status == 200
    r = await client.post("/favorites/delete", data="not json", headers={"Content-Type": "application/json"})
    assert r.status == 400
    r = await client.post("/ahead/refresh", json={"key": "k", "url": "/etc/passwd"})
    assert r.status == 400


def test_header_injection_dropped():
    from japam.server import _clean_headers
    h = _clean_headers({"Referer": "https://a/", "Cookie": "x=1\r\nX-Evil: 1", "Authorization": "t", "Host": "h"})
    assert h == {"Referer": "https://a/"}


async def test_favorites_no_duplicates_and_saved_flag(client):
    a = await (await client.post("/favorites", json={"word": "食べた", "lemma": "食べる", "romaji": "tabeta"})).json()
    # the same word again, or another form of the same dictionary word, is the same favourite
    b = await (await client.post("/favorites", json={"word": "食べた", "lemma": "食べる"})).json()
    c = await (await client.post("/favorites", json={"word": "食べる", "lemma": "食べる"})).json()
    assert a["id"] == b["id"] == c["id"]
    assert len(await (await client.get("/favorites")).json()) == 1
    assert (await (await client.get("/favorites/has?word=食べて&lemma=食べる")).json())["saved"] is True
    assert (await (await client.get("/favorites/has?word=飲む&lemma=飲む")).json())["saved"] is False
    # no dictionary form: compared by the text itself
    d = await (await client.post("/favorites", json={"word": "ワンナ", "lemma": ""})).json()
    e = await (await client.post("/favorites", json={"word": "ワンナ"})).json()
    assert d["id"] == e["id"] != a["id"]
