import { mountSettings } from "./shared/settings.js";
import { api } from "./shared/api.js";
import { englishFor } from "./shared/subs.js";

const C = globalThis.JapamCard;
const $ = (id) => document.getElementById(id);
const send = (msg) => chrome.runtime.sendMessage(msg).catch((e) => ({ error: String(e) }));
const style = document.createElement("style");
style.textContent = C.CSS;
document.head.append(style);

let tabId = null;
let prefs = await chrome.storage.sync.get({ historyEnglish: "hover" });

// ---- views (History / Favourites / ⚙ Settings) ----
let settingsMounted = false;
function showView(name) {
  document.querySelectorAll("nav button").forEach((x) => x.classList.toggle("on", x.dataset.view === name));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("on", v.id === name));
  $("gear").classList.toggle("on", name === "settingsView");
  $("tl").style.display = name === "history" ? "" : "none";
  if (name === "favs") { loadFavs(); $("q").focus(); }
  if (name === "settingsView" && !settingsMounted) { settingsMounted = true; mountSettings($("settingsView")); }
}
for (const b of document.querySelectorAll("nav button")) b.addEventListener("click", () => showView(b.dataset.view));
$("gear").addEventListener("click", () => showView($("gear").classList.contains("on") ? "history" : "settingsView"));

// ---- word card dock ----
function openCard(token, line) {
  $("dock").textContent = "";
  $("dock").append(C.buildCard({ token, line }, async (msg) => {
    const r = await send(msg);
    if (msg.type === "fav-add") loadFavs();
    return r;
  }, () => { $("dock").textContent = ""; }));
}
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("dock").textContent = ""; });

// ---- English (the site's own subtitles), matched to history lines by time ----
let cues = [];
const applyEnglishMode = () => {
  document.body.classList.toggle("en-off", prefs.historyEnglish === "off");
  document.body.classList.toggle("en-hover", prefs.historyEnglish === "hover");
};
applyEnglishMode();
async function loadSubs() {
  const key = `subs:${tabId}`;
  cues = (await chrome.storage.session.get(key))[key]?.cues || [];
  for (const l of lines) fillEnglish(l);
}
function fillEnglish(l) {
  const el = els.get(l.id)?.querySelector(".h-en");
  if (el) el.textContent = englishFor(cues, l.t0, l.t1) || "";
}
const pop = $("enPop");
function showPop(el, l) {
  if (prefs.historyEnglish !== "hover") return;
  const en = cues.length ? englishFor(cues, l.t0, l.t1) : null;
  pop.innerHTML = "";
  const small = document.createElement("small");
  small.textContent = cues.length ? `ENGLISH SUBS · ${fmtVideo(l.t0)}` : "ENGLISH";
  pop.append(small, cues.length ? (en || "(no English line here)") : "No English subtitles found on this player yet.");
  pop.style.display = "block";
  // below the line, or above it when it's near the bottom of the panel
  const below = el.offsetTop + el.offsetHeight + 2;
  const fits = below + pop.offsetHeight <= main.scrollTop + main.clientHeight - 4;
  pop.style.top = `${fits ? below : Math.max(main.scrollTop + 4, el.offsetTop - pop.offsetHeight - 2)}px`;
}
const hidePop = () => { pop.style.display = "none"; };

// ---- history (sorted by video time; current line follows the video) ----
const main = $("main");
const els = new Map(); // line id -> element
let lines = [];
let currentId = null;
let follow = true, ourScroll = false;

main.addEventListener("scroll", () => {
  hidePop();
  if (ourScroll) { ourScroll = false; return; }
  if (follow && $("history").classList.contains("on")) { follow = false; $("jumper").style.display = "block"; }
});
$("jumper").addEventListener("click", () => {
  follow = true; $("jumper").style.display = "none";
  scrollToCurrent(true);
});

const fmtVideo = (t) => {
  t = Math.max(0, Math.floor(t || 0));
  const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = String(t % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
};

function lineEl(line) {
  const d = document.createElement("div");
  d.className = "h-item new" + (line.draft ? " draft" : "");
  const time = document.createElement("button");
  time.className = "h-time";
  time.title = "Jump the video here";
  time.textContent = fmtVideo(line.t0);
  time.addEventListener("click", () => chrome.tabs.sendMessage(tabId, { type: "seek", t: Math.max(0, line.t0 - 0.3) }).catch(() => {}));
  const body = document.createElement("div");
  body.className = "h-body";
  const ro = document.createElement("span");
  ro.className = "h-ro";
  C.renderWords(ro, line.tokens, (t) => openCard(t, line));
  const ja = document.createElement("span");
  ja.className = "h-ja";
  C.renderWords(ja, line.tokens, (t) => openCard(t, line), "surface");
  const en = document.createElement("div");
  en.className = "h-en";
  body.append(ro, ja, en);
  d.append(time, body);
  d.addEventListener("mouseenter", () => showPop(d, line));
  d.addEventListener("mouseleave", hidePop);
  return d;
}

async function loadHistory() {
  const key = `history:${tabId}`;
  const h = (await chrome.storage.session.get(key))[key];
  lines = Array.isArray(h) ? h : (h?.lines || []);
  const list = $("hList");
  const keep = new Set(lines.map((l) => l.id));
  for (const [id, el] of els) if (!keep.has(id)) { el.remove(); els.delete(id); }
  let prev = null;
  for (const l of lines) {
    let el = els.get(l.id);
    if (!el) { el = lineEl(l); els.set(l.id, el); fillEnglish(l); }
    const want = prev ? prev.nextSibling : list.firstChild;
    if (want !== el) list.insertBefore(el, want);
    prev = el;
  }
  $("hEmpty").style.display = lines.length ? "none" : "block";
  $("hCount").textContent = lines.length ? String(lines.length) : "";
  if (follow) scrollToCurrent(false);
}

function highlight(t) {
  let cur = null;
  for (const l of lines) { if (l.t0 - 0.2 > t) break; cur = l; }
  const id = cur && t <= cur.t1 + 3 ? cur.id : null;
  if (id === currentId) return;
  els.get(currentId)?.classList.remove("current");
  currentId = id;
  els.get(id)?.classList.add("current");
  if (follow) scrollToCurrent(true);
}

function scrollToCurrent(smooth) {
  const el = els.get(currentId) || $("hList").lastElementChild;
  if (!el || !$("history").classList.contains("on")) return;
  ourScroll = true;
  el.scrollIntoView({ block: "center", behavior: smooth ? "smooth" : "auto" });
}

// ---- "how far ahead" timeline ----
function timeline(m) {
  const tl = $("tl");
  const dur = isFinite(m.dur) && m.dur > 0 ? m.dur : (m.duration || 0);
  tl.classList.add("on");
  const track = tl.querySelector(".tl-track");
  track.querySelectorAll(".tl-range").forEach((r) => r.remove());
  const bar = (ranges, cls) => {
    if (!dur || !ranges) return;
    for (const [s, e] of ranges) {
      const r = document.createElement("div");
      r.className = `tl-range ${cls}`;
      r.style.left = `${(s / dur) * 100}%`;
      r.style.width = `${Math.max(0.4, ((Math.min(e, dur) - s) / dur) * 100)}%`;
      track.prepend(r);
    }
  };
  bar(m.draft_ranges, "draft");
  bar(m.ranges, "final");
  tl.querySelector(".tl-played").style.width = dur ? `${(m.t / dur) * 100}%` : "0";
  tl.querySelector(".tl-head").style.left = dur ? `calc(${(m.t / dur) * 100}% - 1px)` : "0";
  const lead = $("tlLead"), adv = $("tlAdvice");
  adv.textContent = "";
  if (m.mode === "ahead" && frozen) {
    lead.innerHTML = `<b>⏹ model off</b> · showing saved subs (until ${fmtVideo(m.ahead || 0)})`;
  } else if (m.mode === "ahead") {
    const ahead = (m.ahead || 0) - m.t;
    const fin = m.final_until;
    const done = m.state === "done" && dur && (fin ?? 0) >= dur - 1;
    const drafting = m.drafts && (fin == null || fin < m.t + 1);
    lead.innerHTML = done ? "<b>✓ whole video transcribed</b>"
      : drafting ? `<b class="wait">✎ quick subs</b> · best model at ${fin != null ? fmtVideo(fin) : "start"}`
      : ahead >= 2 ? `<b>⏩ ${fmtVideo(ahead)}</b> ready ahead` : `<b class="wait">⏳ catching up…</b>`;
    // Waiting advice for slow (strong) models: how long to pause so the best model stays ahead.
    if (m.drafts && !done && dur && m.speed && fin != null) {
      const left = dur - fin;                       // media still to transcribe
      const need = left / m.speed - (dur - m.t);    // wall time short, if you watch from here
      if (need > 20) adv.textContent = `${m.model}: ${m.speed}× speed · pause ~${Math.ceil(need / 60)} min to watch the rest with its subs`;
      else adv.textContent = `${m.model}: ${m.speed}× speed · will stay ahead`;
    }
  } else {
    lead.innerHTML = `<b class="wait">● live</b> · subtitles ~1 s behind`;
  }
  $("tlPos").textContent = dur ? `${fmtVideo(m.t)} / ${fmtVideo(dur)}` : fmtVideo(m.t);
  $("freeze").classList.toggle("on", m.mode === "ahead" && !frozen);
}
let frozen = false;
$("freeze").addEventListener("click", async () => {
  $("freeze").disabled = true;
  await send({ type: "freeze", tabId });
  $("freeze").disabled = false;
  refreshStatus();
});

chrome.runtime.onMessage.addListener((msg, sender) => {
  if (msg.type === "playhead" && sender.tab?.id === tabId) { highlight(msg.t); timeline(msg); }
  return false;
});

async function setTab() {
  // The panel is opened per tab with ?tab=<id>; it always shows that tab's history.
  const fromUrl = Number(new URLSearchParams(location.search).get("tab"));
  if (fromUrl) tabId = fromUrl;
  else [{ id: tabId } = {}] = await chrome.tabs.query({ active: true, currentWindow: true });
  await loadHistory();
  await loadSubs();
}

chrome.storage.onChanged.addListener((ch, area) => {
  if (area === "session" && ch[`history:${tabId}`]) loadHistory();
  if (area === "session" && ch[`subs:${tabId}`]) loadSubs();
  if (area === "session" && ch.capture) refreshStatus();
  if (area === "sync" && ch.historyEnglish) { prefs.historyEnglish = ch.historyEnglish.newValue; applyEnglishMode(); hidePop(); }
});

$("clear").addEventListener("click", async () => {
  await chrome.storage.session.remove(`history:${tabId}`);
  loadHistory();
});

// ---- favourites: search, drag to reorder, multi-select, delete, export ----
let qTimer;
$("q").addEventListener("input", () => { clearTimeout(qTimer); qTimer = setTimeout(loadFavs, 150); });

let favs = [];               // as shown (server order = your order, newest on top unless moved)
const selected = new Set();  // fav ids
let anchor = null;           // last clicked id, for Shift ranges
const favEls = new Map();

function paintSelection() {
  for (const [id, el] of favEls) el.classList.toggle("sel", selected.has(id));
  const n = [...selected].filter((id) => favEls.has(id)).length;
  $("fBar").classList.toggle("on", n > 0);
  $("fHint").style.display = n > 0 || !favs.length ? "none" : "";
  $("fN").textContent = `${n} selected`;
}

function toggleSel(id, e) {
  const ids = favs.map((f) => f.id);
  if (e?.shiftKey && anchor != null && ids.includes(anchor)) {
    const [a, b] = [ids.indexOf(anchor), ids.indexOf(id)].sort((x, y) => x - y);
    for (const x of ids.slice(a, b + 1)) selected.add(x);
  } else if (selected.has(id)) selected.delete(id);
  else selected.add(id);
  anchor = id;
  paintSelection();
}

function favEl(f) {
  const d = document.createElement("div");
  d.className = "fav";
  d.dataset.id = f.id;
  const grip = document.createElement("div");
  grip.className = "grip";
  const chk = document.createElement("button");
  chk.className = "chk"; chk.title = "Select (Shift-click for a range)";
  chk.addEventListener("click", (e) => { e.stopPropagation(); toggleSel(f.id, e); });
  const handle = document.createElement("span");
  handle.className = "handle"; handle.textContent = "⠿"; handle.title = "Drag to reorder";
  handle.addEventListener("pointerdown", () => { d.draggable = !$("q").value; });
  grip.append(chk, handle);
  const w = document.createElement("div");
  w.className = "w";
  w.textContent = f.word;
  if (f.lemma && f.lemma !== f.word) { const s = document.createElement("small"); s.textContent = `← ${f.lemma}`; w.append(s); }
  const r = document.createElement("div");
  r.innerHTML = `<span class="r"></span> <span class="muted"></span>`;
  r.children[0].textContent = f.romaji;
  r.children[1].textContent = f.reading ? `· ${f.reading}` : "";
  const m = document.createElement("div");
  m.className = "m";
  m.textContent = f.meanings || "-";
  const s = document.createElement("div");
  s.className = "s";
  s.textContent = f.sentence ? `「${f.sentence}」 ${f.sentence_romaji || ""}` : "";
  const del = document.createElement("button");
  del.className = "del";
  del.title = "Remove";
  del.textContent = "✕";
  del.addEventListener("click", async () => { await api.favDelete(f.id).catch(() => {}); selected.delete(f.id); loadFavs(); });
  // Ctrl/Cmd-click or Shift-click anywhere on the card also selects.
  d.addEventListener("click", (e) => { if (e.ctrlKey || e.metaKey || e.shiftKey) { e.preventDefault(); toggleSel(f.id, e); } });
  d.append(grip, del, w, r, m, s);
  d.addEventListener("dragstart", (e) => {
    if (!d.draggable) { e.preventDefault(); return; }
    dragIds = selected.has(f.id) ? favs.filter((x) => selected.has(x.id)).map((x) => x.id) : [f.id];
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", String(f.id));
    requestAnimationFrame(() => dragIds.forEach((id) => favEls.get(id)?.classList.add("dragging")));
  });
  d.addEventListener("dragend", () => { d.draggable = false; endDrag(); });
  return d;
}

// ---- drag & drop (moves the dragged card, or every selected card as one block) ----
let dragIds = null, dropBefore = null;
const mark = document.createElement("div");
mark.className = "drop-mark";
const fList = $("fList");
fList.addEventListener("dragover", (e) => {
  if (!dragIds) return;
  e.preventDefault();
  let before = null;
  for (const el of fList.querySelectorAll(".fav")) {
    const r = el.getBoundingClientRect();
    if (e.clientY < r.top + r.height / 2) { before = el; break; }
  }
  dropBefore = before ? +before.dataset.id : null;
  before ? fList.insertBefore(mark, before) : fList.append(mark);
});
fList.addEventListener("drop", async (e) => {
  if (!dragIds) return;
  e.preventDefault();
  const moving = favs.filter((f) => dragIds.includes(f.id));
  const rest = favs.filter((f) => !dragIds.includes(f.id));
  let at = dropBefore == null ? rest.length : rest.findIndex((f) => f.id === dropBefore);
  if (at < 0) at = rest.length;
  favs = [...rest.slice(0, at), ...moving, ...rest.slice(at)];
  endDrag();
  renderFavs();
  await api.favOrder(favs.map((f) => f.id)).catch(() => loadFavs());
});
function endDrag() {
  mark.remove();
  for (const el of favEls.values()) el.classList.remove("dragging");
  dragIds = null; dropBefore = null;
}

// Alt+↑/↓ moves the selection one step (keyboard reorder).
document.addEventListener("keydown", async (e) => {
  if (!$("favs").classList.contains("on")) return;
  const inSearch = document.activeElement === $("q");
  if ((e.ctrlKey || e.metaKey) && e.key === "a" && !inSearch) { e.preventDefault(); favs.forEach((f) => selected.add(f.id)); paintSelection(); }
  if (e.key === "Delete" && !inSearch && selected.size) { e.preventDefault(); $("fDel").click(); }
  if (e.altKey && (e.key === "ArrowUp" || e.key === "ArrowDown") && selected.size && !$("q").value) {
    e.preventDefault();
    const dir = e.key === "ArrowUp" ? -1 : 1;
    const order = dir < 0 ? favs.map((_, i) => i) : favs.map((_, i) => favs.length - 1 - i);
    for (const i of order) {
      const j = i + dir;
      if (selected.has(favs[i].id) && j >= 0 && j < favs.length && !selected.has(favs[j].id)) [favs[i], favs[j]] = [favs[j], favs[i]];
    }
    renderFavs();
    await api.favOrder(favs.map((f) => f.id)).catch(() => loadFavs());
  }
});

$("fAll").addEventListener("click", () => { favs.forEach((f) => selected.add(f.id)); paintSelection(); });
$("fNone").addEventListener("click", () => { selected.clear(); paintSelection(); });
$("fDel").addEventListener("click", async () => {
  const ids = favs.filter((f) => selected.has(f.id)).map((f) => f.id);
  if (!ids.length || !confirm(`Delete ${ids.length} favourite word${ids.length > 1 ? "s" : ""}?`)) return;
  await api.favDeleteMany(ids).catch(() => {});
  ids.forEach((id) => selected.delete(id));
  loadFavs();
});
// Spreadsheets run cells starting with = + - @ as formulas: prefix those with ' so they stay text.
const cell = (x) => { const v = String(x || "").replace(/[\t\r\n]/g, " "); return /^[=+\-@]/.test(v) ? `'${v}` : v; };
$("fExport").addEventListener("click", () => {
  const pick = favs.filter((f) => selected.has(f.id));
  const rows = (pick.length ? pick : favs).map((f) =>
    [f.word, f.reading, f.romaji, f.meanings, f.sentence, f.sentence_romaji].map(cell).join("\t"));
  const blob = new Blob([["word\treading\tromaji\tmeaning\tsentence\tsentence_romaji", ...rows].join("\n")], { type: "text/tab-separated-values" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `japam-favourites-${new Date().toISOString().slice(0, 10)}.tsv`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
});

function renderFavs() {
  fList.textContent = "";
  for (const f of favs) {
    let el = favEls.get(f.id);
    if (!el) { el = favEl(f); favEls.set(f.id, el); }
    fList.append(el);
  }
  paintSelection();
}

async function loadFavs() {
  const q = $("q").value;
  let res;
  try { res = await api.favSearch(q); } catch { res = null; }
  document.body.classList.toggle("searching", !!q);
  favEls.clear();
  if (!Array.isArray(res)) {
    favs = []; fList.textContent = "";
    $("fEmpty").innerHTML = "Couldn't start the speech server.<br>Run <code>./install.sh</code> once (or <code>./start.sh</code>).";
    $("fEmpty").style.display = "block";
    paintSelection();
    return;
  }
  favs = res;
  if (!q) {
    $("fCount").textContent = res.length ? String(res.length) : "";
    const ids = new Set(res.map((f) => f.id));
    for (const id of selected) if (!ids.has(id)) selected.delete(id);
  }
  if (q) $("fEmpty").textContent = "No matches.";
  else $("fEmpty").innerHTML = "No favourites yet.<br>Click any word, then ☆ Save.";
  $("fEmpty").style.display = res.length ? "none" : "block";
  renderFavs();
}

// ---- status ----
async function refreshStatus() {
  const st = await send({ type: "get-state" });
  const s = $("status");
  const here = st?.capturing && st.tabId === tabId;
  frozen = !!st?.cached;
  if (here && st.cached) { s.className = "pill ok"; s.textContent = "saved · model off"; $("freeze").classList.remove("on"); }
  else if (here) {
    s.className = st.server === "offline" ? "pill bad" : "pill live";
    s.textContent = st.server === "offline" ? "server offline" : st.mode === "ahead" ? "in sync" : "live";
  } else { s.className = "pill"; s.textContent = "not running"; $("tl").classList.remove("on"); }
}

await setTab();
// (favourites load when their tab is opened, opening the panel alone doesn't start the server)
refreshStatus();
setInterval(refreshStatus, 2000);
setInterval(() => { if (!cues.length) send({ type: "subs-ensure", tabId }); }, 8000);
send({ type: "subs-ensure", tabId });
