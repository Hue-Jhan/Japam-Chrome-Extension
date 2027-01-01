// Minimal WebVTT / SRT parser -> [{s, e, text}] (seconds).
const TIME = /(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})\s*-->\s*(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})/;

const secs = (h, m, s, ms) => (+h || 0) * 3600 + +m * 60 + +s + +ms.padEnd(3, "0") / 1000;

export function parseSubs(text) {
  const out = [];
  const blocks = text.replace(/\r/g, "").split(/\n{2,}/);
  for (const b of blocks) {
    const lines = b.split("\n");
    const i = lines.findIndex((l) => TIME.test(l));
    if (i < 0) continue;
    const m = lines[i].match(TIME);
    const body = lines.slice(i + 1).join("\n").replace(/<[^>]+>/g, "").replace(/\{\\[^}]*\}/g, "").trim();
    if (body) out.push({ s: secs(m[1], m[2], m[3], m[4]), e: secs(m[5], m[6], m[7], m[8]), text: body });
  }
  return out.sort((a, b) => a.s - b.s);
}

// English line(s) for a history line spanning [t0, t1].
export function englishFor(cues, t0, t1) {
  const hit = cues.filter((c) => c.s < t1 + 0.3 && c.e > t0 - 0.3);
  if (hit.length) return hit.map((c) => c.text).filter((t, i, a) => a.indexOf(t) === i).join("\n");
  let best = null, gap = 1.5;
  for (const c of cues) {
    const d = Math.min(Math.abs(c.s - t0), Math.abs(c.e - t1));
    if (d < gap) { gap = d; best = c; }
  }
  return best ? best.text : null;
}
