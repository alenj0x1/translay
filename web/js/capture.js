"use strict";
// Record screen: a tab, a window or the whole screen (the browser's picker),
// the whole image or an area, and into the library like any other video.
//
// Nothing is lost even if the network drops or the tab is closed:
//   - MediaRecorder delivers one part per second; each one is stored in IndexedDB
//     before uploading it (PUT /api/capture/<id>/<n>, vt/capture.py) and deleted when
//     the server confirms it. Without a connection recording continues and uploads on return.
//   - When the app opens, what was left to upload (tab closed, computer off) is
//     finished uploading and assembled by itself. A single owner per recording (navigator.locks).
//   - Live, the audio goes through its own WebSocket (another session: it doesn't clash with what
//     is being watched) to have transcript and translation while recording. What isn't
//     confirmed ("covered") is stored and resent on reconnect. If something didn't get
//     processed live, the queue completes it with the final file.
//
// The source can change midway (another screen is shared, a phone that rotates): its sizes are noted
// (record.sizes) and the server builds the video on a canvas that fits them all, without distorting anything. If
// the source stops sending an image or disconnects, the bar says so and the recording is saved by itself.
//
// Sound: the browser brings that of the default Windows output and nothing else. What plays on another output
// (Zoom on the headphones) doesn't arrive, and a device that disconnects leaves the track silent. When recording a
// window or the screen on this computer, the server also records each device's output (vt/sysaudio.py) and
// uses it where the recording went silent. The bar warns when no sound is arriving (capBar).
//
// Area: hovering over the preview highlights the detected boxes
// (detectBoxes): where the image moves nonstop (a video) and straight-edged
// boxes (windows, panels, players). A click chooses, the wheel moves to the box that
// contains it and dragging marks an area by hand. The server does the cropping.

const CAP_DB = "translay-capture";
// height and video cap (kbit/s) at 30 frames: the same as in vt/capture.py (QUALITY)
const CAP_Q = {
  high: { label: t("High@@feminine"), h: 1080, kbps: 4000 },
  medium: { label: t("Medium@@feminine"), h: 720, kbps: 2000 },
  low: { label: t("Light@@feminine"), h: 480, kbps: 900 },
  audio: { label: t("Audio only"), h: 0, kbps: 0 },
};
i18nTrack(CAP_Q);  // when the language changes, its texts change too (i18n.js)
const CAP_PART_MS = 1000;
const CAP_LIVE_KEEP = 600;  // seconds of unconfirmed audio kept for resending
const CAP_NO_DATA_MS = 3000;  // without any part in this time, the recorder is stuck (startRecording)
const CAP_QUIET_DB = -60;    // a stretch lower than this (dBFS) is silence: no sound is arriving
const CAP_QUIET_S = 20;      // without sound for this long, the bar says so
const CAP_QUIET_WARN_S = 60; // and without a backup covering it, also a notice

const capOpts = { q: "medium", fps: 30 };
try { Object.assign(capOpts, JSON.parse(localStorage.getItem("capOpts") || "{}")); } catch { /* no storage */ }
if (!CAP_Q[capOpts.q]) capOpts.q = "medium";

/* ------------------------------------------------------------ IndexedDB */
// captures: {id, title, lib, q, fps, crop, sizes, parts, ended, started}; parts: {id, seq, blob}
let capDbP = null;
function capDb() {
  capDbP ||= new Promise((res, rej) => {
    const r = indexedDB.open(CAP_DB, 1);
    r.onupgradeneeded = () => {
      r.result.createObjectStore("captures", { keyPath: "id" });
      r.result.createObjectStore("parts", { keyPath: ["id", "seq"] });
    };
    r.onsuccess = () => res(r.result);
    r.onerror = () => rej(r.error);
  });
  return capDbP;
}
async function capTx(stores, mode, fn) {
  const db = await capDb();
  return new Promise((res, rej) => {
    const tx = db.transaction(stores, mode);
    let out;
    Promise.resolve(fn(...[stores].flat().map((s) => tx.objectStore(s)))).then((v) => { out = v; });
    tx.oncomplete = () => res(out);
    tx.onerror = tx.onabort = () => rej(tx.error);
  });
}
const idbReq = (r) => new Promise((res, rej) => { r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });
const capPut = (rec) => capTx("captures", "readwrite", (s) => s.put(rec));
const capGetAll = () => capTx("captures", "readonly", (s) => idbReq(s.getAll()));
const capPartPut = (id, seq, blob) => capTx("parts", "readwrite", (s) => s.put({ id, seq, blob }));
const capPartGet = (id, seq) => capTx("parts", "readonly", (s) => idbReq(s.get([id, seq])));
const capPartsDrop = (id, below) => capTx("parts", "readwrite", (s) => s.delete(IDBKeyRange.bound([id, 0], [id, below], false, true)));
const capDrop = (id) => capTx(["captures", "parts"], "readwrite", (c, p) => {
  c.delete(id);
  p.delete(IDBKeyRange.bound([id, 0], [id, Infinity]));
});

/* ------------------------------------------------------------ size estimate */
// What the final file measures: the area (or the whole image) at the quality's height
function capOutSize(w, h, q) {
  const H = CAP_Q[q].h;
  if (!H || !w || !h) return null;
  const s = Math.min(1, H / h);
  return { w: Math.floor((w * s) / 2) * 2, h: Math.floor((h * s) / 2) * 2 };
}
// video kbit/s: the quality's cap, proportional to the pixels (a small area weighs less)
function capKbps(out, q, fps) {
  const { h: H, kbps } = CAP_Q[q];
  if (!H || !out) return 0;
  const share = Math.min(1, Math.max(0.25, (out.w * out.h) / ((H * 16) / 9 * H)));
  return Math.round(kbps * share * (fps < 30 ? 2 / 3 : 1));
}
const capAudioKbps = (q) => (q === "audio" ? 96 : 128);
const capMBperMin = (kbps, q) => ((kbps + capAudioKbps(q)) * 60) / 8 / 1000;
function fmtMB(mb) {
  if (mb >= 1000) return `${(mb / 1000).toLocaleString(LOCALE, { maximumFractionDigits: 1 })} GB`;
  return `${mb < 10 ? mb.toLocaleString(LOCALE, { maximumFractionDigits: 1 }) : Math.round(mb)} MB`;
}
const fmtClock = (s) => {
  s = Math.floor(s);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${x}` : `${m}:${x}`;
};

/* ------------------------------------------------------------ box detection */
// On a small copy of the image (DW wide). Everything in 0..1 coordinates.
const DW = 480, CELL = 8;
const det = { w: 0, h: 0, prev: null, act: null, boxes: [], rects: [], motion: [], t: 0 };

function detReset() {
  Object.assign(det, { w: 0, h: 0, prev: null, act: null, boxes: [], rects: [], motion: [], t: 0 });
}

function detGray(video, canvas) {
  const vw = video.videoWidth, vh = video.videoHeight;
  if (!vw || !vh) return null;
  const w = DW, h = Math.max(CELL, Math.round((DW * vh) / vw));
  if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
  const c = canvas.getContext("2d", { willReadFrequently: true });
  c.drawImage(video, 0, 0, w, h);
  const d = c.getImageData(0, 0, w, h).data;
  const g = new Uint8Array(w * h);
  for (let i = 0, j = 0; j < g.length; i += 4, j++) g[j] = (d[i] * 77 + d[i + 1] * 150 + d[i + 2] * 29) >> 8;
  return { g, w, h };
}

// Motion: each cell stores how often it changes; those that change almost always are video
function detMotion({ g, w, h }) {
  const cw = Math.floor(w / CELL), ch = Math.floor(h / CELL);
  if (!det.prev || det.w !== w || det.h !== h) {
    det.w = w; det.h = h; det.prev = g; det.act = new Float32Array(cw * ch);
    return;
  }
  for (let cy = 0; cy < ch; cy++) {
    for (let cx = 0; cx < cw; cx++) {
      let diff = 0;
      for (let y = cy * CELL; y < cy * CELL + CELL; y += 2) {
        for (let x = cx * CELL; x < cx * CELL + CELL; x += 2) diff += Math.abs(g[y * w + x] - det.prev[y * w + x]);
      }
      const k = cy * cw + cx;
      det.act[k] = det.act[k] * 0.9 + (diff / 16 > 2.5 ? 0.1 : 0);  // ~3 s of memory
    }
  }
  det.prev = g;
  // active cells → connected groups (with a gap of one cell) → their rectangles
  const on = (x, y) => x >= 0 && y >= 0 && x < cw && y < ch && det.act[y * cw + x] > 0.18;
  const seen = new Uint8Array(cw * ch), out = [];
  for (let y = 0; y < ch; y++) {
    for (let x = 0; x < cw; x++) {
      if (seen[y * cw + x] || !on(x, y)) continue;
      let x0 = x, x1 = x, y0 = y, y1 = y, n = 0;
      const stack = [[x, y]];
      seen[y * cw + x] = 1;
      while (stack.length) {
        const [px, py] = stack.pop();
        n++;
        x0 = Math.min(x0, px); x1 = Math.max(x1, px); y0 = Math.min(y0, py); y1 = Math.max(y1, py);
        for (let dy = -2; dy <= 2; dy++) {
          for (let dx = -2; dx <= 2; dx++) {
            const nx = px + dx, ny = py + dy;
            if (on(nx, ny) && !seen[ny * cw + nx]) { seen[ny * cw + nx] = 1; stack.push([nx, ny]); }
          }
        }
      }
      const r = { x: x0 / cw, y: y0 / ch, w: (x1 - x0 + 1) / cw, h: (y1 - y0 + 1) / ch };
      if (r.w * r.h >= 0.004 && n >= 4) out.push(r);
    }
  }
  det.motion = out;
}

// Boxes: long horizontal and vertical edge segments that close into a rectangle
function detRects({ g, w, h }) {
  const T = 10, GAP = 2, MINH = 28, MINV = 18;  // T: soft edges of light interfaces (gray on white)
  const hs = [], vs = [];
  for (let y = 1; y < h; y++) {
    let s = -1, miss = 0;
    for (let x = 0; x <= w; x++) {
      const e = x < w && Math.abs(g[y * w + x] - g[(y - 1) * w + x]) > T;
      if (e) { if (s < 0) s = x; miss = 0; } else if (s >= 0 && ++miss > GAP) {
        if (x - miss - s >= MINH) hs.push({ y, a: s, b: x - miss });
        s = -1; miss = 0;
      }
    }
  }
  for (let x = 1; x < w; x++) {
    let s = -1, miss = 0;
    for (let y = 0; y <= h; y++) {
      const e = y < h && Math.abs(g[y * w + x] - g[y * w + x - 1]) > T;
      if (e) { if (s < 0) s = y; miss = 0; } else if (s >= 0 && ++miss > GAP) {
        if (y - miss - s >= MINV) vs.push({ x, a: s, b: y - miss });
        s = -1; miss = 0;
      }
    }
  }
  // the longest first; a 2 px thick edge counts once
  const thin = (list, key) => {
    list.sort((p, q) => (q.b - q.a) - (p.b - p.a));
    const kept = [];
    for (const s of list) {
      if (!kept.some((k) => Math.abs(k[key] - s[key]) <= 2 && s.a >= k.a - 3 && s.b <= k.b + 3)) kept.push(s);
      if (kept.length >= 160) break;
    }
    return kept;
  };
  const H = thin(hs, "y"), V = thin(vs, "x");
  const rects = [];
  for (let i = 0; i < H.length; i++) {
    for (let j = 0; j < H.length; j++) {
      const t = H[i], b = H[j];
      if (b.y - t.y < MINV) continue;
      const a = Math.max(t.a, b.a), z = Math.min(t.b, b.b);
      if (z - a < MINH) continue;
      const xs = V.filter((v) => v.a <= t.y + 3 && v.b >= b.y - 3 && v.x >= a - 3 && v.x <= z + 3).map((v) => v.x).sort((p, q) => p - q);
      if (xs.length < 2) continue;
      const add = (l, r) => { if (r - l >= MINH) rects.push({ x: l / w, y: t.y / h, w: (r - l) / w, h: (b.y - t.y) / h }); };
      add(xs[0], xs[xs.length - 1]);
      for (let k = 1; k < xs.length; k++) if (xs[k] - xs[k - 1] >= MINH) add(xs[k - 1], xs[k]);
    }
  }
  const out = [];
  for (const r of rects.sort((p, q) => q.w * q.h - p.w * p.h)) {
    if (r.w * r.h < 0.008 || r.w * r.h > 0.97) continue;
    if (!out.some((o) => iou(o, r) > 0.88)) out.push(r);
    if (out.length >= 60) break;
  }
  det.rects = out;
}

function iou(a, b) {
  const x = Math.max(0, Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x));
  const y = Math.max(0, Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y));
  const i = x * y;
  return i / (a.w * a.h + b.w * b.h - i || 1);
}
const inside = (r, px, py) => px >= r.x && px <= r.x + r.w && py >= r.y && py <= r.y + r.h;

// The part of m that falls inside r (0..1)
function covered(r, m) {
  const x = Math.max(0, Math.min(r.x + r.w, m.x + m.w) - Math.max(r.x, m.x));
  const y = Math.max(0, Math.min(r.y + r.h, m.y + m.h) - Math.max(r.y, m.y));
  return (x * y) / (m.w * m.h || 1);
}

// One pass: motion always; boxes every second. What moves is fitted to the smallest
// box that contains it (a video with still parts still takes its whole player).
function detectBoxes(video, canvas) {
  const f = detGray(video, canvas);
  if (!f) return;
  detMotion(f);
  const now = performance.now();
  if (now - det.t > 1000) { det.t = now; detRects(f); }
  const videos = [];
  for (const m of det.motion) {
    const box = det.rects.filter((r) => covered(r, m) > 0.85 && r.w * r.h < 0.9)
      .sort((p, q) => p.w * p.h - q.w * q.h)[0] || (m.w * m.h >= 0.01 ? m : null);
    if (box && !videos.some((v) => iou(v, box) > 0.88)) videos.push({ ...box, video: true });
  }
  det.boxes = [...videos, ...det.rects.filter((r) => !videos.some((v) => iou(v, r) > 0.88))];
}

// Boxes under the cursor, from smallest to largest (a video first if there is one)
function boxesAt(px, py) {
  const list = det.boxes.filter((b) => inside(b, px, py)).sort((a, b) => a.w * a.h - b.w * b.h);
  const vid = list.findIndex((b) => b.video);
  if (vid > 0) list.unshift(...list.splice(vid, 1));
  return list;
}

/* ------------------------------------------------------------ choose source and area */
const capUI = { stream: null, zone: null, hover: null, level: 0, drag: null, raf: 0, timer: 0 };
const capDlg = $("#cap-dlg"), capPrev = $("#cap-preview"), capBoxes = $("#cap-boxes");
const capWork = document.createElement("canvas");

const canCapture = () => !!navigator.mediaDevices?.getDisplayMedia && window.isSecureContext;

// Audio of a single window: Chromium records it with Windows per-process capture, which exists since
// build 20348 (Windows 11; platformVersion 13 or higher). There `windowAudio: "window"` is requested and a
// window brings only its application's sound; on Windows 10 the system doesn't allow it and the usual one is
// requested (the computer's audio), so as not to end up without sound.
let capWinAudio = false;
navigator.userAgentData?.getHighEntropyValues?.(["platformVersion"]).then((d) => {
  capWinAudio = navigator.userAgentData.platform === "Windows" && parseInt(d.platformVersion, 10) >= 13;
}).catch(() => {});
$("#cap-btn").hidden = $("#rec-btn").hidden = !canCapture();

async function pickSource() {
  // when a window or tab is chosen, the browser brings it to the front and Translay was left behind (as if it were
  // already recording or had closed): CaptureController asks not to change focus; in the desktop app,
  // the window also comes back to the front
  const controller = typeof CaptureController === "function" ? new CaptureController() : null;
  try {
    const s = await navigator.mediaDevices.getDisplayMedia({
      video: { frameRate: { ideal: 30, max: 30 } },
      audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
      systemAudio: "include", selfBrowserSurface: "exclude", surfaceSwitching: "include", monitorTypeSurfaces: "include",
      ...(capWinAudio ? { windowAudio: "window" } : {}),
      ...(controller ? { controller } : {}),
    });
    try { controller?.setFocusBehavior("no-focus-change"); } catch { /* full screen doesn't change focus */ }
    if (DESKTOP) desktopWindow().setFocus().catch(() => {});
    return s;
  } catch (e) {
    if (e?.name !== "NotAllowedError" && e?.name !== "AbortError") toast(t("Couldn't share the screen."));
    return null;
  }
}

function capStopStream(s) { s?.getTracks().forEach((t) => t.stop()); }

async function openCapture() {
  $("#import-pop").hidden = true;
  if (capRec.rec) return toast(t("A recording is already in progress"), "warn");
  const s = await pickSource();
  if (!s) return;
  capUseStream(s);
  if (!capDlg.open) capDlg.showModal();
}

function capUseStream(s) {
  capStopStream(capUI.stream);
  capUI.stream = s;
  capUI.zone = capUI.hover = null;
  detReset();
  capPrev.srcObject = s;
  capPrev.play().catch(() => {});
  s.getVideoTracks()[0]?.addEventListener("ended", () => { if (capDlg.open && capUI.stream === s) capDlg.close("cancel"); });
  clearInterval(capUI.timer);
  capUI.timer = setInterval(() => { if (capDlg.open) { detectBoxes(capPrev, capWork); capDraw(); } }, 250);
  capRender();
}

function capSrcSize() {
  return { w: capPrev.videoWidth || 0, h: capPrev.videoHeight || 0 };
}

// the chosen area in video pixels
function capCropPx() {
  const z = capUI.zone, { w, h } = capSrcSize();
  if (!z || !w) return null;
  const even = (n) => Math.floor(n / 2) * 2;  // as the server crops it (H.264: even sides)
  return { x: even(z.x * w), y: even(z.y * h), w: even(z.w * w), h: even(z.h * h) };
}

function capRender() {
  const hasAudio = !!capUI.stream?.getAudioTracks().length;
  const hasVideo = !!capUI.stream?.getVideoTracks().length;
  // the screen (and a window on Windows 10) bring the sound of the whole computer (a call,
  // notifications…); a tab, and a window on Windows 11, bring only their own
  const surface = capUI.stream?.getVideoTracks()[0]?.getSettings?.().displaySurface;
  $("#cap-warn").textContent = !hasAudio
    ? t("This source has no audio and can't be transcribed. Share a tab or the full screen with “Share audio” turned on.")
    : surface && surface !== "browser" && !(surface === "window" && capWinAudio)
      ? (DESKTOP ? t("All of the computer's audio is recorded, including calls and notifications.")
        : t("All of the computer's audio is recorded, including calls and notifications. To record just one video, share its tab."))
      : "";
  $("#cap-go").disabled = !hasAudio;
  const audioOnly = capOpts.q === "audio";
  $("#cap-stage").hidden = audioOnly || !hasVideo;
  $("#cap-zone-row").hidden = audioOnly || !hasVideo;
  $("#cap-fps-row").hidden = audioOnly;
  for (const b of $("#cap-q").children) b.classList.toggle("on", b.dataset.q === capOpts.q);
  for (const b of $("#cap-fps").children) b.classList.toggle("on", Number(b.dataset.fps) === capOpts.fps);
  const src = capSrcSize(), crop = capCropPx();
  const out = capOutSize(crop?.w || src.w, crop?.h || src.h, capOpts.q);
  $("#cap-zone").textContent = !src.w ? "" : crop ? t("Area · {w} × {h}", { w: crop.w, h: crop.h }) : t("Full area · {w} × {h}", { w: src.w, h: src.h });
  $("#cap-all").hidden = !crop;
  const mb = capMBperMin(capKbps(out, capOpts.q, capOpts.fps), capOpts.q);
  $("#cap-size").textContent = (out ? `${out.w} × ${out.h} · ` : "") + t("up to {min} per minute, {hour} per hour", { min: fmtMB(mb), hour: fmtMB(mb * 60) });
}

// the video fills the box with "contain": where it was drawn
function capFit() {
  const r = capBoxes.getBoundingClientRect(), { w, h } = capSrcSize();
  if (!w) return null;
  const s = Math.min(r.width / w, r.height / h);
  return { r, ox: (r.width - w * s) / 2, oy: (r.height - h * s) / 2, dw: w * s, dh: h * s };
}
function capPoint(e) {
  const f = capFit();
  if (!f) return null;
  return { x: Math.min(1, Math.max(0, (e.clientX - f.r.left - f.ox) / f.dw)), y: Math.min(1, Math.max(0, (e.clientY - f.r.top - f.oy) / f.dh)) };
}

function capDraw() {
  const f = capFit();
  const dpr = window.devicePixelRatio || 1;
  const rect = capBoxes.getBoundingClientRect();
  capBoxes.width = Math.round(rect.width * dpr);
  capBoxes.height = Math.round(rect.height * dpr);
  const c = capBoxes.getContext("2d");
  c.setTransform(dpr, 0, 0, dpr, 0, 0);
  c.clearRect(0, 0, rect.width, rect.height);
  if (!f) return;
  const px = (b) => [f.ox + b.x * f.dw, f.oy + b.y * f.dh, b.w * f.dw, b.h * f.dh];
  const accent = getComputedStyle(capDlg).getPropertyValue("--cap-mark").trim() || "#4c8dff";
  const sel = capUI.drag?.box || capUI.zone;
  if (sel) {  // outside the area, dimmed
    const [x, y, w, h] = px(sel);
    c.fillStyle = "rgba(0, 0, 0, .5)";
    c.fillRect(f.ox, f.oy, f.dw, f.dh);
    c.clearRect(x, y, w, h);
    c.strokeStyle = accent;
    c.lineWidth = 2;
    c.strokeRect(x + 1, y + 1, w - 2, h - 2);
  }
  if (capUI.hover && !capUI.drag && capUI.hover !== capUI.zone) {
    const [x, y, w, h] = px(capUI.hover);
    c.fillStyle = "rgba(76, 141, 255, .14)";
    c.fillRect(x, y, w, h);
    c.strokeStyle = accent;
    c.lineWidth = 1.5;
    c.setLineDash([6, 4]);
    c.strokeRect(x + 0.75, y + 0.75, w - 1.5, h - 1.5);
    c.setLineDash([]);
  }
}

capBoxes.addEventListener("pointermove", (e) => {
  const p = capPoint(e);
  if (!p) return;
  if (capUI.drag) {
    const a = capUI.drag.from;
    capUI.drag.box = { x: Math.min(a.x, p.x), y: Math.min(a.y, p.y), w: Math.abs(p.x - a.x), h: Math.abs(p.y - a.y) };
  } else {
    const list = boxesAt(p.x, p.y);
    capUI.list = list;
    capUI.level = Math.min(capUI.level, Math.max(0, list.length - 1));
    capUI.hover = list[capUI.level] || null;
  }
  capDraw();
});
capBoxes.addEventListener("pointerleave", () => { capUI.hover = null; capUI.level = 0; capDraw(); });
// the wheel goes up to the box that contains the current one (or down)
capBoxes.addEventListener("wheel", (e) => {
  if (!capUI.list?.length) return;
  e.preventDefault();
  capUI.level = Math.min(capUI.list.length - 1, Math.max(0, capUI.level + (e.deltaY < 0 ? 1 : -1)));
  capUI.hover = capUI.list[capUI.level];
  capDraw();
}, { passive: false });
capBoxes.addEventListener("pointerdown", (e) => {
  const p = capPoint(e);
  if (!p || e.button !== 0) return;
  capBoxes.setPointerCapture(e.pointerId);
  capUI.drag = { from: p, box: null };
});
capBoxes.addEventListener("pointerup", (e) => {
  const d = capUI.drag;
  capUI.drag = null;
  if (!d) return;
  const f = capFit();
  // dragging marks the area; a click (without moving) chooses the highlighted box
  const big = d.box && f && d.box.w * f.dw > 12 && d.box.h * f.dh > 12;
  capUI.zone = big ? d.box : capUI.hover || capUI.zone;
  if (capUI.zone && capUI.zone.w > 0.985 && capUI.zone.h > 0.985) capUI.zone = null;
  capUI.hover = null;
  capRender();
  capDraw();
});
$("#cap-all").addEventListener("click", () => { capUI.zone = null; capRender(); capDraw(); });
$("#cap-other").addEventListener("click", async () => {
  const s = await pickSource();
  if (s) capUseStream(s);
});
$("#cap-q").addEventListener("click", (e) => {
  const q = e.target.closest("[data-q]")?.dataset.q;
  if (!q) return;
  capOpts.q = q;
  capSaveOpts();
  capRender();
});
$("#cap-fps").addEventListener("click", (e) => {
  const fps = Number(e.target.closest("[data-fps]")?.dataset.fps);
  if (!fps) return;
  capOpts.fps = fps;
  capSaveOpts();
  capRender();
});
function capSaveOpts() {
  try { localStorage.setItem("capOpts", JSON.stringify(capOpts)); } catch { /* no storage */ }
}
capPrev.addEventListener("loadedmetadata", capRender);
capPrev.addEventListener("resize", capRender);
$("#cap-q").replaceChildren(...Object.entries(CAP_Q).map(([k, v]) => el("button", { class: "seg", type: "button", "data-q": k, text: v.label })));

capDlg.addEventListener("close", () => {
  clearInterval(capUI.timer);
  const s = capUI.stream, crop = capCropPx();  // before releasing the preview (the size comes from it)
  capUI.stream = null;
  capPrev.srcObject = null;
  if (capDlg.returnValue === "ok" && s) startRecording(s, crop);
  else capStopStream(s);
});

/* ------------------------------------------------------------ record */
const capRec = { rec: null, id: null, t0: 0, tick: 0, seq: 0, kbps: 0, chain: null, track: null, mutedAt: 0, record: null,
  backup: false, backupSound: false, soundAt: 0, audioLost: false, warned: false };

function capMime(audioOnly) {
  const list = audioOnly ? ["audio/webm;codecs=opus", "audio/webm"]
    : ["video/webm;codecs=h264,opus", "video/webm;codecs=vp8,opus", "video/webm"];
  return list.find((m) => MediaRecorder.isTypeSupported(m)) || "";
}

async function startRecording(stream, crop) {
  const q = capOpts.q, fps = capOpts.fps, audioOnly = q === "audio";
  const src = { w: stream.getVideoTracks()[0]?.getSettings().width || 0, h: stream.getVideoTracks()[0]?.getSettings().height || 0 };
  const out = capOutSize(crop?.w || src.w, crop?.h || src.h, q);
  const kbps = capKbps(out, q, fps);
  // what is recorded carries the whole image: margin so the area keeps its quality when cropped
  const share = crop && src.w ? Math.max(1, (src.w * src.h) / (crop.w * crop.h)) : 1;
  const recKbps = audioOnly ? 0 : Math.min(16000, Math.round(kbps * 1.5 * share));
  const tracks = audioOnly ? stream.getAudioTracks() : stream.getTracks();
  let rec;
  try {
    rec = new MediaRecorder(new MediaStream(tracks), { mimeType: capMime(audioOnly), videoBitsPerSecond: recKbps * 1000 || undefined, audioBitsPerSecond: 128000 });
  } catch {
    capStopStream(stream);
    return toast(t("This browser can't record the screen."));
  }
  const id = "cap_" + [...crypto.getRandomValues(new Uint8Array(12))].map((b) => b.toString(16).padStart(2, "0")).join("");
  const when = new Date();
  const title = t("Screen recording {date} {time}", { date: when.toLocaleDateString(LOCALE, { day: "numeric", month: "short" }),
    time: when.toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" }) });
  const record = { id, title, lib: vaults.current || "", q, fps, crop: crop ? [crop.x, crop.y, crop.w, crop.h].join(",") : "",
    sizes: src.w ? [`${src.w}x${src.h}`] : [], parts: 0, ended: false, started: Date.now() };
  try {
    await capPut(record);
  } catch {
    capStopStream(stream);
    return toast(t("The recording can't be saved in this browser (no space, or private mode)."));
  }
  const track = audioOnly ? null : stream.getVideoTracks()[0] || null;
  Object.assign(capRec, { rec, id, t0: performance.now(), seq: 0, kbps: kbps + capAudioKbps(q), track, mutedAt: 0, record,
    backup: false, backupSound: false, soundAt: 0, audioLost: false, warned: false });
  // this tab owns this recording as long as it lives (another one doesn't upload it at the same time)
  capOwn(id, () => new Promise((done) => { capRec.release = done; }));
  // each part is stored in order (and before uploading it)
  capRec.chain = Promise.resolve();
  const onData = (e) => {
    if (!e.data.size) return;
    capRec.chain = capRec.chain.then(async () => {
      const seq = capRec.seq++;
      try {
        await capPartPut(id, seq, e.data);
        record.parts = seq + 1;
        await capPut(record);
      } catch {
        toast(t("The browser doesn't have enough space. The recording stopped."));
        stopRecording();
        return;
      }
      capUpload(record);
    });
  };
  // the recorder goes down (the source disconnected suddenly): what was recorded is already saved in parts
  const onError = () => {
    toast(t("The recording was interrupted. What was recorded up to that point was saved."), "warn");
    stopRecording();
  };
  const onStop = async () => {
    if (capRec.muted) { capRec.muted = false; send({ type: "rec_mute", on: false }); }
    if (capRec.backup) { capRec.backup = false; send({ type: "rec_backup", on: false, id }); }
    capStopStream(stream);
    capRec.track = null;
    clearInterval(capRec.tick);
    liveStop();
    await capRec.chain;  // the last part is saved first
    record.ended = true;
    await capPut(record).catch(() => {});
    capRec.rec = null;
    capUpload(record);
  };
  Object.assign(rec, { ondataavailable: onData, onerror: onError, onstop: onStop });
  // The audio track delivers nothing (an output that sends no data): MediaRecorder waits for all the tracks and
  // records not even the image; the recording would end up empty. If no part arrived, it continues with the image
  // alone (the backup provides the sound, if there is one) and the bar warns there is no sound
  if (!audioOnly && stream.getAudioTracks().length && stream.getVideoTracks().length) {
    setTimeout(() => {
      if (capRec.rec !== rec || capRec.seq > 0 || rec.state !== "recording") return;
      let only;
      try {
        only = new MediaRecorder(new MediaStream(stream.getVideoTracks()), { mimeType: capMime(false), videoBitsPerSecond: recKbps * 1000 || undefined });
      } catch { return; }
      Object.assign(rec, { ondataavailable: null, onerror: null, onstop: null });
      rec.stop();
      Object.assign(only, { ondataavailable: onData, onerror: onError, onstop: onStop });
      capRec.rec = only;
      only.start(CAP_PART_MS);
      record.t0 = Date.now();  // the video starts here: the backup is aligned with this
      capPut(record).catch(() => {});
      capRec.audioLost = true;
      capBar();
    }, CAP_NO_DATA_MS);
  }
  // the browser's "Stop sharing", or the window or device being recorded no longer exists
  stream.getVideoTracks()[0]?.addEventListener("ended", () => {
    if (capRec.rec?.state === "recording") toast(t("The source stopped being shared. The recording was saved."), "ok");
    stopRecording();
  });
  // no image for a while (window minimized, phone locked or disconnected): the bar warns about it
  track?.addEventListener("mute", () => { capRec.mutedAt = performance.now(); capBar(); });
  track?.addEventListener("unmute", () => { capRec.mutedAt = 0; capBar(); });
  // the audio track drops (the output being recorded was disconnected): without a backup, the rest would be silent
  stream.getAudioTracks()[0]?.addEventListener("ended", () => {
    if (audioOnly) return stopRecording();
    capRec.audioLost = true;
    capBar();
  });
  capBackupStart(stream, record);
  rec.start(CAP_PART_MS);
  record.t0 = Date.now();  // with this the server aligns the backup with what was recorded
  capPut(record).catch(() => {});
  capMuteOthers(stream);
  liveStart(id, title, record.lib, stream);
  capRec.tick = setInterval(capBar, 500);
  capBar();
}

// "Mute other apps when recording a window" (Settings › Add and download): on Windows 10 a
// window brings the sound of the whole computer; the server (vt/appmute.py) mutes the other applications
// while the recording lasts and gives them their sound back when it stops or if this tab closes.
// On Windows 11 the window already brings only its own (capWinAudio) and it isn't needed.
function capMuteOthers(stream) {
  const track = stream.getVideoTracks()[0];
  if (!prefs.rec_mute_others || capWinAudio || !stream.getAudioTracks().length) return;
  if (track?.getSettings?.().displaySurface !== "window" || !(state.access?.local && state.access?.owner)) return;
  capRec.muted = true;
  send({ type: "rec_mute", on: true, label: track.label });
}

// Backup sound (vt/sysaudio.py): only when what is recorded brings the sound of the whole computer (the screen, or a
// window on Windows 10) and Translay runs on this computer. A tab (or a window on Windows 11) brings only its
// own: the backup would add that of other applications.
function capBackupStart(stream, record) {
  const surface = stream.getVideoTracks()[0]?.getSettings?.().displaySurface;
  if (!stream.getAudioTracks().length || !surface || surface === "browser" || (surface === "window" && capWinAudio)) return;
  if (!(state.access?.local && state.access?.owner)) return;
  capRec.backup = true;
  send({ type: "rec_backup", on: true, id: record.id, lib: record.lib });
}
// the server restarted midway: the new session doesn't know about the backup, it is requested again (continues in another file)
function capBackupAgain() {
  if (capRec.rec && capRec.backup) send({ type: "rec_backup", on: true, id: capRec.id, lib: capRec.record?.lib || "" });
}
function capBackupState(m) {
  if (m.id !== capRec.id) return;
  if (m.error) capRec.backup = false;
  else capRec.backupSound = !!m.sound;
  capBar();
}

// How long has no sound been arriving from the source? (0: it is arriving). Measured in livePcm; without that measurement, unknown.
function capQuietFor() {
  if (!capRec.rec || !live.node) return 0;
  if (capRec.audioLost) return Infinity;
  const since = (performance.now() - Math.max(capRec.soundAt, capRec.t0)) / 1000;
  return since >= CAP_QUIET_S ? since : 0;
}

function stopRecording() {
  if (capRec.rec && capRec.rec.state !== "inactive") capRec.rec.stop();
}

// Recording, or something left to upload? The desktop app doesn't close by itself in the meantime (desktop.js)
function capBusy() {
  return !!capRec.rec || [...capUp.values()].some((u) => u.state !== "error");
}

// Before closing the desktop app: the recording is stopped and it waits (up to `ms`) until what was recorded
// is saved and uploaded. Whatever doesn't get uploaded is finished by the server or by the next launch.
async function capSettle(ms = 6000) {
  if (!capBusy()) return;
  stopRecording();
  const t0 = Date.now();
  const pending = () => capRec.rec || [...capUp.values()].some((u) => u.state === "uploading" && u.next < u.record.parts);
  while (pending() && Date.now() - t0 < ms) await new Promise((r) => setTimeout(r, 200));
}

// The source changed size (another screen, a phone that rotates): it is noted to build the final video
function capTrackSize() {
  const r = capRec.record, s = capRec.track?.getSettings?.();
  if (!r || !s?.width || !s?.height) return;
  const key = `${s.width}x${s.height}`;
  if (r.sizes.includes(key) || r.sizes.length >= 16) return;
  r.sizes.push(key);
  capPut(r).catch(() => {});
}

/* ------------------------------------------------------------ upload (resumable) */
const capUp = new Map();  // id → {record, busy, next, delay, state}

// A single owner per recording across tabs; without Web Locks, the tab that started it
function capOwn(id, fn) {
  if (!navigator.locks) return fn();
  return navigator.locks.request("translay-cap-" + id, { ifAvailable: true }, (lock) => (lock ? fn() : null));
}

async function capUpload(record) {
  const u = capUp.get(record.id) || { record, busy: false, next: 0, delay: 1000, state: "uploading" };
  capUp.set(record.id, u);
  if (u.busy) { u.again = true; return; }
  u.busy = true;
  try {
    for (;;) {
      u.again = false;
      const fresh = (await capGetAll()).find((r) => r.id === record.id) || record;
      Object.assign(record, fresh);
      while (u.next < record.parts) {
        const part = await capPartGet(record.id, u.next);
        if (!part) { u.next++; continue; }  // already confirmed before reloading
        const r = await fetch(`/api/capture/${record.id}/${u.next}?${capQs(record)}`, { method: "PUT", body: part.blob });
        const body = await r.text();
        const next = Number((body.match(/next=(\d+)/) || [])[1]);
        // the server rejects the part (it isn't the network): retrying doesn't fix it
        if (r.status >= 400 && r.status < 500 && r.status !== 409 && r.status !== 408 && r.status !== 429) {
          throw Object.assign(new Error(body || String(r.status)), { fatal: true });
        }
        // the server's disk reached its reserve: it is retried just like without a connection, what was recorded stays here
        if (r.status === 507) throw Object.assign(new Error(body), { space: true });
        if (!r.ok && r.status !== 409) throw new Error(String(r.status));
        if (Number.isNaN(next)) throw new Error("no response");
        if (next > u.next) await capPartsDrop(record.id, next);
        else if (next < u.next) {  // the server lost parts already confirmed: there is no way to restore them
          throw Object.assign(new Error("lost"), { fatal: true });
        }
        u.next = next;
        u.delay = 1000;
        u.state = "uploading";
        capBar();
      }
      if (record.ended && !u.again) {
        await capFinish(record, u);
        return;
      }
      if (!u.again) return;
    }
  } catch (e) {
    if (e.fatal) {
      u.state = "error";
      capBar();
      toast(e.message === "lost" ? t("The recording's copy wasn't found on the server. It couldn't be completed.")
        : t("Couldn't save the recording. {error}", { error: e.message }));
      return;
    }
    // no connection: what was recorded stays on this computer and is retried with a growing wait
    u.state = e.space ? "no-space" : "offline";
    capBar();
    clearTimeout(u.retry);
    u.retry = setTimeout(() => capUpload(record), u.delay);
    u.delay = Math.min(15000, u.delay * 2);
  } finally {
    u.busy = false;
  }
}

// The recording options go with each part: if the page doesn't come back (the browser or the app was closed,
// or Translay is opened at another address), the server finishes it by itself with them (vt/capture.py, sweep).
// Another source shape midway through the recording: the chosen area no longer applies (the server builds a canvas).
function capQs(record, extra = {}) {
  const sizes = record.sizes || [];
  return new URLSearchParams({ q: record.q, fps: record.fps, crop: sizes.length > 1 ? "" : record.crop,
    sizes: sizes.join(","), title: record.title, lib: record.lib, t0: record.t0 || "", ...extra });
}

async function capFinish(record, u) {
  u.state = "assembling";
  capBar();
  const r = await fetch(`/api/capture/${record.id}/end?${capQs(record, { parts: record.parts })}`, { method: "PUT" });
  const text = await r.text();
  if (r.status === 409) { u.next = Number((text.match(/next=(\d+)/) || [])[1]) || 0; throw new Error("missing parts"); }
  if (!r.ok) {
    u.state = "error";
    capBar();
    toast(r.status === 400 ? t("The recording is empty and wasn't saved") : `${text}.`);
    if (r.status === 400) await capDrop(record.id).catch(() => {});
    return;
  }
  await capDrop(record.id).catch(() => {});
  capUp.delete(record.id);
  capRec.release?.();
  send({ type: "library" });
  if (prefs.import_mode !== "download") send({ type: "queue_add", video: record.id });
  capBar();
  toast(prefs.import_mode !== "download" ? t("Recording saved and added to the queue") : t("Recording saved to the library"), "ok",
    { label: t("View@@action"), onClick: () => playItem(record.id) });
}

// When the app opens: what was left half done (tab closed, no connection, computer off)
async function capResume() {
  let list = [];
  try { list = await capGetAll(); } catch { return; }
  for (const r of list) {
    if (r.id === capRec.id) continue;
    capOwn(r.id, async () => {
      if (!r.ended) { r.ended = true; await capPut(r).catch(() => {}); }
      await capUpload(r);
      // keeps the recording until it is finished (or until the tab is closed)
      while (capUp.has(r.id) && capUp.get(r.id).state !== "error") await new Promise((res) => setTimeout(res, 2000));
    });
  }
}
// the network came back: don't wait for the next retry
window.addEventListener("online", () => {
  for (const u of capUp.values()) if (u.state === "offline" || u.state === "no-space") { clearTimeout(u.retry); capUpload(u.record); }
});

/* ------------------------------------------------------------ live */
const live = { ws: null, id: null, title: "", lib: "", ctx: null, node: null, pending: [], covered: 0, samples: 0, open: false, closed: true, text: "" };

function liveStart(id, title, libId, stream) {
  Object.assign(live, { id, title, lib: libId, pending: [], covered: 0, samples: 0, open: false, closed: false, text: "" });
  liveConnect();
  if (!stream.getAudioTracks().length || !window.AudioContext) return;
  const ctx = new AudioContext();
  live.ctx = ctx;
  ctx.audioWorklet?.addModule("js/capture-worklet.js").then(() => {
    if (live.closed) return;
    const node = new AudioWorkletNode(ctx, "capture", { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1],
      processorOptions: { target: SR, chunk: 1600 } });
    const mute = ctx.createGain();
    mute.gain.value = 0;  // it is already heard at the source: here it is only analyzed
    ctx.createMediaStreamSource(new MediaStream(stream.getAudioTracks())).connect(node);
    node.connect(mute).connect(ctx.destination);
    node.port.onmessage = (e) => livePcm(e.data);
    live.node = node;
  }).catch(() => {});
}

function livePcm(pcm) {
  // is there sound? (for the bar's notice): one sample out of every 8 is enough
  let sum = 0, n = 0;
  for (let i = 0; i < pcm.length; i += 8, n++) sum += pcm[i] * pcm[i];
  if (n && 20 * Math.log10(Math.sqrt(sum / n) / 32768 || 1e-9) > CAP_QUIET_DB) capRec.soundAt = performance.now();
  const t = live.samples / SR;
  live.samples += pcm.length;
  const buf = new ArrayBuffer(8 + pcm.byteLength);
  new DataView(buf).setFloat64(0, t, true);
  new Int16Array(buf, 8).set(pcm);
  live.pending.push({ t, end: live.samples / SR, buf });
  // what isn't confirmed within 10 min is left for the queue (with the final file)
  while (live.pending.length && live.pending[0].end < live.samples / SR - CAP_LIVE_KEEP) live.pending.shift();
  if (live.open && live.ws.readyState === WebSocket.OPEN) live.ws.send(buf);
}

function liveConnect() {
  if (live.closed) return;
  const libPath = (location.pathname.match(/^\/b\/([a-z0-9-]+)/) || [])[1];
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws${libPath ? `?lib=${libPath}` : ""}`);
  ws.binaryType = "arraybuffer";
  live.ws = ws;
  live.open = false;
  ws.onmessage = (e) => {
    if (typeof e.data !== "string") return;
    const m = JSON.parse(e.data);
    if (m.type === "ready") {
      if (live.lib) ws.send(JSON.stringify({ type: "vault_open", id: live.lib }));
      else liveOpen();
    } else if (m.type === "glossary" && !live.open && (!live.lib || m.vault === live.lib)) {
      liveOpen();
    } else if (m.type === "covered") {
      live.covered = Math.max(0, ...m.ranges.map((r) => r[1]));
      live.pending = live.pending.filter((p) => p.end > live.covered);
    } else if (m.type === "segment") {
      live.text = m.segment.translation || m.segment.text || live.text;
      capBar();
    } else if (m.type === "partial" && (m.es || m.committed)) {
      live.text = m.es || `${m.committed} ${m.tentative}`.trim();
      capBar();
    }
  };
  ws.onclose = () => {
    live.open = false;
    capBar();
    if (!live.closed) setTimeout(liveConnect, 1000);
  };
}

// the new session opens the transcript and receives what wasn't confirmed (in order)
function liveOpen() {
  live.ws.send(JSON.stringify({ type: "open", id: live.id, name: live.title }));
  for (const p of live.pending) live.ws.send(p.buf);
  live.open = true;
  capBar();
}

function liveStop() {
  live.closed = true;
  if (live.ws?.readyState === WebSocket.OPEN) live.ws.send(JSON.stringify({ type: "end" }));
  setTimeout(() => live.ws?.close(), 3000);  // time to close the last sentence
  live.node?.disconnect();
  live.ctx?.close().catch(() => {});
  live.node = live.ctx = null;
}

/* ------------------------------------------------------------ recording bar */
function capBar() {
  const bar = $("#cap-bar");
  const recording = !!capRec.rec;
  const ups = [...capUp.values()].filter((u) => u.state !== "error");
  bar.hidden = !recording && !ups.length;
  if (bar.hidden) return;
  // "no connection" is only when what was recorded can't be uploaded (the live transcript doesn't count:
  // if it doesn't arrive, the queue completes it with the final file)
  const offline = ups.some((x) => x.state === "offline");
  const full = ups.some((x) => x.state === "no-space");
  const noImage = recording && capRec.mutedAt && performance.now() - capRec.mutedAt > 2000;
  const quiet = recording ? capQuietFor() : 0;
  const covered = quiet && capRec.backup && capRec.backupSound;  // the backup does have sound: that one is used
  if (quiet && !covered && !capRec.warned && (capRec.audioLost || quiet >= CAP_QUIET_WARN_S)) {
    capRec.warned = true;
    toast(capRec.audioLost ? t("The recording lost its sound. Stop it and choose the source again to get it back.")
      : t("The recording isn't getting any sound. Check that what you're recording can be heard on this computer."), "warn");
  }
  bar.classList.toggle("quiet", !!quiet && !covered);
  bar.classList.toggle("rec", recording);
  $("#cap-stop").hidden = !recording;
  if (recording) {
    capTrackSize();
    const secs = (performance.now() - capRec.t0) / 1000;
    $("#cap-time").textContent = fmtClock(secs);
    $("#cap-meta").textContent = noImage ? t("The source isn't sending video")
      : offline ? t("Offline. Saving on this computer") : full ? t("Disk full. Saving on this device")
      : covered ? t("No sound from the source: recording the computer's")
      : quiet ? (capRec.audioLost ? t("The source's sound was lost") : t("No sound for {time}", { time: fmtClock(quiet) }))
      : t("up to {size}", { size: fmtMB((capRec.kbps * secs) / 8 / 1000) });
  } else {
    const done = ups.find((x) => x.state === "assembling"), u = ups[0];
    $("#cap-time").textContent = done ? t("Building the video") : offline ? t("Offline") : full ? t("Disk full")
      : t("Saving the recording");
    $("#cap-meta").textContent = done ? "" : offline ? t("It will upload when the connection is back")
      : full ? t("It will be saved once there is free space")
      : u.record.parts ? `${Math.min(99, Math.round((u.next / u.record.parts) * 100))} %` : "";
  }
  $("#cap-live").textContent = recording ? live.text : "";
}

$("#cap-btn").addEventListener("click", openCapture);
$("#cap-stop").addEventListener("click", stopRecording);
window.addEventListener("beforeunload", (e) => {
  // closing while recording cuts the recording (what was recorded is uploaded when the app is opened again)
  if (capRec.rec) e.preventDefault();
});
if (window.indexedDB) capResume();
