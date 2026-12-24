"use strict";
// The video's audio to the server, the audio processed ahead, when it is a good time to
// play, the sync between the videos, the dubbed voice over the original and the language selector.
// Shares the global scope with app.js (loaded right after it).

/* ------------------------------------------------------------ audio → server */
async function ensureAudio() {
  if (state.audio) {
    if (state.audio.ctx.state === "suspended") await state.audio.ctx.resume();
    return;
  }
  const ctx = new AudioContext({ latencyHint: "interactive" });
  const src = ctx.createMediaElementSource(vEn);
  // original → (gain) → speakers; the ASR capture goes before the gain
  const orig = ctx.createGain();
  const dub = ctx.createGain();
  const master = ctx.createGain();  // volume and mute of the controls
  orig.gain.value = origLevel();
  master.gain.value = player.muted ? 0 : player.volume;
  master.connect(ctx.destination);
  src.connect(orig).connect(master);
  dub.connect(master);
  state.audio = { ctx, orig, dub, master };  // complete before waiting for anything: the voice can already play
  // capture (recognizing live what is playing) needs https or this computer; without it,
  // the server's queue does it
  if (!ctx.audioWorklet) return;
  try {
    await ctx.audioWorklet.addModule("js/capture-worklet.js");
  } catch (e) {
    console.warn("no audio capture", e);
    return;
  }
  const node = new AudioWorkletNode(ctx, "capture", {
    numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1],
    processorOptions: { target: SR, chunk: 1600 },
  });
  const mute = ctx.createGain();
  mute.gain.value = 0;
  src.connect(node);
  node.connect(mute).connect(ctx.destination);
  node.port.onmessage = (e) => onPcm(e.data);
  state.audio.node = node;
}

function isCovered(t) {
  return state.covered.some(([a, b]) => t >= a - 0.05 && t < b - 0.25);
}

function onPcm(pcm) {
  if (state.ahead || !state.ready || !state.videoId || vEn.paused || vEn.seeking) return;
  const t = Math.max(0, vEn.currentTime - pcm.length / SR);
  if (isCovered(vEn.currentTime)) {
    // stretch already transcribed: what was saved is shown and no GPU is spent
    if (state.sending) send({ type: "stop", t });
    state.sending = false;
    return;
  }
  state.sending = true;
  const buf = new ArrayBuffer(8 + pcm.byteLength);
  new DataView(buf).setFloat64(0, t, true);
  new Int16Array(buf, 8).set(pcm);
  state.ws.send(buf);
}

/* ------------------------------------------------------------ audio ahead */
// The file's audio is decoded in the browser (already resampled to 16 kHz)
// and sent ahead of playback, at the pace the server processes
// (one block per confirmation). That way captions, translation and Spanish voice
// are ready when the video reaches each sentence: everything plays in sync.
// If the file can't be decoded, live capture remains as a fallback.
const AHEAD_OF_DUB = 25;  // maximum seconds of recognition ahead of what is dubbed
const AHEAD_CHUNK = 3.0;  // seconds per block (larger = fewer inferences per second of video)
const feeder = { pcm: null, pos: 0, run: 0, spanStart: 0, inSpan: false, ack: null };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function prepareAhead(src) {
  const run = ++feeder.run;
  feeder.pcm = null;
  state.ahead = false;
  try {
    const data = await (await fetch(src)).arrayBuffer();
    const buf = await new OfflineAudioContext(1, 1, SR).decodeAudioData(data);
    if (run !== feeder.run) return;
    const n = buf.length;
    const mono = new Float32Array(n);
    for (let c = 0; c < buf.numberOfChannels; c++) {
      const d = buf.getChannelData(c);
      for (let i = 0; i < n; i++) mono[i] += d[i] / buf.numberOfChannels;
    }
    feeder.pcm = mono;
    feeder.pos = feeder.spanStart = vEn.currentTime || 0;
    feeder.inSpan = false;
    state.ahead = true;
    feedLoop(run);
  } catch (e) {
    state.ahead = false;  // fallback: capture while playing
  }
}

function waitAck(ms) {
  return new Promise((resolve) => {
    const t = setTimeout(() => { feeder.ack = null; resolve(); }, ms);
    feeder.ack = () => { clearTimeout(t); feeder.ack = null; resolve(); };
  });
}

async function feedLoop(run) {
  while (run === feeder.run) {
    if (!state.ready || !state.videoId || state.ws?.readyState !== WebSocket.OPEN) { await sleep(300); continue; }
    const total = feeder.pcm.length / SR;
    const span = state.covered.find(([a, b]) => feeder.pos >= a - 0.05 && feeder.pos < b - 0.25);
    if (span) {  // already processed: skipped
      if (feeder.inSpan) send({ type: "stop" });
      feeder.inSpan = false;
      feeder.pos = feeder.spanStart = span[1];
      continue;
    }
    // don't get too far ahead of what is already dubbed: recognition and voice share the GPU,
    // and the urgent thing is to dub what is going to be heard first
    const lead = wantsVoice() ? AHEAD_OF_DUB : 120;
    if (feeder.pos > Math.max(vEn.currentTime, dubFrontier()) + lead) { await sleep(400); continue; }
    if (feeder.pos >= total - 0.05) {
      if (feeder.inSpan) send({ type: "end" });
      feeder.inSpan = false;
      await sleep(500);
      continue;
    }
    const a = Math.floor(feeder.pos * SR);
    const b = Math.min(feeder.pcm.length, a + AHEAD_CHUNK * SR);
    const pcm = new Int16Array(b - a);
    for (let i = a; i < b; i++) pcm[i - a] = Math.max(-1, Math.min(1, feeder.pcm[i])) * 32767;
    const msg = new ArrayBuffer(8 + pcm.byteLength);
    new DataView(msg).setFloat64(0, a / SR, true);
    new Int16Array(msg, 8).set(pcm);
    const acked = waitAck(2500);
    state.ws.send(msg);
    feeder.inSpan = true;
    feeder.pos = b / SR;
    await acked;
  }
}

function processedSpan(t) {
  // continuous processed stretch containing t (null if t hasn't been processed yet)
  return state.covered.find(([a, b]) => t >= a - 0.5 && t < b) || null;
}

function frontier(done) {
  // up to where, from the playback point, everything is ready according to `done`;
  // never beyond the continuous processed stretch (gaps aren't ready)
  const t = vEn.currentTime;
  const span = processedSpan(t);
  if (!span) return t;
  for (const s of state.segments) {
    if (s.end < t) continue;
    if (s.start >= span[1]) break;
    if (!done(s)) return Math.max(t, s.start);
  }
  return span[1];
}
const dubFrontier = () => frontier((s) => s.dub || !s.translation);

// the server dubs first what is going to be heard
setInterval(() => { if (state.videoId) send({ type: "pos", t: vEn.currentTime }); }, 1000);

function feederSeek(t) {
  if (state.serverSide) { send({ type: "pos", t }); return; }  // the queue jumps with the video
  if (!state.ahead || isCovered(t)) return;
  // within the stretch being sent there is no need to restart
  if (t >= feeder.spanStart - 0.5 && t <= feeder.pos + 0.5) return;
  if (feeder.inSpan) send({ type: "seek", t });
  feeder.inSpan = false;
  feeder.pos = feeder.spanStart = t;
}


/* ------------------------------------------------------------ good time to play */
// Compares what is already dubbed ahead of the playback point with the real
// processing speed. Speed is measured in SECONDS OF VOICE dubbed per
// second: an intro without voice is processed almost instantly and, measured in seconds of
// video, gave a false "ready" that fell out of sync once speech started. For what
// is coming, a pessimistic voice density is assumed (at least 70 %).
const readiness = { hist: [], ok: false, need: null };

function isReadyAt(t) {
  const span = processedSpan(t);
  if (!span) return false;
  return !state.segments.some((s) => s.end > t && s.start < t + 10 && !segDone(s) && s.start < span[1]);
}

function readyFrontier() {
  // without voice the translation is enough
  return wantsVoice() ? dubFrontier() : frontier((s) => !!s.translation);
}

const segDone = (s) => (wantsVoice() ? !!s.dub : !!s.translation);

function speechDensity() {
  // fraction of voice in what has been processed of this video (minimum 0.7: there may be more ahead)
  const cov = state.covered.reduce((a, [x, y]) => a + (y - x), 0);
  const speech = state.segments.reduce((a, s) => a + (s.end - s.start), 0);
  return cov > 30 ? Math.min(1, Math.max(0.7, speech / cov)) : 1;
}

setInterval(() => {
  const box = $("#ready");
  if (!state.videoId || !vEn.duration) { box.hidden = true; return; }
  if (!state.translates && state.lang) {
    // in its language (e.g. already in Spanish) there is no voice to wait for: it always plays; what hasn't
    // been transcribed yet is marked in the transcript and is transcribed while listening
    box.hidden = true;
    readiness.ok = true;
    if (state.autoWait && vEn.paused && vEn.readyState >= 2) {
      state.autoWait = false;
      vEn.play().catch(() => {});
    }
    return;
  }
  if (!state.ahead) { box.hidden = true; return; }
  const pos = vEn.currentTime;
  const end = vEn.duration;
  const f = readyFrontier();
  const now = performance.now() / 1000;
  // accumulated ready voice of the video (grows only when voice is dubbed, not with silences)
  const voiced = state.segments.reduce((a, s) => a + (segDone(s) ? s.end - s.start : 0), 0);
  readiness.hist.push([now, voiced]);
  while (readiness.hist.length > 2 && now - readiness.hist[0][0] > 30) readiness.hist.shift();
  const h = readiness.hist;
  let rate = null;
  if (now - h[0][0] >= 8) {
    const mx = h.reduce((a, [x]) => a + x, 0) / h.length;
    const my = h.reduce((a, [, y]) => a + y, 0) / h.length;
    const sxy = h.reduce((a, [x, y]) => a + (x - mx) * (y - my), 0);
    const sxx = h.reduce((a, [x]) => a + (x - mx) ** 2, 0);
    rate = Math.max(0, sxy / (sxx || 1)) / speechDensity();  // seconds of video per second
  }
  const left = end - pos;
  const MIN_LEAD = 12;
  // slower than the video: the margin covers what would be lost in the next few minutes
  let need = 20;
  if (rate !== null) need = rate >= 1 ? MIN_LEAD : MIN_LEAD + Math.min(left, 300) * (1 - rate);
  readiness.need = readiness.need == null ? need : readiness.need * 0.8 + need * 0.2;
  need = Math.max(MIN_LEAD, Math.min(readiness.need, left));
  const lead = f - pos;
  // hysteresis: once ready, it only goes back to "preparing" if the margin drops quite a bit
  // without a measured speed (first 8 s), 30 s ready ahead is enough: it suffices to
  // measure it while playing, and if margin then runs short it pauses by itself
  const SAFE_LEAD = 30;
  const ok = f >= end - 1 || lead >= (rate === null ? Math.min(SAFE_LEAD, left)
    : readiness.ok ? need * 0.6 : need);
  readiness.ok = ok;
  // wait for what's ready: start (autoplay) or resume (pause for lack of voice)
  // waiting only makes sense if the voice is going to arrive: the server processes nothing for a view-only guest
  // (neither the queue nor live audio), so waiting left them paused forever. They hear the original
  // where voice is missing and the dubbed one where it already is.
  const canWait = canImport();
  const waitPref = prefs.wait_ready !== false && canWait;
  if (state.autoWait && vEn.paused && (ok || (!waitPref && vEn.readyState >= 3))) {
    state.autoWait = false;
    vEn.play().catch(() => {});
  } else if (!ok && waitPref && state.dubMode && !vEn.paused && !state.forcePlay && !state.sending) {
    // something still without Spanish voice is playing (a jump, or the dubbing fell behind):
    // pauses and resumes by itself when ready, so there are no stops
    state.autoWait = true;
    vEn.pause();
  }
  box.dataset.state = ok ? "ok" : "wait";
  // coming out of standby, the models take a while to load (the voice, up to ~20 s): it says so
  const readyPct = Math.min(99, Math.round(lead / need * 100));
  box.querySelector("span").textContent = ok ? t("Ready to play")
    : !canWait ? t("This part has no dubbed voice yet")
    : state.power === "loading" ? t("Loading models")
    : state.autoWait ? t("Resumes when ready {pct} %", { pct: readyPct }) : t("Preparing {pct} %", { pct: readyPct });
  box.querySelector("em").style.width = `${Math.min(100, lead / need * 100)}%`;
  // visible when paused (to know when to press play) and while playing only if
  // the dubbing is falling short; the preference can hide it entirely
  box.hidden = prefs.ready_chip === "never" || (ok && !vEn.paused && prefs.ready_chip !== "always");
}, 500);

/* ------------------------------------------------------------ video sync */
vEn.addEventListener("play", async () => {
  if (!state.audio) {
    // the capture takes a few ms to set up: pause, set it up and resume at the
    // same point so as not to lose the first words
    const t = vEn.currentTime;
    vEn.pause();
    await ensureAudio();
    vEn.currentTime = t;
    vEn.play();
    return;
  }
  ensureAudio();
  vEs.currentTime = vEn.currentTime;
  vEs.play().catch(() => {});
});
vEn.addEventListener("pause", () => {
  vEs.pause();
  // also freezes the dubbed voice at its point (when the video ends, let the sentence finish)
  if (!vEn.ended) state.audio?.ctx.suspend();
});
vEn.addEventListener("ended", () => {
  endLive("end");
  playNextInContext();  // playlist or several open: the next one follows
});
vEn.addEventListener("seeking", () => {
  state.forcePlay = false;  // after a jump it waits for what's ready again
  if (!vEn.paused) readiness.ok = isReadyAt(vEn.currentTime);
  vEs.currentTime = vEn.currentTime;
  stopDub();
  endLive("seek");
  feederSeek(vEn.currentTime);
});
vEn.addEventListener("ratechange", () => {
  vEs.playbackRate = vEn.playbackRate;
  // the current sentence resumes at the new speed from where it was, even if it is running late
  const c = player.cur;
  const { ended } = player;
  stopDub();
  player.ended = ended;
  if (c) player.resume = { id: c.id, offset: c.offset + (vEn.currentTime - c.at) * c.rate, rate: c.rate, at: vEn.currentTime };
  rollRate(vEn.playbackRate);
});
vEn.addEventListener("timeupdate", () => {
  if (!vEn.paused && Math.abs(vEs.currentTime - vEn.currentTime) > 0.2) vEs.currentTime = vEn.currentTime;
  renderCaptions();
  renderActive();
  renderHead();
});

function endLive(kind) {
  if (state.sending) send({ type: kind, t: vEn.currentTime });
  state.sending = false;
  state.live = { committed: "", tentative: "" };
  renderCaptions();
}


/* ------------------------------------------------------------ Spanish voice */
// Live: each dubbed sentence plays as soon as it is ready, one after another (like an
// interpreter). On replay: each sentence plays exactly at its moment.
const DUCK_LEVELS = { silence: 0, low: 0.14, medium: 0.3 };
const duck = () => DUCK_LEVELS[prefs.duck] ?? 0.14;  // volume of the original under the Spanish voice

/* ------------------------------------------------------------ background without the original voice */
// With the background separated from the video (vt/separation.py: music and effects without the original voice),
// while listening to the dub that background plays, in sync with the video, and the original stays muted: the original
// language is no longer heard under the dubbed voice. Without a background (not separated yet, or "Background without
// the original voice" off), as always: the original turned down.
const bgEl = new Audio();
bgEl.preload = "auto";
bgEl.preservesPitch = true;
let bgNode = null;
const bgUrl = () => (prefs.bg_separate !== false && state.videoId && lib.videos?.[state.videoId]?.bg) || "";
// without a dubbed voice for some sentence (another target language not dubbed yet, a voice being redone) the
// original can't go silent: only music would be heard where the voice is missing. Then, as before, the original turned down.
const allDubbed = () => state.segments.every((s) => !s.translation || !!s.dub);
const bgActive = () => !!(state.dubMode && bgUrl() && bgEl.readyState >= 2 && allDubbed());
function origLevel() {
  if (!state.dubMode) return 1;
  return bgActive() ? 0 : duck();
}
function bgSync() {
  const url = bgUrl();
  if (!url) {
    if (bgEl.getAttribute("src")) { bgEl.pause(); bgEl.removeAttribute("src"); bgEl.load(); }
  } else if (bgEl.getAttribute("src") !== url) {
    bgEl.src = url;
  }
  if (state.audio && !bgNode && url) {  // through the same volume and mute as the rest (master)
    bgNode = state.audio.ctx.createMediaElementSource(bgEl);
    state.audio.bgGain = state.audio.ctx.createGain();
    bgNode.connect(state.audio.bgGain).connect(state.audio.master);
  }
  const on = bgActive();
  if (state.audio?.bgGain) state.audio.bgGain.gain.setTargetAtTime(on ? 1 : 0, state.audio.ctx.currentTime, 0.05);
  if (state.audio) state.audio.orig.gain.setTargetAtTime(origLevel(), state.audio.ctx.currentTime, 0.05);
  if (!url || !state.dubMode || vEn.paused) {
    if (!bgEl.paused) bgEl.pause();
    return;
  }
  if (bgEl.playbackRate !== vEn.playbackRate) bgEl.playbackRate = vEn.playbackRate;
  if (Math.abs(bgEl.currentTime - vEn.currentTime) > 0.12) bgEl.currentTime = vEn.currentTime;  // drift or jump
  if (bgEl.paused) bgEl.play().catch(() => {});
}
for (const ev of ["play", "pause", "seeked", "ratechange", "loadedmetadata"]) vEn.addEventListener(ev, bgSync);
bgEl.addEventListener("canplay", bgSync);
setInterval(bgSync, 500);
const dubBuf = new Map();    // sentence id → AudioBuffer
const player = { cur: null, queue: [], volume: 1, muted: false, ended: null, resume: null };
const SLIP_S = 5;  // up to how much lateness a sentence starts whole after the previous one; beyond that it goes back to the video
const CATCH_UP = 1.08;  // and at what speed, until it catches up (the same as in the exported video, vt/exporter.py)

let decodeCtx = null;
// at most 3 voice downloads at once: the video and its ranges always have a free connection
const dubSlots = { busy: 0, wait: [] };
async function dubFetch(url) {
  while (dubSlots.busy >= 3) await new Promise((r) => dubSlots.wait.push(r));
  dubSlots.busy++;
  try {
    const res = await fetch(url);
    if (!res.ok) throw Object.assign(new Error(`voice ${res.status}`), { status: res.status });
    return await res.arrayBuffer();
  }
  finally { dubSlots.busy--; dubSlots.wait.shift()?.(); }
}

async function loadDub(seg) {
  if (!seg.dub) return;
  const url = seg.dub.url || (state.prefix || "") + "/audio/" + seg.dub.file;
  const had = dubBuf.get(seg.id);
  if (had?.url === url && !(had.retryAt && Date.now() >= had.retryAt)) return;
  dubBuf.set(seg.id, { url, buf: null });  // in progress
  try {
    const data = await dubFetch(url);
    // AudioBuffers work in any context: it is decoded even if there is no playback yet
    const ctx = state.audio?.ctx || (decodeCtx ||= new OfflineAudioContext(1, 1, 48000));
    dubBuf.set(seg.id, { url, buf: await ctx.decodeAudioData(data) });
  } catch (e) {
    // if the file doesn't exist (404) it isn't requested again; if the network failed, it is retried in a few seconds
    // (before it was retried on every round: thousands of requests for a missing file)
    if (e.status === 404 || e.status === 410) dubBuf.set(seg.id, { url, buf: null, missing: true });
    else dubBuf.set(seg.id, { url, buf: null, retryAt: Date.now() + 5000 });
  }
}

function stopDub() {
  if (player.cur) {
    try { player.cur.src.stop(); } catch (e) { /* already ended */ }
  }
  player.cur = null;
  player.queue = [];
  player.ended = player.resume = null;
}

function playDub(seg, offset = 0, rate = 1) {
  const item = dubBuf.get(seg.id);
  if (!item?.buf || !state.audio) return;
  // another speed (the video's, or catching up): without changing the pitch
  if (vEn.playbackRate !== 1 || rate !== 1) return playDubStretched(seg, item, offset, rate);
  const src = state.audio.ctx.createBufferSource();
  src.buffer = item.buf;
  src.playbackRate.value = rate;
  src.connect(state.audio.dub);
  src.start(0, offset);
  player.cur = { src, id: seg.id, offset, rate, at: vEn.currentTime };
  src.onended = () => {
    if (player.cur?.src === src) {
      player.cur = null;
      player.ended = { id: seg.id, start: seg.start, at: vEn.currentTime };
      liveNext();
    }
  };
}

// another speed: the voice goes through an <audio> that speeds up without changing the pitch (preservesPitch)
function playDubStretched(seg, item, offset, rate) {
  const a = new Audio(item.url);
  a.preservesPitch = true;
  a.playbackRate = rate * vEn.playbackRate;
  a.currentTime = offset;
  const node = state.audio.ctx.createMediaElementSource(a);
  node.connect(state.audio.dub);
  // when it ends or is cut off, the element and its node are released (otherwise they pile up sentence by sentence)
  const release = () => { a.pause(); node.disconnect(); a.removeAttribute("src"); a.load(); };
  const handle = { stop: release };
  player.cur = { src: handle, id: seg.id, offset, rate, at: vEn.currentTime };
  a.addEventListener("ended", () => {
    release();
    if (player.cur?.src === handle) {
      player.cur = null;
      player.ended = { id: seg.id, start: seg.start, at: vEn.currentTime };
      liveNext();
    }
  });
  a.play().catch(() => {});
}

function liveEnqueue(seg) {
  if (!state.dubMode) return;
  player.queue.push(seg);
  if (!player.cur) liveNext();
}

function liveNext() {
  const seg = player.queue.shift();
  if (!seg) return;
  // if delay builds up, it speeds up a little to catch up with the video
  const lag = player.queue.reduce((a, s) => a + (s.dub?.dur || 0), 0);
  playDub(seg, 0, lag > 3 ? 1.12 : 1);
}

// Which sentence is due at second `t`, from which point of its voice and at what speed. `ended`: the last one that
// ended and when. If the previous one ran over its time, the next one is said whole and somewhat faster until it
// catches up with the video, like a dubbing actor running late: in a quick exchange, jumping to the video's point swallowed
// short replies whole. What was already said isn't repeated: at CATCH_UP a sentence ends before its duration and its end played again.
function nextDub(segs, t, ended, ready) {
  const chained = !!ended && Math.abs(ended.at - t) < 0.3;
  let i = 0;
  if (ended) {  // if that sentence no longer exists (it was redone while playing), it continues from where it started
    const last = segs.findLastIndex((s) => s.id === ended.id);
    i = last >= 0 ? last + 1 : segs.findIndex((s) => s.start > ended.start);
    if (i < 0) return null;
  }
  for (; i < segs.length; i++) {
    const s = segs[i];
    if (s.start > t) break;
    if (!s.dub) continue;
    const late = t - s.start;
    const whole = chained && late > 0.1 && late < SLIP_S;
    if ((!whole && late > s.dub.dur - 0.15) || !ready(s)) continue;
    return { seg: s, offset: whole ? 0 : late, rate: whole ? CATCH_UP : 1 };
  }
  return null;
}

setInterval(() => {
  const t = vEn.currentTime;
  // preload of the voices for the next 15 s
  for (const s of state.segments) {
    if (s.start > t + 15) break;
    const b = dubBuf.get(s.id);
    if (s.dub && s.end > t - 1 && (!b || (b.retryAt && Date.now() >= b.retryAt))) loadDub(s);
  }
  // when the video ends, the sentences that were running late are said; when paused, nothing
  if (!state.dubMode || !state.audio || (vEn.paused && !(vEn.ended && player.ended)) || state.sending || player.cur) return;
  const ready = (s) => !!dubBuf.get(s.id)?.buf;
  const back = player.resume;
  player.resume = null;
  if (back && Math.abs(back.at - t) < 0.3) {  // the speed changed: the sentence continues where it was
    const s = state.segments.find((x) => x.id === back.id);
    if (s && ready(s) && back.offset < s.dub.dur - 0.15) return playDub(s, back.offset, back.rate);
  }
  const next = nextDub(state.segments, t, player.ended, ready);
  if (next) playDub(next.seg, next.offset, next.rate);
}, 80);

function setMode(dub) {
  dub = dub && state.translates;
  state.dubMode = dub;
  renderLangPick();
  if (state.audio) state.audio.orig.gain.setTargetAtTime(origLevel(), state.audio.ctx.currentTime, 0.05);
  bgSync();
  if (!dub) stopDub();
}
// language of the open video. If it is only transcribed: the original is heard, with a single
// caption (in its language) and one column
function applyLang(lang, translates) {
  state.lang = lang || "";
  state.translates = translates ?? translatesV({ lang });
  const code = state.lang ? state.lang.toUpperCase() : t("Original");
  $("#pane-en .tag").textContent = state.lang ? t("{code} · original", { code }) : t("Original");
  document.body.classList.toggle("native", !state.translates);
  setMode(state.translates && prefs.audio !== "original");
  // split would show the same video twice: always enlarged (without changing the preference)
  setLayout(!state.translates || prefs.layout !== "split", false);
}
// the language that is heard: the original or any of the target ones. One the video isn't in yet can still be
// chosen (it becomes "Translate to") and is processed right there: translation and voice arrive while watching
const PICK_LANGS = ["es", "en", "pt"];
const capLang = (code) => { const n = langName(code); return n.charAt(0).toUpperCase() + n.slice(1); };
function renderLangPick() {
  const name = $("#c-lang-name");
  if (!name) return;
  name.textContent = state.dubMode ? capLang(TARGET) : (state.lang ? capLang(state.lang) : t("Original"));
}
function openLangPick() {
  const menu = $("#c-lang-menu"), btn = $("#c-lang-btn");
  // in the same bar, side by side: the one not there yet is shown faint and says so on mouse hover
  const item = (label, note, on, act) => el("button", { type: "button", role: "option", class: (on ? "on" : "") + (note && note !== t("Original") ? " later" : ""),
    "aria-selected": String(on), title: note || null, on: { click: () => { closeLangPick(); act(); } } }, label,
    // the one still to be processed carries its mark: that way it is known before choosing it
    note && note !== t("Original") ? el("span", { class: "c-lang-todo", "aria-hidden": "true" }, icon("reload")) : null);
  const items = [item(state.lang ? capLang(state.lang) : t("Original"), t("Original"), !state.dubMode, () => setMode(false))];
  for (const code of PICK_LANGS) {
    if (code === state.lang) continue;
    const current = code === TARGET && state.translates;
    items.push(item(capLang(code), current ? "" : t("Prepared when you pick it"), current && state.dubMode, () => {
      if (current) { setMode(true); return; }
      // another language: the server reopens the video in it and whatever is missing gets translated and dubbed (case "target")
      setPref("target_lang", code);
      toast(t("Preparing the video in {lang}", { lang: langName(code) }), "ok");
    }));
  }
  menu.replaceChildren(...items);
  menu.hidden = false;
  btn.setAttribute("aria-expanded", "true");
}
function closeLangPick() {
  $("#c-lang-menu").hidden = true;
  $("#c-lang-btn").setAttribute("aria-expanded", "false");
}
$("#c-lang-btn").addEventListener("click", () => ($("#c-lang-menu").hidden ? openLangPick() : closeLangPick()));
document.addEventListener("pointerdown", (e) => { if (!$("#c-lang-menu").hidden && !$("#c-lang").contains(e.target)) closeLangPick(); }, true);
$("#c-lang-menu").addEventListener("keydown", (e) => { if (e.key === "Escape") { e.stopPropagation(); closeLangPick(); $("#c-lang-btn").focus(); } });
setMode(state.dubMode);
