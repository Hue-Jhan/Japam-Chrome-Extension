// Talks to the local Japam server. Used by the service worker, popup and side panel.
//
// The server isn't always running: the service worker starts it through Chrome's native messaging
// (a helper Chrome launches only while Japam holds the connection) and stores where it listens plus
// a per-launch secret token in chrome.storage.session (readable by extension pages only).

let ensure = () => chrome.runtime.sendMessage({ type: "ensure-server" }); // pages ask the worker
export function setEnsure(fn) { ensure = fn; }                            // the worker does it itself

let lastEnsure = 0;
async function conf(start = true) {
  let s = (await chrome.storage.session.get("server")).server;
  if (!s && !start) throw new Error("stopped");
  // Not running yet, or ping the worker now and then so it knows Japam is in use (idle timer).
  if (!s || Date.now() - lastEnsure > 20000) {
    lastEnsure = Date.now();
    const r = await ensure();
    if (r?.error) throw new Error(r.error);
    s = (await chrome.storage.session.get("server")).server;
  }
  if (!s) throw new Error("server not running");
  return s;
}

export async function wsUrl() {
  const s = await conf();
  return `ws://127.0.0.1:${s.port}/ws${s.token ? `?token=${encodeURIComponent(s.token)}` : ""}`;
}

async function req(path, opts = {}, timeout = 4000, start = true) {
  const s = await conf(start);
  const headers = { ...(opts.headers || {}), ...(s.token ? { "X-Japam-Token": s.token } : {}) };
  const r = await fetch(`http://127.0.0.1:${s.port}${path}`, { ...opts, headers, signal: AbortSignal.timeout(timeout) });
  if (!r.ok) throw new Error(`server ${r.status}`);
  return r.json();
}

export const api = {
  // status checks never start the server; everything else does (on demand)
  health: () => req("/health", {}, 4000, false),
  lookup: (word, lemma) =>
    req(`/lookup?word=${encodeURIComponent(word || "")}&lemma=${encodeURIComponent(lemma || "")}`),
  favHas: (word, lemma) => req(`/favorites/has?word=${encodeURIComponent(word || "")}&lemma=${encodeURIComponent(lemma || "")}`),
  favSearch: (q) => req(`/favorites?q=${encodeURIComponent(q || "")}`),
  favAdd: (item) =>
    req("/favorites", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(item) }),
  favDelete: (id) => req(`/favorites/${id}`, { method: "DELETE" }),
  favDeleteMany: (ids) => post("/favorites/delete", { ids }),
  favOrder: (ids) => post("/favorites/order", { ids }),
  storage: (start = true) => req("/storage", {}, 15000, start),
  reveal: (what) => post("/storage/reveal", { what }),
  clearLog: () => post("/storage/clear-log", {}),
  deleteModel: (id) => post("/storage/delete-model", { id }, 60000),
  engines: (start = false) => req("/engines", {}, 4000, start),
  setEngine: (id) => post("/engine", { id }),
  aheadStart: (url, headers, playhead) => post("/ahead/start", { url, headers, playhead }, 20000),
  aheadPoll: (key, have, epoch, t) =>
    req(`/ahead/poll?key=${encodeURIComponent(key)}&have=${have}&epoch=${epoch}&t=${t}`),
  aheadStop: (key) => post("/ahead/stop", { key }),
  unload: () => post("/unload", {}),
  aheadRefresh: (key, url, headers) => post("/ahead/refresh", { key, url, headers }),
};

function post(path, body, timeout) {
  return req(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }, timeout);
}

export const DEFAULT_SETTINGS = {
  fontSize: 26,      // px, Romaji line
  offset: 0.25,      // fraction of video height above the bottom edge
  showJapanese: true,
  showAheadBadge: true,     // small "+3:42 ready" pill in the video corner (ahead mode)
  historyEnglish: "hover",  // English line in the history panel: hover | inline | off
  maxLine: "medium",        // split long subtitles on screen: short | medium | long | off
};
