"""Japam local server: ws://127.0.0.1:8765/ws for audio, HTTP for dictionary + favourites."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import socket
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from aiohttp import WSMsgType, web

log = logging.getLogger("japam")


LAST_ACTIVITY = [0.0]


def _host(url: str) -> str:
    # Stream URLs carry signed tokens: only the host goes in the log.
    from urllib.parse import urlsplit
    return urlsplit(url).hostname or "?"


@web.middleware
async def origin_guard(request: web.Request, handler):
    LAST_ACTIVITY[0] = time.monotonic()
    # DNS rebinding: a web page on evil.example resolving to 127.0.0.1 would send Host: evil.example.
    host = request.host.rsplit(":", 1)[0].strip("[]")
    if host not in ("127.0.0.1", "localhost", "::1"):
        return web.json_response({"error": "forbidden host"}, status=403)
    origin = request.headers.get("Origin")
    allowed = os.environ.get("JAPAM_ORIGIN")  # set by the native helper: our own extension only
    if origin and not (origin.rstrip("/") == allowed if allowed else origin.startswith("chrome-extension://")):
        return web.json_response({"error": "forbidden origin"}, status=403)
    # Started by the extension's native helper: a fresh secret per launch, so only the extension
    # (which received it over Chrome's private native-messaging pipe) can use the server.
    token = os.environ.get("JAPAM_TOKEN")
    if token and request.method != "OPTIONS":
        given = request.headers.get("X-Japam-Token") or request.query.get("token")
        if not given or not __import__("hmac").compare_digest(given, token):
            return web.json_response({"error": "missing or wrong token"}, status=401)
    if request.method == "OPTIONS":
        resp = web.Response()
    else:
        resp = await handler(request)
    if origin:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Japam-Token"
    return resp


@web.middleware
async def bad_input(request: web.Request, handler):
    try:
        return await handler(request)
    except (ValueError, TypeError, KeyError, AttributeError) as e:  # malformed JSON / numbers
        return web.json_response({"error": f"bad request: {type(e).__name__}"}, status=400)


SEND_HEADERS = {"referer", "origin", "user-agent", "cookie"}


def _clean_headers(h) -> dict[str, str]:
    # Only the headers the extension captures, and no line breaks (they'd inject extra HTTP headers).
    if not isinstance(h, dict):
        return {}
    return {str(k): str(v) for k, v in h.items()
            if str(k).lower() in SEND_HEADERS and not any(c in str(k) + str(v) for c in "\r\n\0")}


def make_app(engine, vad_path: str, dictionary, favorites, allow_files: bool = False,
             on_engine_change=None) -> web.Application:
    from .ahead import AheadJobs
    from .asr import EngineManager
    from .pipeline import Pipeline

    app = web.Application(middlewares=[origin_guard, bad_input], client_max_size=4 << 20)
    app["live_sockets"] = 0
    locked = engine if isinstance(engine, EngineManager) else EngineManager(engine)
    jobs = AheadJobs(locked, vad_path)
    locked.on_switch.append(jobs.reset_all)
    
    async def health(_):
        return web.json_response({"ok": True, "engine": locked.name, "loading": locked.loading})

    async def engines(_):
        return web.json_response(locked.status())

    async def set_engine(req):
        try:
            engine_id = (await req.json())["id"]
            locked.switch(engine_id)
            if on_engine_change:
                on_engine_change(engine_id)
        except (KeyError, ValueError) as e:
            return web.json_response({"error": str(e)}, status=400)
        st = locked.status()
        log.info("switching engine to %s%s", engine_id, f", refused: {st['error']}" if st["error"] else "")
        return web.json_response(st)

    async def ahead_start(req):
        body = await req.json()
        url = body.get("url", "")
        if not (url.startswith(("http://", "https://")) or allow_files):
            return web.json_response({"error": "only http(s) media URLs are supported"}, status=400)
        job = jobs.start(url, _clean_headers(body.get("headers")), float(body.get("playhead") or 0))
        err = await asyncio.get_running_loop().run_in_executor(None, job.wait_ready)
        if err:
            log.info("ahead mode unavailable for media from %s: %s", _host(url), err)
            return web.json_response({"error": err})
        log.info("ahead mode: transcribing media from %s", _host(url))
        return web.json_response({"ok": True, "key": url})

    async def ahead_poll(req):
        q = req.query
        job = jobs.jobs.get(q.get("key", ""))
        if not job:
            return web.json_response({"error": "unknown job", "state": "gone"})
        if "t" in q:
            job.update_playhead(float(q["t"]))
        return web.json_response(job.poll(int(q.get("have", 0)), int(q.get("epoch", -1))))

    async def ahead_refresh(req):
        b = await req.json()
        if not (str(b.get("url", "")).startswith(("http://", "https://")) or allow_files):
            return web.json_response({"error": "only http(s) media URLs are supported"}, status=400)
        return web.json_response({"ok": jobs.refresh(b.get("key", ""), b.get("url", ""), _clean_headers(b.get("headers")))})

    async def unload(_):
        for job in jobs.jobs.values():
            job.stop()
        freed = locked.unload()
        log.info("model unloaded from RAM (subs kept in the browser)")
        return web.json_response({"ok": True, "freed": freed})

    async def unload_when_idle(app):
        # Free the model once nothing has been transcribing for a minute; it reloads on demand.
        async def loop():
            idle_since = None
            while True:
                await asyncio.sleep(10)
                if jobs.busy() or app["live_sockets"]:
                    idle_since = None
                    continue
                idle_since = idle_since or time.monotonic()
                if time.monotonic() - idle_since > 60 and locked.loaded and locked.unload():
                    log.info("idle: model unloaded from RAM")
        app["unload_task"] = asyncio.create_task(loop())
    app.on_startup.append(unload_when_idle)

    async def shutdown(_):
        log.info("shutdown requested")
        asyncio.get_running_loop().call_later(0.2, os._exit, 0)
        return web.json_response({"ok": True})

    async def ahead_stop(req):
        job = jobs.jobs.get((await req.json()).get("key", ""))
        if job:
            job.stop()
        return web.json_response({"ok": True})

    async def lookup(req):
        q = req.query
        return web.json_response(dictionary.lookup(q.get("word", ""), q.get("lemma") or None))

    async def fav_list(req):
        return web.json_response(favorites.search(req.query.get("q", "")))

    async def fav_has(req):
        return web.json_response({"saved": favorites.has(req.query.get("word", ""), req.query.get("lemma", ""))})

    async def fav_add(req):
        return web.json_response({"id": favorites.add(await req.json())})

    async def fav_delete(req):
        favorites.delete(int(req.match_info["id"]))
        return web.json_response({"ok": True})

    async def fav_delete_many(req):
        return web.json_response({"deleted": favorites.delete_many((await req.json()).get("ids") or [])})

    async def fav_order(req):
        favorites.reorder((await req.json()).get("ids") or [])
        return web.json_response({"ok": True})

    # ---- storage: where things are, how big, cleaning up ----
    from . import storage

    async def storage_info(_):
        return web.json_response(await asyncio.get_running_loop().run_in_executor(None, storage.report))

    async def storage_reveal(req):
        try:
            storage.reveal((await req.json()).get("what", "data"))
        except (ValueError, OSError) as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"ok": True})

    async def storage_clear_log(_):
        storage.clear_log()
        return web.json_response({"ok": True})

    async def storage_delete_model(req):
        eid = (await req.json()).get("id", "")
        if eid == locked.name or eid == locked.loading:
            return web.json_response({"error": "that model is selected, pick another one first"}, status=400)
        try:
            freed = storage.delete_model(eid)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        log.info("deleted model %s (%d MB)", eid, freed >> 20)
        return web.json_response({"ok": True, "freed": freed})

    async def ws_handler(req):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=4 << 20)
        await ws.prepare(req)
        pipe = Pipeline(locked.live, vad_path)
        pool = ThreadPoolExecutor(max_workers=1)
        loop = asyncio.get_running_loop()
        app["live_sockets"] += 1
        log.info("capture connected")
        await ws.send_json({"type": "ready", "engine": locked.live.name})

        async def send(events):
            for ev in events:
                if ev["type"] == "line":
                    log.debug("%4dms  %s  |  %s", ev["asr_ms"], ev["ja"], ev["romaji"])
                await ws.send_str(json.dumps(ev, ensure_ascii=False))

        try:
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    samples = np.frombuffer(msg.data, dtype="<f4")
                    await send(await loop.run_in_executor(pool, pipe.feed, samples))
                elif msg.type == WSMsgType.TEXT and json.loads(msg.data).get("type") == "flush":
                    await send(await loop.run_in_executor(pool, pipe.flush))
        finally:
            app["live_sockets"] -= 1
            pool.shutdown(wait=False)
            log.info("capture disconnected (code=%s, err=%s)", ws.close_code, ws.exception())
        return ws

    app.router.add_get("/health", health)
    app.router.add_get("/lookup", lookup)
    app.router.add_get("/favorites", fav_list)
    app.router.add_post("/favorites", fav_add)
    app.router.add_get("/favorites/has", fav_has)
    app.router.add_delete("/favorites/{id}", fav_delete)
    app.router.add_post("/favorites/delete", fav_delete_many)
    app.router.add_post("/favorites/order", fav_order)
    app.router.add_get("/storage", storage_info)
    app.router.add_post("/storage/reveal", storage_reveal)
    app.router.add_post("/storage/clear-log", storage_clear_log)
    app.router.add_post("/storage/delete-model", storage_delete_model)
    app.router.add_get("/engines", engines)
    app.router.add_post("/engine", set_engine)
    app.router.add_post("/ahead/start", ahead_start)
    app.router.add_get("/ahead/poll", ahead_poll)
    app.router.add_post("/ahead/stop", ahead_stop)
    app.router.add_post("/shutdown", shutdown)
    app.router.add_post("/ahead/refresh", ahead_refresh)
    app.router.add_post("/unload", unload)
    app.router.add_route("OPTIONS", "/{tail:.*}", health)
    app.router.add_get("/ws", ws_handler)
    return app


def main() -> None:
    import json

    ap = argparse.ArgumentParser(description="Japam live Romaji server")
    ap.add_argument("--engine", default=None,
                    help="starting engine: whisper-turbo (default), kotoba-v2, whisper-large, whisper-small, "
                         "reazonspeech (the last one picked in the extension is remembered)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--idle-exit", type=float, default=0,
                    help="exit after this many idle minutes (used with systemd socket activation)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("faster_whisper").setLevel(logging.WARNING)

    from .asr import EngineManager, make_engine
    from .dictionary import Dictionary
    from .favorites import Favorites
    from .models import DATA, DICT_DB, FAV_DB, VAD_PATH, ensure_all

    prefs_path = DATA / "settings.json"
    prefs = json.loads(prefs_path.read_text()) if prefs_path.exists() else {}

    def remember_engine(engine_id: str) -> None:
        prefs["engine"] = engine_id
        prefs_path.write_text(json.dumps(prefs))

    ensure_all()
    from .asr import ENGINES, HEADROOM_GB, mem_available_gb, ram_gb

    engine_id = a.engine or os.environ.get("JAPAM_ENGINE") or prefs.get("engine") or "whisper-turbo"
    if engine_id in ENGINES and ram_gb(engine_id) > mem_available_gb() - HEADROOM_GB:
        log.warning("%s needs %.1f GB but only %.1f GB is free; starting with ReazonSpeech",
                    engine_id, ram_gb(engine_id), mem_available_gb())
        engine_id = "reazonspeech"
    log.info("model: %s (loaded on first use)", engine_id)
    engine = EngineManager.lazy(engine_id)
    app = make_app(engine, str(VAD_PATH), Dictionary(DICT_DB), Favorites(FAV_DB), on_engine_change=remember_engine)

    if a.idle_exit > 0:
        async def idle_watch(app):
            async def loop():
                while True:
                    await asyncio.sleep(30)
                    idle = time.monotonic() - LAST_ACTIVITY[0]
                    if idle > a.idle_exit * 60 and app["live_sockets"] == 0:
                        log.info("idle for %.0f min, exiting (systemd restarts me on demand)", idle / 60)
                        os._exit(0)
            LAST_ACTIVITY[0] = time.monotonic()
            app["idle_task"] = asyncio.create_task(loop())
        app.on_startup.append(idle_watch)

    # systemd socket activation: the listening socket is handed to us as fd 3.
    if os.environ.get("LISTEN_FDS") == "1" and os.environ.get("LISTEN_PID") in (None, str(os.getpid())):
        sock = socket.socket(fileno=3)
        log.info("ready (socket-activated by systemd)")
        web.run_app(app, sock=sock, print=None, access_log=None)
    else:
        log.info("ready on http://127.0.0.1:%d  (Ctrl+C to stop)", a.port)
        web.run_app(app, host="127.0.0.1", port=a.port, print=None, access_log=None)


if __name__ == "__main__":
    main()
