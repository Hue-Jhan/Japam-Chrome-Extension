// Settings panel shared by the popup and the side panel: speech model picker, display options, server.
import { api, DEFAULT_SETTINGS } from "./api.js";

const CSS = `
.st > section + section { margin-top: 18px; }
.st h2 { font-size: 11px; letter-spacing: .08em; text-transform: uppercase; color: var(--muted); margin: 0 0 6px; font-weight: 600; }
.st .models { display: grid; gap: 6px; }
.st .model { display: grid; grid-template-columns: 16px 1fr auto; gap: 2px 10px; align-items: start; text-align: left;
  background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 9px 11px; cursor: pointer;
  color: var(--text); font: inherit; width: 100%; }
.st .model:hover { border-color: #3a4152; }
.st .model.on { border-color: var(--accent); background: rgba(122,162,247,.08); }
.st .model:disabled { cursor: progress; }
.st .radio { width: 14px; height: 14px; border-radius: 50%; border: 2px solid var(--muted); margin-top: 2px; }
.st .model.on .radio { border-color: var(--accent); background: radial-gradient(var(--accent) 45%, transparent 50%); }
.st .name { font-weight: 600; }
.st .tag { font-size: 10px; font-weight: 700; letter-spacing: .05em; color: #0d1117; background: var(--ok);
  border-radius: 4px; padding: 1px 5px; margin-left: 6px; vertical-align: 1px; }
.st .desc { grid-column: 2 / 4; color: var(--muted); font-size: 12px; line-height: 1.35; }
.st .meta { grid-column: 2 / 4; display: flex; gap: 14px; font-size: 11px; color: var(--muted); margin-top: 3px; align-items: center; }
.st .dots { letter-spacing: 1px; color: var(--accent); } .st .dots i { color: var(--line); font-style: normal; }
.st .state { font-size: 11px; color: var(--muted); white-space: nowrap; }
.st .state.dl { color: var(--star); }
.st .spin { display: inline-block; width: 10px; height: 10px; border: 2px solid var(--accent); border-right-color: transparent;
  border-radius: 50%; animation: st-spin .8s linear infinite; vertical-align: -1px; }
@keyframes st-spin { to { transform: rotate(360deg); } }
.st .note { font-size: 12px; color: var(--muted); margin: 6px 0 0; line-height: 1.4; }
.st .note.err { color: var(--danger); }
.st label { display: grid; gap: 4px; font-size: 13px; }
.st label.row { display: flex; align-items: center; gap: 8px; }
.st .val { color: var(--muted); float: right; font-variant-numeric: tabular-nums; }
.st .seg { display: inline-flex; border: 1px solid var(--line); border-radius: 8px; overflow: hidden; }
.st .seg button { border: 0; border-radius: 0; background: var(--surface); padding: 4px 10px; font-size: 12px; }
.st .seg button.on { background: var(--accent); color: #0d1117; font-weight: 600; }
.st .rowsplit { display: flex; justify-content: space-between; align-items: center; gap: 8px; font-size: 13px; }
.st code { background: var(--surface2); padding: 1px 5px; border-radius: 4px; }
.st .store { display: grid; gap: 6px; }
.st .srow { display: grid; grid-template-columns: 1fr auto; gap: 2px 8px; align-items: center; font-size: 13px;
  background: var(--surface); border: 1px solid var(--line); border-radius: 8px; padding: 7px 9px; }
.st .srow .sz { color: var(--muted); font-variant-numeric: tabular-nums; font-size: 12px; }
.st .srow .pth { grid-column: 1 / 3; color: var(--muted); font: 11px ui-monospace, monospace; word-break: break-all; }
.st .srow .acts { display: flex; gap: 6px; grid-column: 1 / 3; flex-wrap: wrap; }
.st .srow button, .st .small { font-size: 11px; padding: 2px 8px; }
.st .danger:hover { border-color: var(--danger); color: var(--danger); }
.st .bar { height: 4px; background: var(--surface2); border-radius: 2px; overflow: hidden; grid-column: 1 / 3; }
.st .bar i { display: block; height: 100%; background: var(--accent); }
`;

const h = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
};

export async function mountSettings(root) {
  if (!document.getElementById("st-css")) {
    const s = h("style"); s.id = "st-css"; s.textContent = CSS; document.head.append(s);
  }
  root.classList.add("st");
  root.innerHTML = `
    <section><h2>Speech model</h2><div class="models"></div><p class="note" id="st-mnote"></p></section>
    <section><h2>Subtitles on the video</h2>
      <div style="display:grid;gap:10px">
        <label>Font size <span class="val" id="st-fontv"></span><input id="st-font" type="range" min="14" max="56" step="1"></label>
        <label>Height above video bottom <span class="val" id="st-offv"></span><input id="st-off" type="range" min="0" max="0.8" step="0.01"></label>
        <label class="row"><input id="st-ja" type="checkbox"> Show Japanese above Romaji</label>
        <label class="row"><input id="st-badge" type="checkbox"> Show how far ahead it's transcribed (corner of the video)</label>
        <div class="rowsplit">Max line length <span class="seg" id="st-max">
          <button data-v="short">short</button><button data-v="medium">medium</button><button data-v="long">long</button><button data-v="off">off</button></span></div>
        <p class="note" style="margin:0">Long lines are split into chunks shown one after another.</p>
      </div></section>
    <section><h2>History panel</h2>
      <div class="rowsplit">English line <span class="seg" id="st-en">
        <button data-v="hover">on hover</button><button data-v="inline">always</button><button data-v="off">off</button></span></div>
    </section>
    <section><h2>Storage</h2><div class="store" id="st-store"></div><p class="note" id="st-stnote"></p></section>
    <section><h2>Server</h2><div class="rowsplit"><span id="st-srv">…</span><button id="st-stop">Stop now</button></div>
      <p class="note" id="st-srvnote"></p></section>`;
  const $ = (id) => root.querySelector("#" + id);

  // ---- display settings ----
  const s = await chrome.storage.sync.get(DEFAULT_SETTINGS);
  const show = () => {
    $("st-fontv").textContent = `${$("st-font").value}px`;
    $("st-offv").textContent = `${Math.round($("st-off").value * 100)}%`;
  };
  $("st-font").value = s.fontSize; $("st-off").value = s.offset;
  $("st-ja").checked = s.showJapanese; $("st-badge").checked = s.showAheadBadge;
  show();
  $("st-font").oninput = () => { show(); chrome.storage.sync.set({ fontSize: +$("st-font").value }); };
  $("st-off").oninput = () => { show(); chrome.storage.sync.set({ offset: +$("st-off").value }); };
  $("st-ja").onchange = () => chrome.storage.sync.set({ showJapanese: $("st-ja").checked });
  $("st-badge").onchange = () => chrome.storage.sync.set({ showAheadBadge: $("st-badge").checked });
  const maxSeg = $("st-max");
  const paintMax = (v) => maxSeg.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.v === v));
  paintMax(s.maxLine);
  maxSeg.onclick = (e) => { const v = e.target.dataset?.v; if (!v) return; paintMax(v); chrome.storage.sync.set({ maxLine: v }); };
  const seg = $("st-en");
  const paintSeg = (v) => seg.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.v === v));
  paintSeg(s.historyEnglish);
  seg.onclick = (e) => {
    const v = e.target.dataset?.v; if (!v) return;
    paintSeg(v); chrome.storage.sync.set({ historyEnglish: v });
  };
  chrome.storage.onChanged.addListener((ch, area) => {
    if (area !== "sync") return;
    if (ch.offset) { $("st-off").value = ch.offset.newValue; show(); }
    if (ch.historyEnglish) paintSeg(ch.historyEnglish.newValue);
  });

  // ---- model picker ----
  let sig = "";
  async function refresh() {
    let st;
    let running = true;
    try {
      st = await api.engines();
      chrome.storage.local.set({ enginesCache: st.engines });
    } catch {
      // Not running (the normal state when Japam isn't in use): show the last known model list.
      running = false;
      const { enginesCache } = await chrome.storage.local.get("enginesCache");
      const { engineChoice } = await chrome.storage.local.get("engineChoice");
      if (!enginesCache) {
        $("st-srv").innerHTML = `<span class="pill">off</span>`;
        $("st-srvnote").textContent = "Starts by itself when you press Start on a video, and stops 3 min after you're done.";
        $("st-stop").disabled = true;
        return;
      }
      st = { engines: enginesCache, active: engineChoice || enginesCache[0]?.id, loading: null, error: null };
    }
    $("st-srv").innerHTML = running ? `<span class="pill ok">running</span>` : `<span class="pill">off</span>`;
    $("st-srvnote").textContent = running
      ? "Stops by itself 3 min after you stop using Japam (or now, with the button)."
      : "Starts by itself when you press Start on a video, and stops 3 min after you're done.";
    $("st-stop").disabled = !running;
    const next = JSON.stringify([st.active, st.loading, st.error, st.engines.map((e) => e.installed)]);
    if (next === sig) return;
    sig = next;
    const box = root.querySelector(".models");
    box.textContent = "";
    for (const e of st.engines) {
      const b = h("button", "model" + ((st.loading || st.active) === e.id ? " on" : ""));
      b.disabled = !!st.loading;
      const name = h("span", "name", e.label);
      if (e.id === "whisper-turbo") name.append(h("span", "tag", "BEST"));
      const state = h("span", "state");
      if (st.loading === e.id) state.innerHTML = `<span class="spin"></span> loading`;
      else if (st.active === e.id) state.textContent = "in use";
      else if (!e.installed) { state.textContent = `↓ ${e.size}`; state.classList.add("dl"); }
      const meta = h("div", "meta");
      const acc = h("span"); acc.innerHTML = `accuracy <span class="dots">${"●".repeat(e.accuracy)}<i>${"●".repeat(5 - e.accuracy)}</i></span>`;
      meta.append(acc, h("span", null, `speed ${e.speed}`), h("span", null, `RAM ${e.ram}`));
      b.append(h("span", "radio"), name, state, h("div", "desc", e.hint), meta);
      b.onclick = async () => {
        if (st.active === e.id || st.loading) return;
        chrome.storage.local.set({ engineChoice: e.id });
        await api.setEngine(e.id).catch(() => {});   // starts the server if needed (model loads on first use)
        sig = ""; refresh();
      };
      box.append(b);
    }
    const note = $("st-mnote");
    note.className = "note" + (st.error ? " err" : "");
    note.textContent = st.error ? `Couldn't load: ${st.error}`
      : st.loading ? "Loading… a first-time download can take a few minutes. The current model keeps working meanwhile."
      : "Used when subtitles are made ahead (SYNC). Live mode always uses ReazonSpeech, because Whisper is ~9 s per line live on this CPU.";
  }
  $("st-stop").onclick = async () => {
    await chrome.runtime.sendMessage({ type: "server-stop" });
    sig = ""; refresh();
  };
  // ---- storage: where things are kept, sizes, cleaning ----
  const fmtB = (n) => n >= 1 << 30 ? `${(n / (1 << 30)).toFixed(1)} GB` : n >= 1 << 20 ? `${(n / (1 << 20)).toFixed(1)} MB`
    : `${Math.max(1, Math.round(n / 1024))} KB`;
  const SESSION_QUOTA = 10 * 1024 * 1024; // chrome.storage.session limit
  const storeBox = $("st-store");
  async function sessionUse() {
    const names = chrome.storage.session.getKeys ? await chrome.storage.session.getKeys()
      : Object.keys(await chrome.storage.session.get(null));
    const keys = names.filter((k) => /^(history|transcript|subs):/.test(k));
    const tabs = new Set(keys.filter((k) => k.startsWith("history:")).map((k) => k.split(":")[1]));
    const bytes = keys.length ? await chrome.storage.session.getBytesInUse(keys) : 0;
    const total = await chrome.storage.session.getBytesInUse(null);
    return { keys, tabs: tabs.size, bytes, total };
  }
  async function paintStorage(report, when) {
    storeBox.textContent = "";
    // History lives in Chrome's memory (chrome.storage.session), never on disk.
    const u = await sessionUse();
    const hist = h("div", "srow");
    hist.append(h("span", null, "History & saved subtitles"), h("span", "sz", `${fmtB(u.bytes)} · ${u.tabs} tab${u.tabs === 1 ? "" : "s"}`));
    const bar = h("div", "bar"); const fill = h("i"); fill.style.width = `${Math.min(100, (u.total / SESSION_QUOTA) * 100)}%`;
    bar.title = `${fmtB(u.total)} of Chrome's ${fmtB(SESSION_QUOTA)} session storage`; bar.append(fill);
    hist.append(bar, h("span", "pth", "In Chrome's memory only (not on disk), gone when you close the tab or Chrome."));
    const ha = h("div", "acts"); const clr = h("button", "danger", "Clear all history");
    clr.onclick = async () => {
      if (!confirm("Clear the history and saved subtitles of every tab?")) return;
      const now = await sessionUse(); await chrome.storage.session.remove(now.keys); paintStorage(report, when);
    };
    ha.append(clr); hist.append(ha); storeBox.append(hist);
    if (!report) {
      const row = h("div", "srow");
      row.append(h("span", null, "Files on disk"), h("span", "sz", "-"),
        h("span", "pth", "Favourites, dictionary, models, log. Sizes need the server (it starts for a moment)."));
      const a = h("div", "acts"); const chk = h("button", null, "Show folder & sizes");
      chk.onclick = () => loadStorage(true); a.append(chk); row.append(a); storeBox.append(row);
      return;
    }
    const dir = h("div", "srow");
    dir.append(h("span", null, "Data folder"), h("span", "sz", ""), h("span", "pth", report.data_dir));
    const da = h("div", "acts");
    const open = h("button", null, "Open folder"); open.onclick = () => api.reveal("data").catch((e) => note(e.message, true));
    const copy = h("button", null, "Copy path");
    copy.onclick = async () => { await navigator.clipboard.writeText(report.data_dir); copy.textContent = "Copied"; };
    da.append(open, copy); dir.append(da); storeBox.append(dir);
    for (const f of report.files) {
      const r = h("div", "srow");
      r.append(h("span", null, f.label), h("span", "sz", f.bytes ? fmtB(f.bytes) : "-"), h("span", "pth", f.path));
      if (f.id === "log") {
        const a = h("div", "acts"); const b = h("button", "danger", "Clear log");
        b.onclick = async () => { await api.clearLog(); loadStorage(true); }; a.append(b); r.append(a);
      }
      storeBox.append(r);
    }
    const active = (await chrome.storage.local.get("engineChoice")).engineChoice;
    for (const m of report.models.filter((x) => x.bytes > 0)) {
      const r = h("div", "srow");
      r.append(h("span", null, `Model · ${m.label}`), h("span", "sz", fmtB(m.bytes)), h("span", "pth", m.path));
      if (m.deletable) {
        const a = h("div", "acts"); const b = h("button", "danger", "Delete download");
        b.disabled = m.id === active; if (b.disabled) b.title = "In use, pick another model first";
        b.onclick = async () => {
          if (!confirm(`Delete ${m.label} (${fmtB(m.bytes)})? It downloads again if you pick it later.`)) return;
          b.disabled = true;
          try { await api.deleteModel(m.id); sig = ""; refresh(); } catch (e) { note(e.message, true); }
          loadStorage(true);
        };
        a.append(b); r.append(a);
      }
      storeBox.append(r);
    }
    $("st-stnote").textContent = when ? `Sizes as of ${new Date(when).toLocaleString()}.` : "";
  }
  const note = (t, err) => { const n = $("st-stnote"); n.textContent = t; n.className = "note" + (err ? " err" : ""); };
  async function loadStorage(start) {
    try {
      const r = await api.storage(start);
      await chrome.storage.local.set({ storageCache: { r, at: Date.now() } });
      paintStorage(r, null);
    } catch {
      const { storageCache } = await chrome.storage.local.get("storageCache");
      paintStorage(storageCache?.r || null, storageCache?.at);
    }
  }
  loadStorage(false);
  chrome.storage.onChanged.addListener((ch, area) => {
    if (area === "session" && Object.keys(ch).some((k) => /^(history|transcript):/.test(k))) {
      clearTimeout(storeBox._t); storeBox._t = setTimeout(() => loadStorage(false), 5000);
    }
  });

  await refresh();
  return setInterval(() => { if (document.visibilityState === "visible") refresh(); }, 1500);
}
