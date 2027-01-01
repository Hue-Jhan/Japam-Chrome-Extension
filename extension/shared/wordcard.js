// Shared (non-module) helpers: clickable word rendering + dictionary/favourite card.
// Loaded as a content script and by the side panel, so it must not use ES module syntax.
(() => {
  if (globalThis.JapamCard) return;

  const CSS = `
  :host, .jp-root { --bg:#16181d; --surface:#1f2229; --line:#2c303a; --text:#e7e9ee; --muted:#9aa1ad;
    --accent:#7aa2f7; --star:#f5c451; --danger:#f7768e; }
  .jp-w { cursor:pointer; border-radius:4px; padding:0 1px; transition:background .12s, color .12s; }
  .jp-w:hover { background:rgba(122,162,247,.28); color:#fff; }
  .jp-card { position:relative; box-sizing:border-box; width:min(360px, 92vw); max-height:min(60vh, 420px); overflow:auto;
    background:var(--bg); color:var(--text); border:1px solid var(--line); border-radius:12px;
    box-shadow:0 12px 40px rgba(0,0,0,.55); padding:14px 16px 12px; font:14px/1.45 system-ui, "Noto Sans JP", sans-serif;
    text-align:left; pointer-events:auto; }
  .jp-card h3 { margin:0; font-size:24px; font-weight:600; letter-spacing:.02em; }
  .jp-card .jp-sub { color:var(--muted); margin-top:2px; }
  .jp-card .jp-sub b { color:var(--accent); font-weight:600; }
  .jp-card .jp-x { position:absolute; top:8px; right:10px; background:none; border:0; color:var(--muted);
    font-size:20px; cursor:pointer; line-height:1; padding:4px; }
  .jp-card .jp-x:hover { color:var(--text); }
  .jp-ent { border-top:1px solid var(--line); margin-top:10px; padding-top:8px; }
  .jp-ent .jp-head { font-weight:600; } .jp-ent .jp-head span { color:var(--muted); font-weight:400; margin-left:6px; }
  .jp-ent ol { margin:4px 0 0; padding-left:20px; } .jp-ent li { margin:2px 0; }
  .jp-pos { color:var(--muted); font-size:12px; }
  .jp-empty { color:var(--muted); margin-top:10px; font-style:italic; }
  .jp-actions { display:flex; gap:8px; margin-top:12px; align-items:center; }
  .jp-btn { background:var(--surface); color:var(--text); border:1px solid var(--line); border-radius:8px;
    padding:6px 12px; font:inherit; cursor:pointer; }
  .jp-btn:hover { border-color:var(--accent); }
  .jp-btn.jp-saved { color:var(--star); border-color:var(--star); cursor:default; }
  .jp-ctx { color:var(--muted); font-size:12px; margin-top:8px; }
  `;

  const toHira = (s) => (s || "").replace(/[ァ-ヶ]/g, (c) => String.fromCharCode(c.charCodeAt(0) - 0x60));
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };

  function renderWords(container, tokens, onWord, field = "romaji") {
    container.textContent = "";
    tokens.forEach((t, i) => {
      if (i && field === "romaji") container.append(" ");
      const s = el("span", "jp-w", t[field]);
      s.addEventListener("click", (e) => { e.stopPropagation(); e.preventDefault(); onWord(t, e); });
      container.append(s);
    });
  }

  // send(msg) -> Promise reply (chrome.runtime.sendMessage)
  function buildCard({ token, line }, send, onClose) {
    const card = el("div", "jp-card");
    const x = el("button", "jp-x", "×");
    x.title = "Close (Esc)";
    x.addEventListener("click", (e) => { e.stopPropagation(); onClose(); });
    card.append(x, el("h3", null, token.surface));
    const sub = el("div", "jp-sub");
    const b = el("b", null, token.romaji);
    sub.append(b, ` · ${toHira(token.reading)}`);
    if (token.lemma && token.lemma !== token.surface) sub.append(` · dict: ${token.lemma}`);
    card.append(sub);
    const body = el("div", null);
    body.append(el("div", "jp-empty", "Looking up…"));
    card.append(body);
    const actions = el("div", "jp-actions");
    const save = el("button", "jp-btn", "☆ Save");
    actions.append(save);
    card.append(actions);
    if (line?.ja) card.append(el("div", "jp-ctx", `「${line.ja}」`));

    const markSaved = () => { save.textContent = "★ Saved"; save.classList.add("jp-saved"); };
    // Already in favourites (this word or another form of it)? Show it, instead of offering to save again.
    send({ type: "fav-has", word: token.surface, lemma: token.lemma }).then((r) => { if (r?.saved) markSaved(); });

    let meanings = "";
    send({ type: "lookup", word: token.surface, lemma: token.lemma }).then((res) => {
      body.textContent = "";
      if (!Array.isArray(res) || res.error) {
        body.append(el("div", "jp-empty", res?.error ? "Server offline, start ./start.sh" : "No dictionary entry"));
        return;
      }
      if (!res.length) { body.append(el("div", "jp-empty", "No dictionary entry")); return; }
      meanings = res[0].glosses.slice(0, 3).join(" / ");
      for (const ent of res.slice(0, 3)) {
        const d = el("div", "jp-ent");
        const head = el("div", "jp-head", ent.kanji[0] || ent.readings[0]);
        if (ent.kanji.length) head.append(el("span", null, ent.readings.slice(0, 2).join("、")));
        d.append(head);
        if (ent.pos?.length) d.append(el("div", "jp-pos", ent.pos.join(", ")));
        const ol = el("ol");
        ent.glosses.slice(0, 4).forEach((g) => ol.append(el("li", null, g)));
        d.append(ol);
        body.append(d);
      }
    });

    save.addEventListener("click", async (e) => {
      e.stopPropagation();
      if (save.classList.contains("jp-saved")) return;
      const r = await send({ type: "fav-add", item: {
        word: token.surface, lemma: token.lemma, reading: toHira(token.reading), romaji: token.romaji,
        meanings, sentence: line?.ja || "", sentence_romaji: line?.romaji || "",
      } });
      if (r?.id) markSaved();
      else save.textContent = "☆ Save failed, server offline?";
    });
    return card;
  }

  globalThis.JapamCard = { CSS, renderWords, buildCard, toHira };
})();
