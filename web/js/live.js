"use strict";
// Live subtitles over any window (desktop app). This page lives in a transparent window,
// always on top and click-through (desktop/src-tauri/src/live.rs):
// - The app captures what is playing on the computer (WASAPI loopback) and sends 100 ms chunks (PCM int16 mono 16 kHz)
//   over a channel; here they are forwarded to the server through /ws with their time, like the live transcript of a
//   recording (capture.js), but in an ephemeral session: the server recognizes and translates without saving anything
//   ({"type":"open","ephemeral":true}, vt/session.py; only the owner on this computer).
// - The last two lines are shown: the previous sentence dimmer and the one being said.
// - The app signals when the mouse passes over (live-hover): the handle appears, and only over it does the window take
//   the mouse to drag it (live_grip says where it is).
// - Errors go to the server log (client_error), like those of the main page.

const TAURI = window.__TAURI__;
const SR = 16000;
const KEEP_S = 5;       // offline: the last part, which is resent on reconnecting
const IDLE_MS = 6000;   // no new text: the strip goes away

const $ = (s) => document.querySelector(s);
const view = { root: $("#live"), strip: $("#strip"), grip: $("#grip"), prev: $("#prev"), now: $("#now") };
const live = { ws: null, open: false, samples: 0, pending: [], prevId: null, prevText: "", nowText: "", idle: 0, errors: new Set(),
  // latency: when each chunk arrived (page clock) to measure from voice to text on screen
  arrived: [], stats: { segments: 0, latency: [] } };
window.liveStats = live.stats;

function clientError(kind, message) {
  const key = `${kind}|${message}`;
  if (live.errors.has(key) || live.errors.size > 50) return;
  live.errors.add(key);
  console.warn(`[${kind}] ${message}`);
  if (live.ws?.readyState === WebSocket.OPEN) live.ws.send(JSON.stringify({ type: "client_error", kind, message: String(message).slice(0, 400) }));
}
window.addEventListener("error", (e) => { if (e.message) clientError("live.js", `${e.message} @ live.js:${e.lineno}`); });
window.addEventListener("unhandledrejection", (e) => clientError("live.promise", e.reason?.message || String(e.reason)));

/* ------------------------------------------------------------ text */
function render() {
  const now = live.nowText, prev = live.prevText;
  const waiting = !now && !prev;
  view.root.classList.toggle("waiting", waiting);
  // with no open sentence, the last confirmed one takes the main color
  view.prev.textContent = now ? prev : "";
  view.now.textContent = waiting ? t("Listening…") : now || prev;
  clearTimeout(live.idle);
  view.root.classList.remove("idle");
  live.idle = setTimeout(() => view.root.classList.add("idle"), waiting ? 2500 : IDLE_MS);
}

/* ------------------------------------------------------------ server */
function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.binaryType = "arraybuffer";
  live.ws = ws;
  live.open = false;
  ws.onmessage = (e) => {
    if (typeof e.data !== "string") return;
    const m = JSON.parse(e.data);
    if (m.type === "ready") {
      ws.send(JSON.stringify({ type: "open", id: `live_${Date.now().toString(36)}`, ephemeral: true }));
      for (const p of live.pending) ws.send(p.buf);
      live.pending = [];
      live.open = true;
    } else if (m.type === "auth" && !(m.owner && m.local)) {
      clientError("live", "the live session is only for the owner on this computer");
    } else if (m.type === "partial") {
      live.nowText = (m.es || `${m.committed || ""} ${m.tentative || ""}`).trim();
      render();
    } else if (m.type === "segment") {
      const s = m.segment;
      live.prevId = s.id;
      live.prevText = s.translation || s.text || "";
      live.nowText = "";
      latency(s.end);
      render();
    } else if (m.type === "translations") {
      const x = (m.items || []).find((i) => i.id === live.prevId);
      if (x?.translation) { live.prevText = x.translation; render(); }
    } else if (m.type === "denied") {
      clientError("live", `rejected: ${m.what}`);
    }
  };
  ws.onclose = () => {
    live.open = false;
    setTimeout(connect, 1000);  // the server restarted: the session comes back on its own
  };
}

// from voice to text: the end of the sentence (audio time) against when that audio arrived and when it is shown
function latency(end) {
  const a = live.arrived.find((x) => x.t >= end);
  if (!a) return;
  live.stats.segments++;
  live.stats.latency.push(Math.round(performance.now() - a.at));
  if (live.stats.latency.length > 200) live.stats.latency.shift();
}

function onAudio(data) {
  const pcm = new Int16Array(data instanceof ArrayBuffer ? data : data.buffer || new Uint8Array(data).buffer);
  const t = live.samples / SR;
  live.samples += pcm.length;
  const buf = new ArrayBuffer(8 + pcm.byteLength);
  new DataView(buf).setFloat64(0, t, true);
  new Int16Array(buf, 8).set(pcm);
  live.arrived.push({ t: live.samples / SR, at: performance.now() });
  if (live.arrived.length > 600) live.arrived.shift();
  if (live.open && live.ws.readyState === WebSocket.OPEN) {
    live.ws.send(buf);
  } else {
    live.pending.push({ end: live.samples / SR, buf });
    while (live.pending.length && live.pending[0].end < live.samples / SR - KEEP_S) live.pending.shift();
  }
}

/* ------------------------------------------------------------ window */
// the handle sits against the left of the strip, with its same height; the app knows where it is to take the mouse there
function placeGrip() {
  const r = view.strip.getBoundingClientRect();
  const w = view.grip.offsetWidth, gap = 6;
  const left = Math.max(0, r.left - gap - w);
  view.grip.style.left = `${left}px`;
  view.grip.style.height = `${r.height}px`;
  TAURI.core.invoke("live_grip", { x: left, y: r.top, w, h: r.height }).catch(() => {});
}

function start() {
  render();
  new ResizeObserver(placeGrip).observe(view.strip);
  window.addEventListener("resize", placeGrip);
  placeGrip();
  TAURI.event.listen("live-hover", (e) => view.root.classList.toggle("hover", !!e.payload?.over));
  TAURI.event.listen("live-error", (e) => clientError("live.audio", e.payload?.message || ""));
  view.grip.addEventListener("pointerdown", (e) => {
    if (e.button === 0) TAURI.window.getCurrentWindow().startDragging().catch((err) => clientError("live", `move: ${err}`));
  });
  connect();
  const ch = new TAURI.core.Channel();
  ch.onmessage = onAudio;
  TAURI.core.invoke("live_audio", { onAudio: ch }).catch((err) => clientError("live", `audio: ${err}`));
  // shown once it is already painted with its font (before, the window would look empty for an instant)
  document.fonts.ready.then(() => requestAnimationFrame(() => requestAnimationFrame(() =>
    TAURI.core.invoke("live_shown").catch((err) => clientError("live", `show: ${err}`)))));
}

if (TAURI?.core) start();
else render();  // in the browser only the strip is visible (no audio)
