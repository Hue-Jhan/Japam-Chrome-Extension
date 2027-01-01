import { api } from "./shared/api.js";
import { mountSettings } from "./shared/settings.js";

const $ = (id) => document.getElementById(id);
const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
let state = await chrome.runtime.sendMessage({ type: "get-state" });
let serverOk = false;
chrome.runtime.connect({ name: "ui" }); // keeps a running server alive while the popup is open

async function refresh() {
  state = await chrome.runtime.sendMessage({ type: "get-state" });
  try { const h = await api.health(); serverOk = h.ok; state.engine ||= h.engine; } catch { serverOk = false; }
  const here = state.capturing && state.tabId === tab.id;
  const s = $("status");
  if (!serverOk && !here) { s.className = "pill"; s.textContent = "off"; }
  else if (here) { s.className = "pill live"; s.textContent = state.mode === "ahead" ? "in sync" : "listening"; }
  else { s.className = "pill ok"; s.textContent = "ready"; }
  const t = $("toggle");
  t.disabled = false;
  t.textContent = here ? "Stop" : "Start";
  t.classList.toggle("stop", here);
  $("freeze").style.display = here && state.mode === "ahead" && !state.cached ? "block" : "none";
  const hint = $("hint");
  if (!serverOk && !here) hint.textContent = "Nothing is running. Press Start on a video: the speech server starts then, and stops 3 min after you're done.";
  else if (state.capturing && !here) hint.textContent = "Capturing another tab. Press Start here to switch.";
  else if (here && state.cached) hint.textContent = "Model stopped. The subtitles made so far stay on this page until you close the tab. Press Start to continue transcribing.";
  else if (here && state.mode === "ahead") hint.textContent = "Ahead mode: the video's audio is transcribed in advance, so subtitles are in sync, no delay.";
  else if (here) hint.textContent = "Live mode (couldn't read this player's stream): Romaji appears ~0.5–1 s after each line.";
  else hint.textContent = "Play the video, then press Start (Alt+Shift+R).";
}

$("toggle").addEventListener("click", async () => {
  const here = state.capturing && state.tabId === tab.id;
  const t = $("toggle");
  t.disabled = true;
  if (!here) {
    // Turn red right away: starting the server and finding the stream takes a few seconds.
    t.textContent = "Starting…"; t.classList.add("stop");
    $("status").className = "pill live"; $("status").textContent = "starting";
    $("hint").textContent = "Starting the speech server and finding the video's audio…";
  } else { t.textContent = "Stopping…"; t.classList.remove("stop"); }
  const r = await chrome.runtime.sendMessage(here ? { type: "stop" } : { type: "start", tabId: tab.id });
  if (r?.error) $("hint").textContent = `Error: ${r.error}`;
  await refresh();
  if (r?.error) $("hint").textContent = `Error: ${r.error}`;
});

$("freeze").addEventListener("click", async () => {
  $("freeze").disabled = true;
  await chrome.runtime.sendMessage({ type: "freeze", tabId: tab.id });
  $("freeze").disabled = false;
  refresh();
});

$("panel").addEventListener("click", async () => {
  // setOptions must not be awaited: open() has to run inside the click's user gesture.
  chrome.sidePanel.setOptions({ tabId: tab.id, path: `sidepanel.html?tab=${tab.id}`, enabled: true });
  await chrome.sidePanel.open({ tabId: tab.id });
  window.close();
});

// ---- which video to transcribe (pages can have several: ads, trailers, multiple players) ----
const fmtDur = (t) => t ? `${Math.floor(t / 60)}:${String(Math.round(t % 60)).padStart(2, "0")}` : "";
const ago = (at) => { const s = Math.round((Date.now() - at) / 1000); return s < 60 ? `${s}s ago` : `${Math.round(s / 60)} min ago`; };
let srcSig = "";
async function refreshSources() {
  const r = await chrome.runtime.sendMessage({ type: "list-media", tabId: tab.id }).catch(() => null);
  if (!r?.sources) return;
  const sig = JSON.stringify([r.sources.map((x) => [x.url, x.duration, x.playing]), r.pick, r.current]);
  if (sig === srcSig) return;
  srcSig = sig;
  const list = $("srcList");
  list.textContent = "";
  const row = (on, title, sub, value, kind, now) => {
    const b = document.createElement("button");
    b.className = "src" + (on ? " on" : "");
    const radio = document.createElement("span"); radio.className = "radio";
    const t = document.createElement("span");
    if (kind) { const k = document.createElement("span"); k.className = "k"; k.textContent = kind; t.append(k); }
    t.append(title);
    if (now) { const n = document.createElement("span"); n.className = "now"; n.textContent = "  ● transcribing"; t.append(n); }
    const s2 = document.createElement("span"); s2.className = "sub"; s2.textContent = sub;
    b.append(radio, t, s2);
    b.onclick = async () => {
      list.querySelectorAll(".src").forEach((x) => x.classList.remove("on")); b.classList.add("on");
      const res = await chrome.runtime.sendMessage({ type: "pick-media", tabId: tab.id, url: value });
      if (res?.error) $("hint").textContent = `Error: ${res.error}`;
      srcSig = ""; refreshSources(); refresh();
    };
    list.append(b);
  };
  const auto = r.sources[0];
  row(!r.pick, "Auto", auto ? `best guess: ${auto.kind} from ${auto.host}` : "no video found yet, play it first", null);
  r.sources.forEach((x) => {
    const bits = [x.duration ? fmtDur(x.duration) : "", x.w ? `${x.w}×${x.h}` : "", x.playing ? "playing" : "",
                  x.at ? `seen ${ago(x.at)}` : "", `in ${x.frame}`].filter(Boolean).join(" · ");
    row(r.pick === x.url, x.host, `${bits}\n${x.url.slice(0, 90)}${x.url.length > 90 ? "…" : ""}`, x.url, x.kind,
        r.current === x.url);
  });
  row(r.pick === "live", "Tab audio (live)", "works with any player, ~1 s behind", "live", "LIVE",
      r.current == null && state.capturing && state.tabId === tab.id && state.mode === "live");
  const picked = r.sources.find((x) => x.url === r.pick);
  $("srcNow").textContent = r.pick === "live" ? "tab audio (live)"
    : picked ? `${picked.kind} · ${picked.host}` : `auto${auto ? ` · ${auto.kind} · ${auto.host}` : ""}`;
  $("src").title = `${r.sources.length} video source(s) found on this page`;
}
$("src").addEventListener("toggle", () => { srcSig = ""; refreshSources(); });
refreshSources();
setInterval(refreshSources, 3000);

mountSettings($("settings"));
await refresh();
setInterval(refresh, 1500);
