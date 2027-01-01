// Service worker: picks ahead/live mode, relays server events, stores time-indexed history.
import { api, setEnsure, wsUrl } from "./shared/api.js";
import { parseSubs } from "./shared/subs.js";

const HISTORY_MAX = 2000;
// mode: "ahead" (server transcribes the media URL ahead of the playhead, perfectly in sync)
//       "live"  (tab audio capture, ~0.5-1 s behind)
const state = { capturing: false, tabId: null, mode: null, key: null, server: "idle", engine: null, cached: false };
const videoFrames = new Map(); // tabId -> Map(frameId -> {area, src, page, sig, doc, seen, changed, videos})
const streams = new Map();     // tabId -> [{url, headers, frameId, doc, at}] HLS/DASH manifests seen in the tab
const FRAME_STALE_MS = 25000;  // content scripts re-report every ~9 s; older entries are gone frames
const subFiles = new Map();    // tabId -> [url] subtitle files (.vtt/.srt) the player downloaded
const picks = new Map();       // tabId -> media url the user chose in the popup (else automatic)
const failed = new Set();      // media urls the server couldn't open (don't keep retrying them)
const savePicks = () => chrome.storage.session.set({ picks: Object.fromEntries(picks) });

async function loadState() {
  const s = await chrome.storage.session.get(["capture", "videoFrames", "streams", "picks"]);
  for (const [tab, url] of Object.entries(s.picks || {})) picks.set(+tab, url);
  if (s.capture) Object.assign(state, s.capture);
  // The worker can be restarted at any time; keep these maps in session storage.
  for (const [tab, frames] of Object.entries(s.videoFrames || {})) videoFrames.set(+tab, new Map(frames));
  for (const [tab, list] of Object.entries(s.streams || {})) streams.set(+tab, list);
}
const ready = loadState();
const saveState = () => chrome.storage.session.set({ capture: { ...state } });
const saveFrames = () => chrome.storage.session.set({
  videoFrames: Object.fromEntries([...videoFrames].map(([t, m]) => [t, [...m]])),
});
const saveStreams = () => chrome.storage.session.set({ streams: Object.fromEntries(streams) });

// ---- stream discovery -------------------------------------------------------
const KEEP_HEADERS = new Set(["referer", "origin", "user-agent", "cookie"]);
chrome.webRequest.onSendHeaders.addListener((d) => {
  if (d.tabId < 0 || !/\.(m3u8|mpd)(\?|#|$)/i.test(d.url)) return;
  const headers = {};
  for (const h of d.requestHeaders || []) if (KEEP_HEADERS.has(h.name.toLowerCase())) headers[h.name] = h.value;
  ready.then(() => {
    const list = streams.get(d.tabId) || [];
    if (list.some((s) => s.url === d.url)) return;
    list.push({ url: d.url, headers, frameId: d.frameId, doc: d.documentId || null, at: Date.now() });
    streams.set(d.tabId, list.slice(-24));
    saveStreams();
    mediaChanged(d.tabId);  // a player loading a new stream (next episode) while Japam runs here
  });
}, { urls: ["<all_urls>"] }, ["requestHeaders", "extraHeaders"]);

chrome.webRequest.onSendHeaders.addListener((d) => {
  if (d.tabId < 0 || !/\.(vtt|srt)(\?|#|$)/i.test(d.url)) return;
  const list = subFiles.get(d.tabId) || [];
  if (!list.includes(d.url)) { list.push(d.url); subFiles.set(d.tabId, list.slice(-400)); }
}, { urls: ["<all_urls>"] });

// English cues for the history panel. Prefer what the player exposes as a text track (sent by the
// content script); otherwise download the subtitle files the player fetched (English-looking ones first).
async function ensureSubs(tabId, page) {
  const key = `subs:${tabId}`;
  const cur = (await chrome.storage.session.get(key))[key];
  if (cur?.page === page && (cur.source === "track" || cur.files === (subFiles.get(tabId) || []).length)) return;
  const urls = subFiles.get(tabId) || [];
  if (!urls.length) return;
  const en = urls.filter((u) => /(^|[\/_.\-=])(en|eng|english)([\/_.\-&]|$)/i.test(u));
  const pick = en.length ? en : urls.filter((u) => !/(^|[\/_.\-=])(ja|jpn|japanese)([\/_.\-&]|$)/i.test(u));
  const cues = [];
  for (const u of pick.slice(0, 300)) {
    try { cues.push(...parseSubs(await (await fetch(u)).text())); } catch {}
  }
  if (!cues.length) return;
  cues.sort((a, b) => a.s - b.s);
  const uniq = cues.filter((c, i) => !i || c.s !== cues[i - 1].s || c.text !== cues[i - 1].text);
  await chrome.storage.session.set({ [key]: { page, source: "file", files: urls.length, cues: uniq } });
}

// ---- which media to transcribe -------------------------------------------------
// Frames that reported a video recently (iframes that were removed never say goodbye reliably).
function liveFrames(tabId) {
  const now = Date.now();
  return [...(videoFrames.get(tabId) || new Map())]
    .filter(([, f]) => f.area > 0 && now - (f.seen || 0) < FRAME_STALE_MS);
}
function bestFrame(tabId) {
  let best = null;
  for (const [id, f] of liveFrames(tabId)) if (!best || f.area > best[1].area) best = [id, f];
  return best;
}

// A player loads a master playlist, then its variant/audio playlists within a few seconds. Group the
// manifests of each frame into such bursts; the first of a burst is the master (ffmpeg/Python picks the
// variant). A new episode or an ad is a new burst.
function manifestBursts(tabId) {
  const bursts = [];
  for (const s of streams.get(tabId) || []) {
    if (/sub|caption|vtt|thumb/i.test(s.url)) continue;
    const b = bursts.findLast((x) => x.frameId === s.frameId && s.at - x.at < 6000);
    if (b) continue;
    bursts.push({ ...s, kind: /\.mpd(\?|#|$)/i.test(s.url) ? "DASH" : "HLS" });
  }
  return bursts;
}

const hostOf = (u) => { try { return new URL(u).hostname; } catch { return "?"; } };

// Every media source Japam could transcribe on this tab, best guess first. Shown in the popup.
function mediaSources(tabId) {
  const best = bestFrame(tabId);
  const frames = new Map(liveFrames(tabId));
  const out = [];
  const bursts = manifestBursts(tabId);
  // The player's current media = the first stream burst after its media last changed (new document or
  // new src/duration). Later bursts in the same frame are usually quality switches (ABR), not new media.
  let current = null;
  if (best) {
    const [fid, f] = best;
    const inFrame = bursts.filter((b) => b.frameId === fid);
    const sameDoc = inFrame.filter((b) => f.doc && b.doc === f.doc);
    const pool = sameDoc.length ? sameDoc : inFrame;
    current = pool.find((b) => b.at >= (f.changed || 0) - 15000) || pool[0] || null;
  }
  for (const b of bursts.slice().reverse()) {               // newest first
    const f = frames.get(b.frameId);
    const vids = f?.videos || [];
    const inPlayer = best && b.frameId === best[0];
    const stale = inPlayer && b !== current;   // previous episode, ad, or a quality switch
    out.push({ url: b.url, headers: b.headers, kind: b.kind, host: hostOf(b.url),
               frame: f ? hostOf(f.page) : "closed frame", at: b.at,
               duration: vids.length === 1 && vids[0].blob ? vids[0].duration : null,
               score: (inPlayer ? (stale ? 50 : 100) : f ? 40 : 0) + (b.at || 0) / 1e13 });
  }
  for (const [id, f] of frames) {
    for (const v of f.videos || []) {
      if (!v.src || out.some((o) => o.url === v.src)) continue;
      const big = best && id === best[0] && v.big;
      out.push({ url: v.src, headers: f.page ? { Referer: f.page } : {}, kind: /\.webm/i.test(v.src) ? "WEBM" : "MP4",
                 host: hostOf(v.src), frame: hostOf(f.page), duration: v.duration, w: v.w, h: v.h,
                 playing: v.playing, score: (big ? 90 : 30) + (v.playing ? 5 : 0) + v.w * v.h / 1e8 });
    }
  }
  return out.sort((a, b) => b.score - a.score);
}

function candidates(tabId) {
  const pick = picks.get(tabId);
  const all = mediaSources(tabId);
  if (pick) {
    const p = all.find((s) => s.url === pick);
    if (p) return [p];
  }
  return all.slice(0, 3);
}

// ---- capture control -----------------------------------------------------------
async function hasOffscreen() {
  const ctx = await chrome.runtime.getContexts({ contextTypes: ["OFFSCREEN_DOCUMENT"] });
  return ctx.length > 0;
}

// ---- the server: started only while Japam is in use ---------------------------------
// Chrome launches the native helper (server/japam-host.sh) while we hold this connection; the helper
// starts the server on localhost with a fresh secret token and kills it when we disconnect, when the
// extension is disabled, or when Chrome closes. Nothing runs or listens otherwise.
const HOST = "com.japam.server";
const IDLE_MS = 3 * 60 * 1000;   // stop the server this long after Japam was last used
let nativePort = null, starting = null, idleTimer = 0, uiOpen = 0;

function touch() {
  clearTimeout(idleTimer);
  idleTimer = setTimeout(() => {
    if (state.capturing || uiOpen > 0) return touch();
    stopServer();
  }, IDLE_MS);
}

function stopServer() {
  try { nativePort?.disconnect(); } catch {}
  nativePort = null;
  return chrome.storage.session.remove("server");
}

async function manualServer() {
  // Helper not installed: use a server started by hand (./start.sh) on the default port, if any.
  try {
    const r = await fetch("http://127.0.0.1:8765/health", { signal: AbortSignal.timeout(1500) });
    if (r.ok) { await chrome.storage.session.set({ server: { port: 8765, token: null, manual: true } }); return { ok: true }; }
  } catch {}
  return { error: "Japam's helper isn't installed yet: run ./install.sh once (or start ./start.sh by hand)." };
}

async function ensureServer() {
  touch();
  const s = (await chrome.storage.session.get("server")).server;
  if (s && nativePort) return { ok: true };
  if (s?.manual) { const r = await manualServer(); if (r.ok) return r; await chrome.storage.session.remove("server"); }
  if (starting) return starting;
  starting = new Promise((resolve) => {
    let port;
    try { port = chrome.runtime.connectNative(HOST); } catch (e) { manualServer().then(resolve); return; }
    let settled = false;
    const done = (r) => { if (!settled) { settled = true; resolve(r); } };
    port.onMessage.addListener(async (m) => {
      if (m.type === "ready") {
        nativePort = port;
        await chrome.storage.session.set({ server: { port: m.port, token: m.token } });
        done({ ok: true });
      } else if (m.type === "error") done({ error: m.message });
    });
    port.onDisconnect.addListener(async () => {
      const err = chrome.runtime.lastError?.message || "";
      if (nativePort === port) nativePort = null;
      await chrome.storage.session.remove("server");
      if (state.capturing) { state.server = "offline"; saveState(); }
      done(/not found|forbidden|access/i.test(err) ? await manualServer() : { error: err || "server stopped" });
    });
  }).finally(() => { starting = null; });
  return starting;
}
setEnsure(ensureServer);

chrome.runtime.onConnect.addListener((p) => {
  if (p.name !== "ui") return;      // the popup holds one of these while it's open
  uiOpen++;
  p.onDisconnect.addListener(() => { uiOpen--; touch(); });
});

async function playheadOf(tabId) {
  const r = await chrome.tabs.sendMessage(tabId, { type: "get-playhead", bestArea: bestArea(tabId) }).catch(() => null);
  return r?.t || 0;
}

async function start(tabId, { forceLive = false, restart = false } = {}) {
  await ready;
  if (state.capturing) await stop({ keepModel: restart });
  const up = await ensureServer();
  if (up.error) throw new Error(up.error);
  if (!forceLive && picks.get(tabId) !== "live") {
    const t = await playheadOf(tabId);
    for (const c of candidates(tabId)) {
      const r = await api.aheadStart(c.url, c.headers, t).catch((e) => ({ error: String(e.message || e) }));
      if (!r.ok) failed.add(c.url);
      if (r.ok) {
        Object.assign(state, { capturing: true, tabId, mode: "ahead", key: r.key, server: "connected", cached: false });
        return started(tabId);
      }
    }
  }
  await startLive(tabId);
  return started(tabId);
}

async function startLive(tabId) {
  const streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tabId });
  if (!(await hasOffscreen())) {
    await chrome.offscreen.createDocument({
      url: "offscreen.html",
      reasons: ["USER_MEDIA"],
      justification: "Capture tab audio to transcribe it locally",
    }).catch((e) => { if (!/single offscreen/i.test(e.message)) throw e; });
  }
  Object.assign(state, { capturing: true, tabId, mode: "live", key: null, server: "connecting", cached: false });
  await saveState();
  let r;
  for (let i = 0; i < 10 && !r; i++) { // the offscreen script may still be loading
    r = await chrome.runtime.sendMessage({ target: "offscreen", type: "start", streamId, ws: await wsUrl() }).catch(() => null);
    if (!r) await new Promise((res) => setTimeout(res, 100));
  }
  if (!r || r.error) {
    await stop();
    throw new Error(r?.error || "offscreen document did not respond");
  }
}

async function started(tabId) {
  await saveState();
  enablePanel(tabId);
  notifyTab(tabId, captureMsg(tabId));
  chrome.action.setBadgeText({ tabId, text: state.cached ? "SAVED" : state.mode === "ahead" ? "SYNC" : "ON" });
  chrome.action.setBadgeBackgroundColor({ color: state.mode === "ahead" ? "#9ece6a" : "#7aa2f7" });
  return { ok: true, mode: state.mode };
}

const captureMsg = (tabId) => ({
  type: "capture-state", capturing: state.capturing && state.tabId === tabId,
  mode: state.mode, key: state.key, bestArea: bestArea(tabId), cached: state.cached,
});

async function stop({ keepModel = false } = {}) {
  await ready;
  const { tabId, mode, key } = state;
  if (mode === "ahead" && key) api.aheadStop(key).catch(() => {});
  if (mode === "ahead" && !keepModel) api.unload().catch(() => {}); // nothing left to transcribe: free the RAM
  if (await hasOffscreen()) {
    try { await chrome.runtime.sendMessage({ target: "offscreen", type: "stop" }); } catch {}
    await chrome.offscreen.closeDocument().catch(() => {});
  }
  Object.assign(state, { capturing: false, tabId: null, mode: null, key: null, server: "idle", cached: false });
  await saveState();
  if (tabId != null) {
    notifyTab(tabId, captureMsg(tabId));
    chrome.action.setBadgeText({ tabId, text: "" });
  }
}

function notifyTab(tabId, msg) {
  chrome.tabs.sendMessage(tabId, msg).catch(() => {});
}

// Largest video area any live frame reported. Messages go to every frame; only the frame
// whose own video is that big acts on them (frame ids go stale on reload, areas don't lie).
function bestArea(tabId) {
  return bestFrame(tabId)?.[1].area || 0;
}
// Biggest video in the *other* frames. A frame compares its own live size against this, so its own
// old size (e.g. still the fullscreen size right after leaving fullscreen) can't make it lose to itself.
function otherArea(tabId, frameId) {
  let best = 0;
  for (const [id, f] of liveFrames(tabId)) if (id !== frameId && f.area > best) best = f.area;
  return best;
}

// ---- history (indexed by video time, so rewinds don't duplicate) ---------------
function similar(a, b) {
  if (a === b) return 1;
  const A = new Set(a), B = new Set(b);
  let common = 0;
  for (const c of A) if (B.has(c)) common++;
  return common / Math.max(A.size, B.size, 1);
}

let historyChain = Promise.resolve();
function addHistory(tabId, page, line) {
  historyChain = historyChain.then(async () => {
    const key = `history:${tabId}`;
    let h = (await chrome.storage.session.get(key))[key];
    if (!h || Array.isArray(h) || h.page !== page) h = { page, lines: [] };
    const same = (x) => x.id === line.id || Math.abs(x.t0 - line.t0) < 0.3
      || (Math.abs(x.t0 - line.t0) < 2 && similar(x.ja, line.ja) > 0.5);
    // A quick draft (ReazonSpeech) is replaced by the final Whisper line for the same moment.
    if (!line.draft) h.lines = h.lines.filter((x) => !(x.draft && (same(x) || Math.abs(x.t0 - line.t0) < 1.5)));
    if (h.lines.some(same)) return;
    const i = h.lines.findIndex((x) => x.t0 > line.t0);
    h.lines.splice(i < 0 ? h.lines.length : i, 0, line);
    if (h.lines.length > HISTORY_MAX) h.lines.splice(0, h.lines.length - HISTORY_MAX);
    await chrome.storage.session.set({ [key]: h });
  }).catch(console.error);
}

// ---- saved transcript: subs stay in the tab, the model leaves RAM ----------------
async function keepSubsAndUnload(tabId) {
  Object.assign(state, { cached: true });
  await saveState();
  await api.unload().catch(() => {});
  notifyTab(tabId, captureMsg(tabId));
  chrome.action.setBadgeText({ tabId, text: "SAVED" });
}

async function freeze(tabId) {
  if (!(state.capturing && state.mode === "ahead" && state.tabId === tabId)) return { error: "not transcribing ahead on this tab" };
  await chrome.tabs.sendMessage(tabId, { type: "freeze", bestArea: bestArea(tabId) }).catch(() => null);
  await keepSubsAndUnload(tabId);
  return { ok: true };
}

let lastRefresh = 0;
async function refreshStream(tabId) {
  // Signed stream URLs expire: hand the server the newest manifest the player requested.
  if (Date.now() - lastRefresh < 20000) return;
  const fresh = candidates(tabId)[0];
  if (!fresh || fresh.url === state.key) return;
  lastRefresh = Date.now();
  await api.aheadRefresh(state.key, fresh.url, fresh.headers).catch(() => {});
}

async function onServerEvent(ev) {
  await ready;
  if (!state.capturing || state.mode !== "live") return;
  const tabId = state.tabId;
  if (ev.type === "line") notifyTab(tabId, { type: "line", line: ev, bestArea: bestArea(tabId) });
  else if (ev.type === "speech_start" || ev.type === "speech_end") {
    notifyTab(tabId, { type: ev.type, bestArea: bestArea(tabId) });
  }
}

// ---- messages --------------------------------------------------------------------
// Content scripts live inside web pages, so they only get the few messages they need. Everything else
// (start, pick a video, stop the server, delete favourites...) is for Japam's own pages only.
const FROM_PAGES = new Set(["video-report", "ahead-poll", "transcript-save", "get-transcript", "history-add",
  "subs", "lookup", "fav-add", "fav-has"]);
const isOwnPage = (sender) => sender.id === chrome.runtime.id && (sender.url || "").startsWith(chrome.runtime.getURL(""));

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (msg.target === "offscreen" || msg.type === "playhead") return false;
  if (!isOwnPage(sender) && !FROM_PAGES.has(msg.type)) { reply({ error: "not allowed" }); return false; }
  const handle = async () => {
    await ready;
    const tabId = sender.tab?.id;
    switch (msg.type) {
      case "get-state": return { ...state };
      case "start": return start(msg.tabId, { forceLive: !!msg.forceLive });
      case "stop": await stop(); touch(); return { ok: true };
      case "ensure-server": return ensureServer();
      case "server-stop": if (state.capturing) await stop(); await stopServer(); return { ok: true };
      case "server-running": return { running: !!nativePort || !!(await chrome.storage.session.get("server")).server?.manual };
      case "server-event": await onServerEvent(msg.event); return;
      case "server-status":
        state.server = msg.status;
        if (msg.engine) state.engine = msg.engine;
        await saveState();
        return;
      case "capture-ended": if (state.mode === "live") await stop(); return;
      case "video-report": {
        if (tabId == null) return;
        if (!videoFrames.has(tabId)) videoFrames.set(tabId, new Map());
        const frames = videoFrames.get(tabId);
        const prev = frames.get(sender.frameId);
        if (msg.area > 0) {
          const doc = sender.documentId || null;
          // New document in this frame, or the player swapped its media (next episode, ad ended...).
          const changed = !prev || prev.doc !== doc || (prev.sig && msg.sig && prev.sig !== msg.sig);
          frames.set(sender.frameId, { area: msg.area, src: msg.src, page: sender.url || msg.page, sig: msg.sig, doc,
            videos: msg.videos || [], seen: Date.now(), changed: changed ? Date.now() : prev.changed });
          if (changed) mediaChanged(tabId);  // no-op unless Japam runs here and the best media differs
        } else frames.delete(sender.frameId);
        saveFrames();
        return { ...captureMsg(tabId), otherArea: otherArea(tabId, sender.frameId) };
      }
      case "ahead-poll": {
        if (!(state.capturing && state.mode === "ahead" && state.tabId === tabId)) return { stop: true };
        const r = await api.aheadPoll(state.key, msg.have, msg.epoch, msg.t);
        if (r.error) refreshStream(tabId);
        return { ...r, bestArea: bestArea(tabId), otherArea: otherArea(tabId, sender.frameId) };
      }
      case "freeze": return freeze(msg.tabId);
      case "list-media": {
        await refreshFrames(msg.tabId);
        return { sources: mediaSources(msg.tabId).map(({ headers, score, ...m }) => m),
                 pick: picks.get(msg.tabId) || null, current: state.tabId === msg.tabId ? state.key : null };
      }
      case "pick-media": {
        if (msg.url) picks.set(msg.tabId, msg.url); else picks.delete(msg.tabId);
        savePicks();
        if (state.capturing && state.tabId === msg.tabId) return start(msg.tabId, { restart: true });
        return { ok: true };
      }
      case "transcript-save": {
        if (tabId == null) return;
        await chrome.storage.session.set({ [`transcript:${tabId}`]:
          { page: sender.tab.url, key: msg.key, until: msg.until, complete: msg.complete, lines: msg.lines } });
        if (msg.complete && state.tabId === tabId && !state.cached) await keepSubsAndUnload(tabId);
        return { ok: true };
      }
      case "get-transcript": {
        const t = (await chrome.storage.session.get(`transcript:${tabId}`))[`transcript:${tabId}`];
        return t && t.page === sender.tab?.url ? t : null;
      }
      case "history-add": if (tabId != null) addHistory(tabId, sender.tab.url, msg.line); return;
      case "subs":
        if (tabId != null) {
          await chrome.storage.session.set({ [`subs:${tabId}`]:
            { page: sender.tab.url, source: "track", label: msg.label, cues: msg.cues } });
        }
        return;
      case "subs-ensure": {
        const tab = await chrome.tabs.get(msg.tabId).catch(() => null);
        if (tab) await ensureSubs(msg.tabId, tab.url);
        return;
      }
      case "lookup": return api.lookup(msg.word, msg.lemma);
      case "fav-add": return api.favAdd(msg.item);
      case "fav-has": return api.favHas(msg.word, msg.lemma);
      case "fav-search": return api.favSearch(msg.q);
      case "fav-delete": return api.favDelete(msg.id);
    }
  };
  handle().then(
    (r) => reply(r),
    (e) => reply({ error: String(e.message || e) }),
  );
  return true;
});

chrome.commands.onCommand.addListener(async (cmd, tab) => {
  if (cmd !== "toggle-capture") return;
  await ready;
  if (state.capturing && state.tabId === tab?.id) await stop();
  else if (tab?.id != null) await start(tab.id).catch(console.error);
});

chrome.tabs.onRemoved.addListener(async (tabId) => {
  videoFrames.delete(tabId);
  streams.delete(tabId);
  subFiles.delete(tabId);
  picks.delete(tabId);
  chrome.storage.session.remove(`subs:${tabId}`);
  saveFrames();
  saveStreams();
  chrome.storage.session.remove([`history:${tabId}`, `transcript:${tabId}`]);
  await ready;
  if (state.tabId === tabId) await stop();
});

// Top-level navigation. (Tab status also goes "loading" when any iframe loads, e.g. ads: that must not
// wipe what we know about the player frame, and that used to leave the overlay dead until a page reload.)
chrome.tabs.onUpdated.addListener(async (tabId, info) => {
  if (!info.url) return;
  await ready;
  if (info.status === "loading") {
    // Full page load: every frame is replaced; their content scripts report again.
    if (videoFrames.delete(tabId)) saveFrames();
    if (streams.delete(tabId)) saveStreams();
    subFiles.delete(tabId);
  }
  if (picks.delete(tabId)) savePicks();
  // New episode/page (also same-document URL changes on single-page sites): re-pick the media.
  if (state.capturing && state.tabId === tabId) mediaChanged(tabId);
});

// The player's media changed while Japam runs on that tab: once the new stream has shown up,
// restart on it (keeping the model loaded). Retries for a while because players load lazily.
const switchTimers = new Map();
function mediaChanged(tabId) {
  if (!(state.capturing && state.tabId === tabId)) return;
  clearTimeout(switchTimers.get(tabId));
  let tries = 0;
  const check = async () => {
    switchTimers.delete(tabId);
    if (!(state.capturing && state.tabId === tabId)) return;
    const next = candidates(tabId)[0];
    if (state.mode === "live") return;            // live capture follows the tab's audio anyway
    if (!next) {                                  // player not loaded yet: look again (a new stream also triggers this)
      if (tries++ < 6) switchTimers.set(tabId, setTimeout(check, 2500));
      return;
    }
    if (next.url === state.key || failed.has(next.url)) return;   // same media, or one that can't be read
    console.info("[japam] media changed, restarting on", next?.url);
    await start(tabId, { restart: true }).catch(console.error);
  };
  switchTimers.set(tabId, setTimeout(check, 3000));
}

// Ask every frame to report its videos now (used before showing the source list).
async function refreshFrames(tabId) {
  await chrome.tabs.sendMessage(tabId, { type: "report-now" }).catch(() => {});
  await new Promise((r) => setTimeout(r, 250));
}

// Side panel only exists on tabs where the user started Japam / opened the panel.
function enablePanel(tabId) {
  return chrome.sidePanel.setOptions({ tabId, path: `sidepanel.html?tab=${tabId}`, enabled: true });
}
chrome.runtime.onInstalled.addListener(() => chrome.sidePanel.setOptions({ enabled: false }));
chrome.runtime.onStartup.addListener(() => chrome.sidePanel.setOptions({ enabled: false }));
