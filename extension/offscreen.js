// Offscreen document: holds the tab audio stream, keeps it audible, streams 16 kHz PCM to the server.
let WS_URL = null; // handed over by the service worker (port + per-launch token)

let stream, playCtx, capCtx, ws, retryTimer, active = false;
let backoff = 500;
let startedId = null, starting = null;
const pending = []; // audio queued while the socket (re)connects, capped to ~3 s

const status = (s, engine) => chrome.runtime.sendMessage({ type: "server-status", status: s, engine }).catch(() => {});

function connect() {
  ws = new WebSocket(WS_URL);
  ws.binaryType = "arraybuffer";
  ws.onopen = () => {
    backoff = 500;
    while (pending.length) ws.send(pending.shift());
  };
  ws.onmessage = (e) => {
    const ev = JSON.parse(e.data);
    if (ev.type === "ready") status("connected", ev.engine);
    else chrome.runtime.sendMessage({ type: "server-event", event: ev }).catch(() => {});
  };
  ws.onclose = () => {
    if (!active) return;
    status("offline");
    retryTimer = setTimeout(connect, backoff);
    backoff = Math.min(backoff * 2, 5000);
  };
}

async function start(streamId) {
  stream = await navigator.mediaDevices.getUserMedia({
    audio: { mandatory: { chromeMediaSource: "tab", chromeMediaSourceId: streamId } },
    video: false,
  });
  active = true;
  // 1) Keep the tab audible (tab capture mutes it otherwise), at full quality.
  playCtx = new AudioContext();
  playCtx.createMediaStreamSource(stream).connect(playCtx.destination);
  // 2) Separate 16 kHz context: Chrome resamples the stream for us.
  capCtx = new AudioContext({ sampleRate: 16000 });
  await capCtx.audioWorklet.addModule("pcm-worklet.js");
  const node = new AudioWorkletNode(capCtx, "pcm-chunker");
  node.port.onmessage = (e) => {
    const buf = e.data; // ArrayBuffer of float32 samples (100 ms)
    if (ws?.readyState === WebSocket.OPEN) ws.send(buf);
    else { pending.push(buf); if (pending.length > 30) pending.shift(); }
  };
  capCtx.createMediaStreamSource(stream).connect(node);
  const mute = capCtx.createGain();
  mute.gain.value = 0; // keep the worklet pulled by the graph without making sound
  node.connect(mute).connect(capCtx.destination);
  await Promise.all([playCtx.resume(), capCtx.resume()]);
  stream.getAudioTracks()[0].addEventListener("ended", () => {
    chrome.runtime.sendMessage({ type: "capture-ended" }).catch(() => {});
  });
  connect();
}

function stop() {
  active = false;
  clearTimeout(retryTimer);
  try { if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "flush" })); } catch {}
  ws?.close();
  stream?.getTracks().forEach((t) => t.stop());
  playCtx?.close();
  capCtx?.close();
  pending.length = 0;
}

chrome.runtime.onMessage.addListener((msg, _s, reply) => {
  if (msg.target !== "offscreen") return false;
  if (msg.type === "start") {
    WS_URL = msg.ws;
    // A stream id can only be used once; a retried message must reuse the first attempt.
    if (msg.streamId !== startedId) { startedId = msg.streamId; starting = start(msg.streamId); }
    starting.then(() => reply({ ok: true }), (e) => reply({ error: String(e) }));
  }
  else if (msg.type === "stop") { stop(); reply({ ok: true }); }
  return true;
});
