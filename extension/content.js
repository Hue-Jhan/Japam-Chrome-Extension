// Runs in every frame. Reports its biggest <video>; the chosen frame renders the Romaji overlay.
(() => {
  if (window.__japamLoaded) return;
  window.__japamLoaded = true;

  const C = globalThis.JapamCard;
  const DEFAULTS = { fontSize: 26, offset: 0.25, showJapanese: true, showAheadBadge: true, maxLine: "medium" };
  const MAX_CHARS = { short: 22, medium: 34, long: 50, off: 0 };
  let settings = { ...DEFAULTS };
  let capturing = false;
  let video = null, lastArea = -1;
  let host, ui; // shadow host + element refs
  let hideTimer, dotTimer, raf = 0;
  let cardOpen = false, pausedByUs = false, currentLine = null;
  // capture mode: "ahead" = server has the lines before they're spoken (we sync to currentTime),
  //               "live"  = lines arrive ~0.5-1 s after they're spoken
  let mode = null, key = null, lastBest = 0, lastOther = undefined, iAmTarget = false;
  let aheadLines = [], have = 0, epoch = 0, aheadState = "", processedUntil = 0, aheadRanges = [];
  let aheadInfo = {};  // final_until, draft_ranges, speed, duration, model from the server
  let aheadTimer = 0, syncTimer = 0, polling = false;
  let cached = false;       // model stopped/unloaded: lines come from the saved transcript
  let displayLines = [];    // aheadLines split into on-screen chunks (max length setting)
  let savedComplete = false;
  const shownIds = new Set();

  const alive = () => { try { return !!chrome.runtime?.id; } catch { return false; } };
  const send = (msg) => alive()
    ? chrome.runtime.sendMessage(msg).catch((e) => ({ error: String(e) }))
    : Promise.resolve({ error: "extension reloaded, refresh the page" });

  chrome.storage.sync.get(DEFAULTS).then((s) => { settings = s; applySettings(); });
  chrome.storage.onChanged.addListener((ch, area) => {
    if (area !== "sync") return;
    for (const k of Object.keys(ch)) settings[k] = ch[k].newValue ?? DEFAULTS[k];
    if (ch.maxLine) { rebuildDisplay(); currentLine = null; }
    applySettings();
  });

  // ---- video discovery -------------------------------------------------
  function biggestVideo() {
    let best = null, bestArea = 0;
    for (const v of document.querySelectorAll("video")) {
      const r = v.getBoundingClientRect();
      const visible = r.width >= 200 && r.height >= 100 && getComputedStyle(v).visibility !== "hidden";
      const a = visible ? r.width * r.height : 0;
      if (a > bestArea) { best = v; bestArea = a; }
    }
    return [best, Math.round(bestArea)];
  }

  // What the frame reports: its biggest video (decides which frame shows the overlay), a signature
  // of the media it plays (changes on a new episode, even for blob: HLS players), and every video it has
  // (the popup lists them so you can pick one). Re-sent every ~9 s so the worker can forget dead frames.
  let lastSig = "", lastReport = 0;
  function describeVideos(big) {
    return [...document.querySelectorAll("video")].slice(0, 12).map((v) => {
      const r = v.getBoundingClientRect();
      const cs = v.currentSrc || "";
      return { src: /^https?:/.test(cs) ? cs : null, blob: cs.startsWith("blob:"),
               duration: isFinite(v.duration) ? Math.round(v.duration) : null,
               w: Math.round(r.width), h: Math.round(r.height), playing: !v.paused, big: v === big };
    }).filter((v) => v.src || v.blob);
  }
  async function scan(force = false) {
    if (!alive()) return clearInterval(scanTimer);
    const [v, area] = biggestVideo();
    if (v) video = v;
    const src = v && /^https?:/.test(v.currentSrc) ? v.currentSrc : null;
    const sig = v ? `${v.currentSrc}|${isFinite(v.duration) ? Math.round(v.duration) : ""}` : "";
    const due = area > 0 && Date.now() - lastReport > 9000;
    if (force || due || area !== lastArea || sig !== lastSig) {
      lastArea = area; lastSig = sig; lastReport = Date.now();
      const r = await send({ type: "video-report", area, src, sig, page: location.href, videos: describeVideos(v) });
      if (r && typeof r.capturing === "boolean") applyCapture(r);
    } else if (capturing) {
      iAmTarget = isMine(lastBest, lastOther);
    }
  }
  const scanTimer = setInterval(scan, 1500);
  scan();

  // ---- overlay ---------------------------------------------------------
  const OVERLAY_CSS = `
  .wrap { position:fixed; z-index:2147483647; transform:translateX(-50%); display:flex; flex-direction:column;
    align-items:center; gap:8px; pointer-events:none; font-family:system-ui, "Noto Sans JP", "Hiragino Sans", sans-serif; }
  .line { pointer-events:auto; cursor:grab; background:rgba(10,12,16,.74); color:#fff; border-radius:10px;
    padding:4px 14px 6px; text-align:center; box-shadow:0 4px 18px rgba(0,0,0,.35); backdrop-filter:blur(2px);
    transition:opacity .2s; user-select:none; }
  .line.dragging { cursor:grabbing; }
  .ja { color:#c8d0e0; letter-spacing:.03em; }
  .ro { font-weight:600; text-shadow:0 1px 2px #000; }
  .line.draft .ro { color:#d9dee8; font-weight:500; }
  .line.draft { box-shadow:0 0 0 1px rgba(245,196,81,.25), 0 4px 18px rgba(0,0,0,.35); }
  .hidden { display:none !important; }
  .badge { position:fixed; z-index:2147483647; pointer-events:none; white-space:nowrap;
    font:600 12px/1 system-ui, sans-serif; color:#cfe8b0; background:rgba(10,12,16,.62); border:1px solid rgba(158,206,106,.35);
    border-radius:999px; padding:5px 9px; letter-spacing:.02em; opacity:.8; font-variant-numeric:tabular-nums; }
  .badge.wait { color:#e0c48a; border-color:rgba(245,196,81,.35); }
  .dot { pointer-events:none; color:#7aa2f7; font-size:20px; letter-spacing:4px; animation:p 1s infinite;
    background:rgba(10,12,16,.55); border-radius:10px; padding:0 10px; }
  @keyframes p { 50% { opacity:.35 } }
  `;

  function ensureOverlay() {
    if (host) return;
    host = document.createElement("japam-overlay");
    host.style.cssText = "all:initial; position:fixed; inset:0 auto auto 0; z-index:2147483647; pointer-events:none;";
    const root = host.attachShadow({ mode: "open" });
    root.innerHTML = `<style>${C.CSS}${OVERLAY_CSS}</style>
      <div class="wrap jp-root"><div class="card-slot"></div>
      <div class="line hidden"><div class="ja"></div><div class="ro"></div></div>
      <div class="dot hidden">• • •</div></div><div class="badge hidden"></div>`;
    const q = (s) => root.querySelector(s);
    ui = { root, wrap: q(".wrap"), slot: q(".card-slot"), line: q(".line"), ja: q(".ja"), ro: q(".ro"), dot: q(".dot"), badge: q(".badge") };
    // Keep clicks on our overlay away from the site's player (play/pause toggles, etc.).
    for (const t of ["click", "dblclick", "mousedown", "mouseup", "pointerdown", "pointerup", "touchstart"]) {
      ui.wrap.addEventListener(t, (e) => e.stopPropagation());
    }
    setupDrag();
    applySettings();
    attachHost();
  }

  function attachHost() {
    if (!host) return;
    const fs = document.fullscreenElement || document.webkitFullscreenElement;
    const parent = fs && fs.tagName !== "VIDEO" ? fs : document.documentElement;
    if (host.parentNode !== parent) parent.appendChild(host);
  }
  // Entering/leaving fullscreen changes the video's size: tell the worker right away (and again once
  // the resize animation has settled) instead of waiting for the next regular scan.
  function onResize() { attachHost(); kick(); for (const ms of [0, 300, 1000]) setTimeout(() => scan(true), ms); }
  document.addEventListener("fullscreenchange", onResize);
  document.addEventListener("webkitfullscreenchange", onResize);

  function applySettings() {
    if (!ui) return;
    ui.ro.style.fontSize = `${settings.fontSize}px`;
    ui.ja.style.fontSize = `${Math.round(settings.fontSize * 0.72)}px`;
    ui.ja.classList.toggle("hidden", !settings.showJapanese);
    kick();
  }

  function videoRect() {
    if (video && video.isConnected) {
      const r = video.getBoundingClientRect();
      if (r.width > 0) return r;
    }
    return { left: 0, width: innerWidth, bottom: innerHeight, height: innerHeight };
  }

  // The site's own subtitles (most anime players draw them as normal page elements): find where their
  // text is, so our box can move up instead of covering them when they grow or rise above the controls.
  const SITE_SUBS = '.jw-captions, .jw-text-track-container, .vjs-text-track-display, .art-subtitle, .plyr__captions, ' +
    '.shaka-text-container, .dplayer-subtitle, .mejs__captions-layer, [class*="subtitle" i], [class*="caption" i]';
  let subTop = Infinity, subCheckAt = 0;
  function isPlayerUi(el) {
    for (let e = el, i = 0; e && i < 4; e = e.parentElement, i++) {
      if (e.matches('button, [role="button"], [role="menu"], [role="menuitem"], li, ul, select')) return true;
    }
    const cls = typeof el.className === "string" ? el.className : el.className?.baseVal || "";
    return /button|btn|menu|control|setting|toggle|icon/i.test(cls);
  }
  function siteSubsTop(r) {
    if (performance.now() - subCheckAt < 250) return subTop;
    subCheckAt = performance.now();
    subTop = Infinity;
    const range = document.createRange();
    for (const el of document.querySelectorAll(SITE_SUBS)) {
      if (host && (el === host || host.contains(el)) || !el.textContent.trim()) continue;
      // "captions" buttons and menus in the control bar aren't subtitles
      if (isPlayerUi(el)) continue;
      range.selectNodeContents(el);
      const t = range.getBoundingClientRect();   // where the text actually is, not the (often full-size) box
      if (!t.height || t.height > r.height * 0.5 || t.bottom < r.top + r.height * 0.4 || t.top > r.bottom
          || t.right < r.left || t.left > r.right || getComputedStyle(el).visibility === "hidden") continue;
      subTop = Math.min(subTop, t.top);
    }
    return subTop;
  }

  function place() {
    raf = 0;
    if (!ui) return;
    const r = videoRect();
    const w = ui.wrap.style;
    w.left = `${r.left + r.width / 2}px`;
    let bottom = Math.max(0, innerHeight - r.bottom + r.height * settings.offset);
    const top = siteSubsTop(r);
    if (top < innerHeight - bottom + 6) bottom = innerHeight - top + 6;  // would cover their subs: go above them
    w.bottom = `${bottom}px`;
    w.maxWidth = `${Math.max(240, r.width * 0.92)}px`;
    ui.badge.style.left = `${r.left + 12}px`;
    ui.badge.style.top = `${r.top + 42}px`;
    if (visible()) raf = requestAnimationFrame(place);
  }
  const visible = () => ui && (!ui.line.classList.contains("hidden") || !ui.dot.classList.contains("hidden") || cardOpen
    || !ui.badge.classList.contains("hidden"));
  const kick = () => { if (!raf && ui) raf = requestAnimationFrame(place); };

  function setupDrag() {
    let startY = 0, startOff = 0, dragging = false;
    ui.line.addEventListener("pointerdown", (e) => {
      if (e.target.classList?.contains("jp-w")) return;
      dragging = true; startY = e.clientY; startOff = settings.offset;
      ui.line.setPointerCapture(e.pointerId); ui.line.classList.add("dragging");
    });
    ui.line.addEventListener("pointermove", (e) => {
      if (!dragging) return;
      const h = videoRect().height || innerHeight;
      settings.offset = Math.min(0.9, Math.max(0, startOff - (e.clientY - startY) / h));
      kick();
    });
    const end = () => {
      if (!dragging) return;
      dragging = false; ui.line.classList.remove("dragging");
      chrome.storage.sync.set({ offset: Math.round(settings.offset * 1000) / 1000 });
    };
    ui.line.addEventListener("pointerup", end);
    ui.line.addEventListener("pointercancel", end);
  }

  function showLine(line, autoHide = true) {
    ensureOverlay();
    attachHost();
    currentLine = line;
    ui.ja.textContent = line.ja;
    C.renderWords(ui.ro, line.tokens, openCard);
    ui.line.classList.remove("hidden");
    ui.line.classList.toggle("draft", !!line.draft);
    ui.dot.classList.add("hidden");
    clearTimeout(hideTimer);
    if (autoHide) {
      const ms = Math.min(8000, Math.max(3000, 2000 + line.ja.length * 120));
      hideTimer = setTimeout(function hide() {
        if (cardOpen) { hideTimer = setTimeout(hide, 1000); return; }
        ui.line.classList.add("hidden");
      }, ms);
    }
    kick();
  }

  function hideLine() {
    if (!ui || cardOpen) return;
    ui.line.classList.add("hidden");
    currentLine = null;
  }

  function showDot(on) {
    if (!on && !ui) return;
    ensureOverlay();
    attachHost();
    clearTimeout(dotTimer);
    ui.dot.classList.toggle("hidden", !on);
    if (on) dotTimer = setTimeout(() => ui.dot.classList.add("hidden"), 10000);
    kick();
  }

  // Long lines (Whisper sometimes returns a whole exchange as one) are shown in chunks of at most
  // ~N characters, cut at punctuation when possible; each chunk gets its share of the line's time.
  function splitLine(line, max) {
    const toks = line.tokens || [];
    const sizes = toks.map((t) => t.surface.length);
    const total = sizes.reduce((x, y) => x + y, 0);
    const n = max ? Math.ceil(total / max) : 1;
    if (n < 2 || toks.length < 2) return [line];
    // cum[i] = characters before token i; pick n-1 cut points near even shares,
    // preferring a cut right after punctuation when one is close.
    const cum = [0];
    for (const z of sizes) cum.push(cum.at(-1) + z);
    const share = total / n;
    const cuts = [];
    for (let k = 1; k < n; k++) {
      const want = k * share;
      let best = -1, bestScore = Infinity;
      for (let i = (cuts.at(-1) ?? 0) + 1; i < toks.length; i++) {
        const prev = toks[i - 1].surface;
        const bonus = /[、。！？!?…,]$/.test(prev) ? 0.3            // after punctuation
          : /(て|で|が|は|を|に|も|ね|よ|けど|から)$/.test(prev) ? 0.18 // after a phrase-ending particle
          : 0;
        const score = Math.abs(cum[i] - want) - bonus * share;
        if (score < bestScore) { bestScore = score; best = i; }
      }
      if (best > 0) cuts.push(best);
    }
    const bounds = [0, ...cuts, toks.length];
    let at = line.t0;
    const out = [];
    for (let k = 0; k + 1 < bounds.length; k++) {
      const part = toks.slice(bounds[k], bounds[k + 1]);
      if (!part.length) continue;
      const d = ((line.t1 - line.t0) * (cum[bounds[k + 1]] - cum[bounds[k]])) / (total || 1);
      out.push({ ...line, id: `${line.id}#${k}`, tokens: part, ja: part.map((t) => t.surface).join(""),
                 romaji: part.map((t) => t.romaji).join(" "), t0: at, t1: at + d, orig: line });
      at += d;
    }
    return out.length > 1 ? out : [line];
  }
  function rebuildDisplay() {
    const max = MAX_CHARS[settings.maxLine] ?? 34;
    displayLines = aheadLines.flatMap((l) => splitLine(l, max));
  }

  function openCard(token) {
    closeCard(false);
    if (video && !video.paused) { video.pause(); pausedByUs = true; }
    const card = C.buildCard({ token, line: currentLine }, send, () => closeCard(true));
    ui.slot.append(card);
    cardOpen = true;
    kick();
  }

  function closeCard(resume) {
    if (!ui) return;
    ui.slot.textContent = "";
    if (cardOpen && resume && pausedByUs && video) video.play().catch(() => {});
    if (resume) pausedByUs = false;
    cardOpen = false;
  }
  document.addEventListener("keydown", (e) => {
    if (cardOpen && e.key === "Escape") { e.stopPropagation(); closeCard(true); }
  }, true);
  // Click anywhere outside the card closes it. That click is swallowed so it doesn't also hit the
  // player (which would toggle play/pause right after we resume).
  let swallowClick = false;
  window.addEventListener("pointerdown", (e) => {
    if (!cardOpen || e.composedPath().includes(host)) return;
    closeCard(true);
    swallowClick = true;
    e.stopPropagation(); e.preventDefault();
  }, true);
  for (const t of ["click", "mouseup", "pointerup"]) {
    window.addEventListener(t, (e) => {
      if (!swallowClick) return;
      e.stopPropagation(); e.preventDefault();
      if (t === "click") swallowClick = false;
    }, true);
  }
  window.addEventListener("blur", () => { if (cardOpen) closeCard(true); }); // clicked outside the frame

  // ---- capture state ---------------------------------------------------
  function applyCapture(m) {
    capturing = !!m.capturing;
    lastBest = m.bestArea || 0;
    if (typeof m.otherArea === "number") lastOther = m.otherArea;
    iAmTarget = capturing && isMine(lastBest, lastOther);
    if (m.key !== key || m.mode !== mode) {
      aheadLines = []; displayLines = []; have = 0; epoch = 0; shownIds.clear(); savedComplete = false;
    }
    mode = m.mode; key = m.key;
    const wasCached = cached;
    cached = !!m.cached;
    if (!capturing) {
      stopAhead();
      if (host) { closeCard(true); host.remove(); host = null; ui = null; }
      return;
    }
    if (mode !== "ahead" || lastArea <= 0) { stopAhead(); return; }
    if (cached && (!aheadLines.length || !wasCached)) loadTranscript();
    startAhead();
  }

  async function loadTranscript() {
    const r = await send({ type: "get-transcript" });
    if (r?.lines?.length) {
      aheadLines = r.lines.sort((a, b) => a.t0 - b.t0);
      rebuildDisplay();
      aheadState = "saved"; processedUntil = r.until || 0;
    }
  }

  // Save what we have in the browser (the tab's session storage) so the model can leave RAM.
  function saveTranscript(complete) {
    return send({ type: "transcript-save", key, complete, until: processedUntil,
                  lines: aheadLines.map(({ type, ...l }) => l) });
  }

  // Lines are broadcast to every frame; act only in the frame holding the tab's biggest video
  // (or the top frame when no frame has one).
  function isMine(best, other) {
    const [v, area] = biggestVideo();
    if (v) video = v;
    if (typeof other === "number") return area > 0 ? area >= other * 0.9 : !best && window === window.top;
    if (!best) return window === window.top;
    return area > 0 && area >= best * 0.9;
  }
  addEventListener("pagehide", () => { if (lastArea > 0) send({ type: "video-report", area: 0 }); });

  function recordHistory(line) {
    if (shownIds.has(line.id)) return;
    shownIds.add(line.id);
    const { type, ...rest } = line;
    send({ type: "history-add", line: rest });
  }

  // ---- ahead mode: poll server, show the line under video.currentTime ----
  function startAhead() {
    if (aheadTimer) return;
    aheadTimer = setInterval(() => { if (!cached) pollAhead(); }, 700);
    syncTimer = setInterval(syncAhead, 150);
    if (!cached) pollAhead();
  }
  function stopAhead() {
    clearInterval(aheadTimer); clearInterval(syncTimer);
    aheadTimer = syncTimer = 0;
    ui?.badge.classList.add("hidden");
  }

  async function pollAhead() {
    if (polling || !video) return;
    polling = true;
    try {
      const r = await send({ type: "ahead-poll", have, epoch, t: video.currentTime });
      if (!r || r.error && !r.lines) return;
      if (r.stop) { stopAhead(); return; }
      lastBest = r.bestArea || lastBest;
      if (typeof r.otherArea === "number") lastOther = r.otherArea;
      iAmTarget = isMine(lastBest, lastOther);
      // Not the player frame right now: hide, but keep polling so it comes back by itself at once
      // (e.g. the player is being resized after leaving fullscreen).
      if (!iAmTarget) { hideLine(); ui?.badge.classList.add("hidden"); return; }
      let changed = false;
      if (r.epoch !== epoch) { epoch = r.epoch; aheadLines = []; shownIds.clear(); changed = true; }
      if (r.lines?.length) {
        aheadLines.push(...r.lines);
        aheadLines.sort((a, b) => a.t0 - b.t0);
        changed = true;
      }
      if (changed) rebuildDisplay();
      have = r.total ?? aheadLines.length;
      aheadState = r.state; processedUntil = r.processed_until || 0; aheadRanges = r.ranges || [];
      aheadInfo = { final_until: r.final_until, draft_ranges: r.draft_ranges || [], speed: r.speed,
                    duration: r.duration, model: r.model, drafts: r.drafts };
      // Whole video done by the chosen model: keep the subs here and let the model leave RAM.
      const dur = video.duration || r.duration || 0;
      const covered = (r.ranges || []).reduce((n, [a, b]) => n + Math.max(0, b - a), 0);
      if (!savedComplete && r.state === "done" && dur && covered >= dur * 0.97) {
        savedComplete = true;
        await saveTranscript(true);
      }
    } finally { polling = false; }
  }

  function lineAt(t) {
    let found = null;
    for (const l of displayLines) {
      if (l.t0 - 0.1 > t) break;
      found = l;
    }
    if (!found) return null;
    const next = displayLines[displayLines.indexOf(found) + 1];
    const end = Math.min(found.t1 + 0.8, next ? next.t0 - 0.05 : Infinity);
    return t <= end ? found : null;
  }

  const fmt = (sec) => {
    sec = Math.max(0, Math.round(sec));
    return sec >= 3600 ? `${Math.floor(sec / 3600)}:${String(Math.floor(sec / 60) % 60).padStart(2, "0")}:${String(sec % 60).padStart(2, "0")}`
      : `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
  };

  function updateBadge(t) {
    if (!ui && !settings.showAheadBadge) return;
    if (!settings.showAheadBadge || mode !== "ahead" || !capturing) { ui?.badge.classList.add("hidden"); return; }
    ensureOverlay(); attachHost();
    const lead = processedUntil - t;
    const dur = video?.duration || aheadInfo.duration || 0;
    const finalAt = aheadInfo.final_until;
    const done = aheadState === "done" && dur && (finalAt ?? 0) >= dur - 1;
    // With a Whisper model, lines near the playhead may be quick ReazonSpeech drafts.
    const drafting = aheadInfo.drafts && (finalAt == null || finalAt < t + 1);
    ui.badge.classList.remove("hidden");
    ui.badge.classList.toggle("wait", lead < 2 && !done || drafting);
    ui.badge.textContent = cached ? (savedComplete || aheadState === "saved" && processedUntil >= dur - 1
        ? "✓ saved · model unloaded" : `⏹ model off · subs to ${fmt(processedUntil)}`)
      : done ? "✓ whole video transcribed"
      : drafting ? `✎ quick subs · best model ${finalAt != null ? `at ${fmt(finalAt)}` : "starting"}`
      : lead >= 2 ? `⏩ +${fmt(lead)} ready` : "⏳ transcribing…";
    kick();
  }

  function syncAhead() {
    if (!video || !iAmTarget) return;
    const t = video.currentTime;
    updateBadge(t);
    const l = lineAt(t);
    if (l) {
      if (currentLine?.id !== l.id) showLine(l, false);
      recordHistory(l.orig || l);
    } else {
      hideLine();
      // Transcription hasn't reached this point yet (just after a seek / start).
      showDot(!cached && aheadState === "running" && t > processedUntil - 0.5);
    }
  }

  // ---- playhead -> side panel (highlight current line, "ahead" timeline) ----
  let lastSent = "";
  setInterval(() => {
    if (!capturing || !iAmTarget || !video || !alive()) return;
    const msg = { type: "playhead", t: Math.round(video.currentTime * 10) / 10, dur: video.duration || 0, mode,
                  ahead: mode === "ahead" ? processedUntil : null, ranges: mode === "ahead" ? aheadRanges : null,
                  state: aheadState, ...(mode === "ahead" ? aheadInfo : {}) };
    const sig = JSON.stringify(msg);
    if (sig === lastSent) return;
    lastSent = sig;
    chrome.runtime.sendMessage(msg).catch(() => {});
  }, 400);

  // ---- the site's own subtitles (English) -> history hover ----
  // Players either use native text tracks (readable here) or fetch .vtt files themselves
  // (the service worker sees those requests and parses them as a fallback).
  let cueSig = "";
  function englishTrack(v) {
    const tracks = [...v.textTracks].filter((t) => /subtitles|captions/.test(t.kind));
    const isEn = (t) => /^en/i.test(t.language) || /eng/i.test(t.label);
    return tracks.find((t) => t.mode === "showing" && !/^ja/i.test(t.language)) || tracks.find(isEn) || null;
  }
  setInterval(() => {
    if (!capturing || !iAmTarget || !video || !alive()) return;
    const tr = englishTrack(video);
    if (!tr) return;
    if (tr.mode === "disabled") return; // not loaded; never touch the site's tracks (the .vtt fallback covers it)
    const cues = [...(tr.cues || [])].map((c) => ({ s: c.startTime, e: c.endTime, text: (c.text || "").replace(/<[^>]+>/g, "") }));
    const sig = `${tr.label}|${cues.length}|${cues[0]?.s}|${cues.at(-1)?.e}`;
    if (!cues.length || sig === cueSig) return;
    cueSig = sig;
    send({ type: "subs", cues, label: tr.label || tr.language || "subtitles" });
  }, 3000);

  chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
    if (msg.type === "capture-state") { lastArea = -1; applyCapture(msg); return; }
    if (msg.type === "report-now") { scan(true); return; }
    if (msg.type === "get-playhead") {
      if (!isMine(msg.bestArea || 0, lastOther) || !video) return;
      reply({ t: video.currentTime });
      return;
    }
    if (msg.type === "freeze") {
      if (!iAmTarget) return;
      saveTranscript(false).then(() => reply({ ok: true }));
      return true;
    }
    if (msg.type === "seek") {
      if (iAmTarget && video) { video.currentTime = msg.t; if (mode === "ahead") syncAhead(); }
      return;
    }
    if (!isMine(msg.bestArea || 0, lastOther)) return;
    capturing = true; iAmTarget = true;
    if (msg.type === "line") {
      // Live mode: place the line on the video timeline (it ended ~asr+VAD-tail ago).
      const line = { ...msg.line };
      if (video) {
        line.t1 = Math.max(0, video.currentTime - (line.asr_ms || 0) / 1000 - 0.45);
        line.t0 = Math.max(0, line.t1 - (line.dur || 1));
        line.id = `live:${line.t0.toFixed(1)}`;
        recordHistory(line);
      }
      const parts = splitLine(line, MAX_CHARS[settings.maxLine] ?? 34);
      parts.forEach((part, k) => setTimeout(() => showLine({ ...part, orig: undefined }), (part.t0 - line.t0) * 1000));
    } else if (msg.type === "speech_start") showDot(true);
    else if (msg.type === "speech_end") showDot(false);
  });
})();
