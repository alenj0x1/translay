"use strict";

const $ = (s) => document.querySelector(s);
const vEn = $("#v-en");
const vEs = $("#v-es");
const SR = 16000;

const state = {
  ws: null,
  ready: false,
  videoId: null,
  videoName: "",
  segments: [],        // [{id,start,end,text,translation}] sorted by start
  covered: [],         // [[a,b]] ranges already processed
  live: { committed: "", tentative: "" },
  lastSeg: null,       // last sentence received live
  lastSegAt: 0,
  sending: false,
  audio: null,         // {ctx, node, orig, dub}
  userScrollAt: 0,
  dubMode: true,       // listen in Spanish (dubbed voice) or the original
  lang: "en",          // language spoken in the open video ("" while it is being detected)
  translates: true,    // it is translated and dubbed; otherwise it is only transcribed (in its language, no voice)
  ahead: false,        // audio of the file processed ahead of playback
  downloads: {},       // YouTube downloads in progress: id → {title, stage, pct}
  comments: {},        // sentence id → [{id, text, created, updated}]
  people: { names: {}, voices: {}, refs: {} },  // "People": name, chosen voice and reference voice
  editing: null,       // comment being edited: {seg, id (null = new), draft}
};

// preferences saved on the server (vt/prefs.py); default values until they arrive
let prefs = { theme_mode: "system", layout: "expanded", audio: "es", duck: "low", sub_es: true, sub_orig: true, ready_chip: "auto",
  autoplay: true, autoplay_next: true };
let prefsAltSections = {};
let prefsGroups = [];  // blocks of the Settings start page (vt/prefs.py › SECTION_GROUPS)
let prefsSchema = [];
let prefsSections = [];
let prefsVaultKeys = [];  // the per-library ones (vt/vaults.py)

/* ------------------------------------------------------------ connection */
function connect() {
  // /b/<library>: the page opens that library (and it is all a guest sees)
  const libPath = (location.pathname.match(/^\/b\/([a-z0-9-]+)/) || [])[1];
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws${libPath ? `?lib=${libPath}` : ""}`);
  ws.binaryType = "arraybuffer";
  setStatus("busy", t("connecting"));
  ws.onmessage = (e) => onMessage(JSON.parse(e.data));
  ws.onclose = () => {
    state.ready = false;
    setStatus("off", t("offline"));
    setTimeout(connect, 1000);
  };
  state.ws = ws;
}

// Edits show up instantly: each message type can have its own local change
// (OPTIMISTIC[type], in library.js and vaults.js); the server's reply then confirms it.
const OPTIMISTIC = {};
// YouTube or a shared link (Dropbox): the server downloads it
const isRemote = (v) => v?.source === "youtube" || v?.source === "link";
// is a Spanish voice expected? (a video that is only transcribed has no voice)
const wantsVoice = () => !!state.voice && state.voice !== "none" && state.translates;
// languages the server recognizes (vt/langs.py): their codes arrive with "ready"; the name, langName (i18n.js)
let LANGS = { en: 1, pt: 1, it: 1, ja: 1, ko: 1, es: 1 };
// Settings › Usage: "Transcribe and summarize" removes everything about translation and voice
const transcribeMode = () => prefs.app_mode === "transcribe";
function applyAppMode() {
  document.body.classList.toggle("app-transcribe", transcribeMode());
  if (typeof syncImportTask === "function") syncImportTask();
  // export: without translation, the text is what is checked by default
  const kinds = document.querySelectorAll("#export-form input[name=kind]");
  if (transcribeMode()) for (const k of kinds) if (k.value.startsWith("es_") || ["srt_es", "txt_es", "txt"].includes(k.value)) k.checked = false;
  if (transcribeMode() && ![...kinds].some((k) => k.checked)) { const t = [...kinds].find((k) => k.value === "txt_orig"); if (t) t.checked = true; }
}
// is this library video translated and dubbed? (like Transcript.translates in vt/store.py)
function translatesV(v) {
  if (transcribeMode()) return false;
  const l = v?.lang || "en";
  const tg = targetLang();
  return (v?.mode || (l === tg ? "transcribe" : "translate")) === "translate" && l !== tg && l in LANGS;
}

function send(obj) {
  // without permission it isn't requested (access.js › mayRequest); the interface trying is its own bug and gets logged
  if (typeof mayRequest === "function" && !mayRequest(obj)) return clientError("permission", `${obj.type} not allowed`);
  try { OPTIMISTIC[obj.type]?.(obj); } catch (e) { console.error(e); }
  if (state.ws && state.ws.readyState === WebSocket.OPEN) state.ws.send(JSON.stringify(obj));
}

// Interface errors to the server log (vt/diag.py › app.log): uncaught JavaScript, rejected
// promises and actions attempted without permission. Each one once; the e2e tests fail if one appears.
const clientErrors = new Set();
function clientError(kind, message) {
  const key = `${kind}|${message}`;
  if (clientErrors.has(key) || clientErrors.size > 50) return;
  clientErrors.add(key);
  console.warn(`[${kind}] ${message}`);
  if (state.ws?.readyState === WebSocket.OPEN) state.ws.send(JSON.stringify({ type: "client_error", kind, message: String(message).slice(0, 400) }));
}
window.addEventListener("error", (e) => {
  if (e.message) clientError("js", `${e.message} @ ${(e.filename || "").split("/").pop().split("?")[0]}:${e.lineno}`);
});
window.addEventListener("unhandledrejection", (e) => clientError("promise", e.reason?.message || String(e.reason)));

function onMessage(m) {
  switch (m.type) {
    case "ready":
      state.ready = true;
      state.models = `${m.device} · ${m.model}${m.translator !== "none" ? " · " + m.translator : ""}`;
      renderPower();
      state.voice = m.voice;
      if (m.langs) LANGS = m.langs;
      state.summaryRec = m.summary?.recommended || "";  // summary model that fits on this computer
      // on reconnect, the tab stays in its library (the reply brings everything: list, prefs, videos)
      if (typeof vaults !== "undefined" && vaults.current) send({ type: "vault_open", id: vaults.current });
      if (state.videoId) send({ type: "open", id: state.videoId, name: state.videoName });
      // the new session doesn't know what is being watched: the queue gives it priority again
      if (state.videoId && state.serverSide && canImport() && (currentView() === "player" || lib.mini)) send({ type: "watch", video: state.videoId, t: vEn.currentTime || 0 });
      send({ type: "library" });
      send({ type: "glossary_get" });
      if (typeof capBackupAgain === "function") capBackupAgain();  // the recording in progress carries on with its backup
      break;
    case "library":
      libraryUpdate(m);
      break;
    case "queue":
      queueUpdate(m);
      break;
    case "power":
      state.power = m.state;
      renderPower();
      break;
    case "search_results":
      searchResults(m);
      break;
    case "glossary":
      glossaryUpdate(m.entries);
      break;
    case "vaults":
      vaultsUpdate(m);
      break;
    case "auth":
      authUpdate(m);
      break;
    case "admin":
      adminUpdate(m);
      break;
    case "admin_key":
      keyCreated(m);
      break;
    case "webhooks_log":
      hooksLog(m);
      break;
    case "takes":  // sentence editor: a sentence's takes (segedit.js)
      segEditTakes(m);
      break;
    case "diag_report":  // Settings › Performance › "Save report" (prefs.js)
      diagReportDone(m);
      break;
    case "repaired":  // files damaged by a power outage that were repaired at startup (vt/jsonio.py)
      toast(m.items.map((x) => x.kind === "auth"
        ? t("The access file was damaged. Everything was locked for safety: set the owner password again and create the API keys again.")
        : x.kind === "vault_access"
          ? t("The file of the library “{name}” was damaged and was recovered from its copy. For safety, its access went back to private: choose it again in Settings › Access & API.", { name: x.vault })
        : x.kind === "library" && x.how === "broken"
          ? t("The library “{name}” was damaged and was rebuilt with the {n} videos in its folder. Its collections could not be recovered.", { name: x.vault, n: x.videos })
          : x.how === "bak" ? t("{file} was damaged and was recovered from its copy.", { file: x.name })
            : t("{file} was damaged and was reset. The damaged copy was kept next to it.", { file: x.name })).join(" "), "warn");
      break;
    case "denied":
      toast(t("You don't have permission for this action in this library"), "warn");
      break;
    case "rec_backup":  // backup sound of the recording (capture.js, vt/sysaudio.py)
      capBackupState(m);
      break;
    case "rec_mute":  // "Mute other apps when recording a window" (capture.js)
      if (m.error === "no_window") toast(t("The window wasn't recognized. The other apps keep their sound."), "warn");
      else if (m.muted) toast(t("The other apps stay muted until you finish recording"), "ok");
      break;
    case "vault_folder":
      vaultFolder(m);
      break;
    case "edit_lost":  // the correction wasn't saved: the sentence was redone in the meantime (vt/session_edit.py)
      toast(m.error, "warn");
      break;
    case "vault_error":
      toast(m.error, "warn");
      storageError();  // web/js/storage.js
      break;
    case "vault_moved": {
      const movedMsg = m.moved === 1 ? t("1 video moved to “{to}”.", { to: m.to }) : t("{n} videos moved to “{to}”.", { n: m.moved, to: m.to });
      toast(m.moved ? movedMsg + (m.skipped ? " " + t("{n} are still downloading or processing. Move them when they finish.", { n: m.skipped }) : "")
        : t("The videos are still downloading or processing. Move them when they finish."), m.moved ? "ok" : "warn");
      break;
    }
    case "lib_meta":
      libMeta(m);
      break;
    case "video_fetch":
      toast(m.count ? (m.count === 1 ? t("Full video added to the download queue, without translating again.")
        : t("{n} full videos added to the download queue, without translating again.", { n: m.count }))
        : t("They already have the full video"), m.count ? "ok" : "warn");
      break;
    case "retranscribing":  // "Transcribe again" (web/js/contextmenu.js)
      toast(m.ok ? t("The video is being transcribed again in the queue.")
        : t("Its audio is no longer on this computer. Download the video and try again."), m.ok ? "ok" : "warn");
      break;
    case "final_queued":  // "Improve dubbing" (web/js/library.js)
      finalQueued(m);
      break;
    case "final_state":
      finalState(m);
      break;
    case "people_saved":
      if (m.vault === state.videoVault) { state.peopleSaved = m.items; renderPeople(); }
      break;
    case "glossary_applied":
      if (m.segments) toast(t("Glossary applied: {phrases} in {videos} were translated again; their voice is being redone in the queue.", {
        phrases: m.segments === 1 ? t("1 phrase") : t("{n} phrases", { n: m.segments }),
        videos: m.videos === 1 ? t("1 video") : t("{n} videos", { n: m.videos }) }), "ok");
      break;
    case "people":
      state.people.names = m.speaker_names || {};
      state.people.voices = m.voice_map || {};
      if (m.voice_refs) state.people.refs = m.voice_refs;  // the final pass chose the voices again
      renderTranscript();
      renderPeople();
      if (m.redub) toast(m.redub === 1 ? t("The voice of 1 phrase is being redone in the queue.") : t("The voice of {n} phrases is being redone in the queue.", { n: m.redub }), "ok");
      break;
    case "comments":
      if (m.video !== state.videoId) break;
      state.comments = m.comments;
      renderTranscript();
      renderTimeline();
      break;
    case "deleted":
      if (m.videos.includes(state.videoId)) closeVideo();
      break;
    case "perf": perfUpdate(m); break;              // web/js/perf.js
    case "perf_plan": perfPlan(m); break;
    case "restarting": restarting(m); break;
    case "trashed": trashed(m); break;              // web/js/trash.js
    case "trash": trashUpdate(m); break;
    case "storage": storageUpdate(m); break;         // web/js/storage.js
    case "storage_freed": storageFreed(m); break;
    case "trash_restored": trashRestored(m); break;
    case "yt_blocked":
      if (canConnectYouTube(m.account) && m.session !== "account")
        toast(t("YouTube asked to verify you're not a bot. Downloads are paused for 20 min."), "warn",
          { label: t("Connect YouTube"), onClick: () => connectYouTube() });
      else toast(m.account?.expired ? t("Your YouTube session expired. Downloads are paused for 20 min.") : m.error, "warn",
        m.account?.expired && canConnectYouTube(m.account) ? { label: t("Reconnect"), onClick: () => connectYouTube() } : null);
      break;
    case "yt_need_account":
      if (canConnectYouTube(m.account))
        toast(t("A video is age-restricted. Connect your YouTube account."), "warn",
          { label: t("Connect YouTube"), onClick: () => connectYouTube() });
      break;
    case "library_changed":
      send({ type: "library" });
      send({ type: "glossary_get" });
      break;
    case "batch_added": {
      if (m.errors?.length) toast(cap(m.errors[0]) + ".", "warn");
      if (lib.pendingImport && m.ids) {  // with Dropbox links: the server assigns the ids
        afterImport(m.ids.filter((id) => id !== state.videoId), lib.pendingImport);
        lib.pendingImport = null;
      }
      if (m.videos && !m.quiet) toast(m.videos === 1 ? t("1 video added to the queue.") : t("{n} videos added to the queue.", { n: m.videos }), "ok");
      // a video lives in a single library: those already in another one aren't duplicated
      const away = Object.entries(m.elsewhere || {});
      if (away.length) toast(away.map(([n, k]) => k === 1 ? t("1 was already in “{n}”", { n }) : t("{k} were already in “{n}”", { k, n })).join(" · ")
        + ". " + t("You can move them from that library."), "warn");
      break;
    }
    case "playlist_added":
      setStatus(...baseStatus);
      $("#yt-url").value = ""; updateImportBtn();
      playlistAdded(m);
      break;
    case "exports":
      exportsUpdate(m);
      break;
    case "export_folder":
      exportFolderPicked(m);
      break;
    case "export_started":
      exportStarted(m.job);
      break;
    case "yt_queued":
      setStatus(...baseStatus);
      $("#yt-url").value = ""; updateImportBtn();
      break;
    case "transcript":
      if (m.id !== state.videoId) return;
      state.segments = m.segments;
      state.covered = m.covered;
      state.comments = m.comments || {};
      state.people = { names: m.speaker_names || {}, voices: m.voice_map || {}, refs: m.voice_refs || {} };
      state.prefix = m.prefix || "";      // files of its library (/v/<id>/…; Main without prefix)
      applyLang(m.lang, m.translates);
      state.videoVault = m.vault;
      send({ type: "people_get", vault: m.vault });
      state.editing = null;
      state.segEdit = null;  // the sentence editor belongs to one video: another video closes it
      // voices are downloaded as they get close (every 80 ms the next 15 s are preloaded):
      // downloading them all on open filled up the connections and the video was slow to load
      renderTranscript();
      renderTimeline();
      summaryFromTranscript(m);
      screenTextLoad(m.screen_text);   // web/js/screentext.js
      break;
    case "screen_text":
      screenTextAdd(m);
      break;
    case "agent_power":
    case "agent_chat":
    case "agent_state":
    case "agent_delta":
    case "agent_done":
    case "agent_error":
    case "agent_dictated":
      agentEvent(m);   // web/js/agentui.js
      break;
    case "agent_models":  // Settings › Agent › Model: which ones are compatible with this computer
      state.agentModels = m;
      if (currentView() === "prefs" && lib.prefSec === "agent") renderPrefs();
      break;
    case "video_description": {  // the short description arrived (vt/agentsvc.py)
      const v = lib.videos[m.video];
      if (v) v.description = m.text;
      if (m.video === state.videoId) renderVideoDesc();
      break;
    }
    case "agent_model_dl": {  // an agent model downloading from Settings
      const x = state.agentModels?.models.find((y) => y.key === m.key);
      if (x) {
        x.downloading = m.state === "downloading" ? m.pct : null;
        if (m.state === "done") x.downloaded = true;
      }
      if (m.state === "error") toast(m.error);
      if (currentView() === "prefs" && lib.prefSec === "agent") renderPrefs();
      break;
    }
    case "agent_context":
      if (m.video === state.agentCopy) {
        state.agentCopy = null;
        copyText(m.text, t("Video context copied for your agent, with timestamps and on-screen text"));
      }
      break;
    case "summary":
    case "summary_state":
      summaryUpdate(m);
      break;
    case "segment": {
      const gone = new Set([...m.removed, m.segment.id]);
      state.segments = state.segments.filter((s) => !gone.has(s.id));
      state.segments.push(m.segment);
      state.segments.sort((a, b) => a.start - b.start);
      state.lastSeg = m.segment;
      state.lastSegAt = performance.now();
      renderTranscript();
      renderTimeline();
      break;
    }
    case "partial":
      state.live = m;
      break;
    case "update":  // new version on GitHub (web/js/desktop.js)
      if (DESKTOP) onUpdateInfo(m);
      break;
    case "lang":  // detected (or changed) language of the open video
      if (lib.videos[state.videoId]) Object.assign(lib.videos[state.videoId], { lang: m.lang, mode: m.mode });
      if (m.reset) {  // it was a different language: what was recognized was erased and is redone
        state.segments = [];
        state.covered = [];
        state.comments = {};
        renderTranscript();
        renderTimeline();
      }
      applyLang(m.lang, m.translates);
      renderTranscript();
      break;
    case "translations": {
      const byId = new Map(m.items.map((x) => [x.id, x]));
      for (const s of state.segments) {
        const x = byId.get(s.id);
        if (!x) continue;
        s.translation = x.translation;
        if (x.fit) s.fit = x.fit;           // shortened to fit in its time (vt/fit.py)
        else delete s.fit;                  // different translation: the previous adjustment no longer applies
      }
      renderTranscript();
      renderTimeline();
      break;
    }
    case "dub": {
      const seg = state.segments.find((s) => s.id === m.id);
      if (!seg) break;
      seg.dub = { url: m.url, dur: m.dur };
      if (m.speaker !== undefined) seg.speaker = m.speaker;
      const near = seg.end > vEn.currentTime - 1 && seg.start < vEn.currentTime + 20;
      (m.live || near ? loadDub(seg) : Promise.resolve()).then(() => {
        if (m.live && state.sending) liveEnqueue(seg);
      });
      renderTranscript();
      break;
    }
    case "speaker": {
      const seg = state.segments.find((s) => s.id === m.id);
      if (seg) { seg.speaker = m.speaker; renderTranscript(); renderPeople(); }
      break;
    }
    case "prefs":
      applyPrefs(m);
      break;
    case "target":
      // another target language: the open video comes back with that language's translation and voice (what is missing gets done)
      if (state.videoId) send({ type: "open", id: state.videoId, name: state.videoName });
      send({ type: "library" });
      break;
    case "cookies":
      renderCookies(m);
      break;
    case "yt_progress":
      state.downloads[m.id] = m;
      setStatus("busy", downloadText(m), false);
      if (typeof renderQueuePanel === "function") { renderQueuePanel(); refreshCards(); }
      break;
    case "yt_ready":
      delete state.downloads[m.id];
      if (typeof renderQueuePanel === "function") renderQueuePanel();
      setStatus(...baseStatus);
      $("#yt-url").value = ""; updateImportBtn();
      loadVideo(m.video, "yt_" + m.id, m.title, m.audio);
      break;
    case "yt_error":
      state.downloads = {};
      if (typeof renderQueuePanel === "function") renderQueuePanel();
      setStatus(...baseStatus);
      toast(m.error);
      break;
    case "covered":
      state.covered = m.ranges;
      renderTimeline();
      if (gapSig(transcriptGaps()) !== state.gapSig) renderTranscript();  // a gap was filled or split
      break;
    case "stats":
      if (feeder.ack) feeder.ack();
      state.metrics = t("inference {ms} ms · buffer {s} s", { ms: m.infer_ms, s: m.buffer_s.toFixed(1) });
      break;
  }
  renderCaptions();
}

let baseStatus = ["off", t("offline")];
i18nTrack(baseStatus);  // when the language changes, its texts change too (i18n.js)
// The header status only shows without a connection or with something specific (looking for a video, reading a
// playlist): the status of background work and model standby goes in the Queue (data-base)
function setStatus(kind, text, base = true) {
  if (base) baseStatus = [kind, text];
  const el = $("#status");
  el.dataset.state = kind;
  el.dataset.base = base ? "1" : "0";
  el.querySelector("span").textContent = cap(text);
}

/* ------------------------------------------------------------ video loading */
async function fingerprint(file) {
  // content fingerprint: size + first and last MB (stable even if renamed)
  const MB = 1 << 20;
  const parts = [new TextEncoder().encode(String(file.size)),
    await file.slice(0, MB).arrayBuffer(),
    await file.slice(Math.max(0, file.size - MB)).arrayBuffer()];
  return sha256(new Blob(parts));
}

async function sha256(data) {
  const buf = data instanceof Blob ? await data.arrayBuffer() : new TextEncoder().encode(data);
  // crypto.subtle only exists with https or on this computer; from another computer on the network (http) it is computed here
  const h = window.crypto?.subtle ? await crypto.subtle.digest("SHA-256", buf) : sha256js(new Uint8Array(buf));
  return [...new Uint8Array(h)].map((b) => b.toString(16).padStart(2, "0")).join("").slice(0, 32);
}

function sha256js(bytes) {
  const K = [0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2];
  const H = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
  const n = bytes.length, total = Math.ceil((n + 9) / 64) * 64;
  const m = new Uint8Array(total);
  m.set(bytes);
  m[n] = 0x80;
  const dv = new DataView(m.buffer);
  dv.setUint32(total - 8, Math.floor(n / 0x20000000));
  dv.setUint32(total - 4, (n << 3) >>> 0);
  const w = new Uint32Array(64);
  const rot = (x, r) => (x >>> r) | (x << (32 - r));
  for (let o = 0; o < total; o += 64) {
    for (let i = 0; i < 16; i++) w[i] = dv.getUint32(o + i * 4);
    for (let i = 16; i < 64; i++) {
      const s0 = rot(w[i - 15], 7) ^ rot(w[i - 15], 18) ^ (w[i - 15] >>> 3);
      const s1 = rot(w[i - 2], 17) ^ rot(w[i - 2], 19) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    let [a, b, c, d, e, f, g, h] = H;
    for (let i = 0; i < 64; i++) {
      const t1 = (h + (rot(e, 6) ^ rot(e, 11) ^ rot(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i]) >>> 0;
      const t2 = ((rot(a, 2) ^ rot(a, 13) ^ rot(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
      h = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    [a, b, c, d, e, f, g, h].forEach((x, i) => { H[i] = (H[i] + x) >>> 0; });
  }
  const out = new DataView(new ArrayBuffer(32));
  H.forEach((x, i) => out.setUint32(i * 4, x));
  return out.buffer;
}

function loadVideo(src, id, name, audioSrc, opts = {}) {
  if (state.videoId) send({ type: "stop" });
  state.videoId = id;
  state.videoName = name;
  if (typeof screenTextLoad === "function") screenTextLoad(null);  // nothing from the previous video stays on top
  state.segments = [];
  state.covered = [];
  state.live = { committed: "", tentative: "" };
  state.lastSeg = null;
  state.sending = false;
  vEn.src = src;
  vEs.src = src;
  // audio-only download: its thumbnail is shown instead of the video
  const lv = typeof lib !== "undefined" ? lib.videos[id] : null;
  vEn.poster = vEs.poster = lv?.audio_only ? lv.thumb || "" : "";
  stopDub();
  dubBuf.clear();
  // videos saved on the server (YouTube or a copy in the library): the server's queue
  // processes them from the playback point. Newly opened files
  // (still without a copy): the browser sends their audio ahead.
  const rel = src.replace(location.origin, "");
  state.serverSide = !!audioSrc || /^\/media\/(yt|lib)\//.test(rel);
  if (state.serverSide) {
    feeder.run++;
    feeder.pcm = null;
    state.ahead = true;
  } else {
    prepareAhead(src);
  }
  readiness.hist = [];
  readiness.need = null;
  readiness.ok = false;
  applyLang(lib.videos[id]?.lang, translatesV(lib.videos[id]));  // confirmed when its transcript arrives
  libOnOpen({ id, name, ...opts });
  setView("player");
  $("#file-name").textContent = name;
  $("#file-name").title = name;
  renderVideoDesc();
  document.title = `${name} · Translay`;
  renderTranscript();
  renderTimeline();
  renderCaptions();
  send({ type: "open", id, name });
  // prioritizing in the queue is for whoever can import: the server denies it to a view-only guest
  if (state.serverSide && canImport()) send({ type: "watch", video: id, t: opts.position || 0 });
  // Settings → Video: starts by itself, as soon as it is ready to play without stops
  state.forcePlay = false;
  state.autoWait = prefs.autoplay !== false;
}

// one or several files: the first one is opened; the rest go to "Next"
// (they are copied to the library and the queue processes them in the meantime)
async function openFiles(files) {
  // a .csv brings YouTube links: they are reviewed in the several-links dialog
  for (const f of files.filter(isCsv)) importCsvFile(f);
  files = files.filter((x) => /^(video|audio)\//.test(x.type));
  if (!files.length) return;
  const ids = [];
  for (const f of files) ids.push(await fingerprint(f));
  const mode = importMode();
  if (mode !== "open") {  // to the queue (and while watching a video, without interrupting it)
    files.forEach((f, i) => importLocal(f, ids[i]));
    if (mode === "next") addedWhileWatching(ids);
    else toast(ids.length === 1 ? t("Imported and added to the queue") : t("{n} files imported to the queue", { n: ids.length }), "ok");
    return;
  }
  if (files.length > 1) {
    setContext({ name: t("Open files"), items: ids, auto: true });
    files.slice(1).forEach((f, i) => importLocal(f, ids[i + 1]));
  }
  loadVideo(URL.createObjectURL(files[0]), ids[0], files[0].name, null, { file: files[0], keepContext: files.length > 1 });
}
$("#file").addEventListener("change", (e) => { openFiles([...e.target.files]); e.target.value = ""; });

// drag and drop files: the whole window accepts them and says so while they are over it
let dragDepth = 0;
const dragFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
window.addEventListener("dragenter", (e) => { if (dragFiles(e) && can("import")) { dragDepth++; $("#drop-zone").hidden = false; } });
window.addEventListener("dragleave", (e) => { if (dragFiles(e) && --dragDepth <= 0) { dragDepth = 0; $("#drop-zone").hidden = true; } });
window.addEventListener("dragover", (e) => e.preventDefault());
window.addEventListener("drop", (e) => {
  e.preventDefault();
  dragDepth = 0;
  $("#drop-zone").hidden = true;
  openFiles([...e.dataTransfer.files]);
});

// YouTube or Dropbox: the server downloads the video
function openYouTube(url) {
  if (classify(url)?.link) { importVideos([url]); return true; }
  if (!/(youtube\.com|youtu\.be)\//.test(url) && !/^[\w-]{11}$/.test(url)) return false;
  const list = (url.match(/[?&]list=([\w-]{10,})/) || [])[1];
  const isList = list && !/^(RD|UL)/.test(list);  // automatic mixes are not playlists
  const hasVideo = /(?:v=|youtu\.be\/|shorts\/)[\w-]{11}/.test(url);
  if (isList && hasVideo && currentView() === "player") { openVideoLink(url); return true; }
  if (isList && hasVideo) {
    // link to a video inside a playlist: choose
    const dlg = $("#pl-dlg");
    dlg.returnValue = "";
    dlg.onclose = () => {
      if (dlg.returnValue === "playlist") addPlaylist(url);
      else if (dlg.returnValue === "video") openVideoLink(url);
    };
    dlg.showModal();
    return true;
  }
  if (isList) addPlaylist(url);
  else openVideoLink(url);
  return true;
}
// watching a video and the preference is not "Open": what's new doesn't leave the video
function watchingKeep() {
  return currentView() === "player" && !!state.videoId && prefs.add_while_watching !== "open";
}

// Everything imported goes straight to the server's queue (it survives reloading the page).
// Outside the player it is only processed; while watching a video, according to Settings → Video.
function importMode() {
  return currentView() === "player" && state.videoId ? prefs.add_while_watching || "next" : "background";
}
function importVideos(urls) {
  const mode = importMode();
  const found = urls.map((u) => classify(u)).filter((c) => c?.kind === "video");
  const ids = [...new Set(found.filter((c) => !c.link).map((c) => "yt_" + c.key))].filter((id) => id !== state.videoId);
  if (found.some((c) => c.link)) lib.pendingImport = mode;  // continues when the server replies (batch_added)
  send({ type: "yt_batch", urls, coll: $("#multi-coll").value || "", quiet: true, front: mode === "open", ...takeImportOpts() });
  $("#yt-url").value = ""; updateImportBtn();
  if (!lib.pendingImport) afterImport(ids, mode);
}
function afterImport(ids, mode) {
  if (!ids.length) return;
  if (mode === "open") {
    lib.openWhenReady = ids[0];  // opens as soon as it finishes downloading
    toast(t("It will open when the download finishes"), "ok");
  } else if (mode === "next") {
    addedWhileWatching(ids);
  } else {
    const only = prefs.import_mode === "download";
    const tr = transcribeMode();
    const n = ids.length;
    toast(n === 1 ? (only ? (tr ? t("Imported. It will download without transcribing") : t("Imported. It will download without translating")) : t("Imported and added to the queue"))
      : only ? (tr ? t("{n} videos imported: they download without transcribing.", { n }) : t("{n} videos imported: they download without translating.", { n }))
      : t("{n} videos imported to the queue.", { n }), "ok");
    // imported from a collection or category: it stays there
    if (currentView() === "library" && !$("#multi-coll").value) { lib.sel = "home"; renderLibrary(); }
  }
}

// what is added enters the queue; "play next" also goes right after the current one in Next
function addedWhileWatching(ids) {
  if (prefs.add_while_watching === "next") {
    const items = contextItems().filter((id) => !ids.includes(id));
    const base = items.includes(state.videoId) ? items : [state.videoId];
    const at = base.indexOf(state.videoId) + 1;
    setContext({ name: lib.ctx?.name || t("Up next"), items: [...base.slice(0, at), ...ids, ...base.slice(at)], auto: true });
    lib.showUpNext = true;  // the tab opens as soon as the new video arrives in the library
    renderUpNext();
    toast(ids.length === 1 ? t("It will play next.") : t("{n} videos up next.", { n: ids.length }), "ok");
  } else {
    toast(ids.length === 1 ? t("Added to the queue. It will be processed in the background") : t("{n} videos added to the queue.@@short", { n: ids.length }), "ok");
  }
}

function openVideoLink(url) {
  if (classify(url)?.kind === "video") return importVideos([url]);
  $("#file-name").textContent = "";
  $("#file-desc").hidden = true;
  $("#file-desc").textContent = "";
  setStatus("busy", t("looking for the video"), false);
  send({ type: "youtube", url });
}
function addPlaylist(url) {
  setStatus("busy", t("reading the playlist"), false);
  send({ type: "playlist", url, ...takeImportOpts() });
}
// Translate and dub, or only transcribe what gets added: chosen in the panel or on the empty home page and
// remembered in this browser. In "Transcribe and summarize" (Settings › Usage) there is no choice: everything is transcribed.
let importTask = "";
try { importTask = localStorage.getItem("translay.import-task") || ""; } catch { /* no storage */ }
function takeImportOpts() { return { lang: "auto", mode: transcribeMode() ? "transcribe" : importTask }; }
function importTaskSegs() {
  if (transcribeMode()) return null;
  const seg = (value, ic, text) => el("button", { type: "button", class: "seg" + (importTask === value ? " on" : ""), "data-task": value,
    on: { click: (e) => {
      e.stopPropagation();
      importTask = value;
      try { localStorage.setItem("translay.import-task", value); } catch { /* no storage */ }
      for (const b of document.querySelectorAll(".import-segs > .seg")) b.classList.toggle("on", b.dataset.task === value);
      if (typeof swapWelcomeTitle === "function") swapWelcomeTitle();
    } } }, icon(ic), text);
  return el("div", { class: "segs import-segs" }, seg("", "spark", t("Translate and dub")), seg("transcribe", "comment", t("Transcribe only")));
}
function syncImportTask() { const box = $("#import-task"); box.replaceChildren(...[importTaskSegs()].filter(Boolean)); box.hidden = transcribeMode(); }
syncImportTask();

// a link (or several) from the panel, the home page or pasted: true if it was added
function addFromText(text) {
  if (!text) { toast(t("Paste a YouTube or Dropbox link"), "warn"); return false; }
  if (ytLinks(text).length > 1) { openMulti(text); return true; }
  if (!ytLinks(text).length && !/^[\w-]{11}$/.test(text)) {
    toast(t("That link isn't from YouTube or Dropbox. Copy the video link and paste it here."), "warn");
    return false;
  }
  if (/dropbox\.com\//i.test(text) && !classify(text)) {
    toast(t("The Dropbox link isn't a video. Open the video in Dropbox and copy its link."), "warn");
    return false;
  }
  return openYouTube(text);
}
$("#yt").addEventListener("submit", (e) => {
  e.preventDefault();
  e.stopPropagation();
  if (addFromText($("#yt-url").value.trim())) {
    $("#yt-url").value = "";
    $("#import-pop").hidden = true;
  }
});
function updateImportBtn() {}  // (before: "Add" disabled without a link; now it warns when tapped)
$("#yt").addEventListener("click", (e) => e.stopPropagation());

document.addEventListener("paste", (e) => {
  if (e.target.closest("textarea, dialog")) return;
  const text = e.clipboardData.getData("text").trim();
  if (ytLinks(text).length > 1) { e.preventDefault(); openMulti(text); return; }  // several: dialog to review them
  if (e.target.closest("input")) return;
  if (openYouTube(text)) e.preventDefault();
});

/* ------------------------------------------------------------ render */
function segmentAt(t) {
  let found = null;
  for (const s of state.segments) {
    if (s.start - 0.15 <= t && t <= s.end + 0.6) found = s;
    if (s.start > t) break;
  }
  return found;
}

// Captions of at most 2 lines: the text is split into blocks of ~capMax()
// characters (preferably cutting after punctuation).
const capMax = () => (window.innerWidth < 760 ? 50 : 88);

function chunks(text) {
  const CAP_MAX = capMax();
  const out = [];
  let cur = "";
  for (const w of text.split(/\s+/).filter(Boolean)) {
    if (cur && cur.length + 1 + w.length > CAP_MAX) {
      out.push(cur);
      cur = w;
    } else {
      cur = cur ? cur + " " + w : w;
    }
    if (cur.length > CAP_MAX * 0.55 && /[,.;:?!]$/.test(w)) {
      out.push(cur);
      cur = "";
    }
  }
  if (cur) out.push(cur);
  return out;
}

// replay: the block that corresponds to moment t within the sentence
function chunkAt(text, start, end, t) {
  const cs = chunks(text);
  if (cs.length < 2) return text;
  const total = cs.reduce((a, c) => a + c.length, 0);
  const f = (t - start) / Math.max(0.1, end - start);
  let acc = 0;
  for (const c of cs) {
    acc += c.length;
    if (f <= acc / total) return c;
  }
  return cs[cs.length - 1];
}

// live: the last block, separating confirmed / tentative
function liveTail(committed, tentative) {
  const c = committed.trim().replace(/\s+/g, " ");
  const full = [c, tentative.trim().replace(/\s+/g, " ")].filter(Boolean).join(" ");
  const cs = chunks(full);
  const last = cs.length ? cs[cs.length - 1] : "";
  const from = full.length - last.length;
  const cut = Math.max(0, c.length - from);
  return [last.slice(0, cut), last.slice(cut)];
}

// Do the original and the translation say the same? (a video in Spanish marked with another language: the
// "translation" repeats the text). Then only one is shown, not two identical lines.
const _words = (t) => new Set(String(t || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "")
  .split(/[^a-z0-9ñ]+/).filter((w) => w.length > 1));
function sameText(a, b) {
  const x = _words(a), y = _words(b);
  if (!x.size || !y.size) return false;
  let both = 0;
  for (const w of x) if (y.has(w)) both++;
  return both / Math.max(x.size, y.size) >= 0.6;
}

function renderCaptions() {
  const t = vEn.currentTime;
  const capEn = $("#cap-en");
  const capEs = $("#cap-es");
  let c = "", tt = "", es = "";
  const live = state.sending && (state.live.committed || state.live.tentative);
  if (live) {
    [c, tt] = liveTail(state.live.committed, state.live.tentative);
    const ces = chunks(state.live.es || "");
    es = ces.length ? ces[ces.length - 1] : "";
  } else {
    let seg = segmentAt(t);
    let at = t;
    if (!seg && state.sending && state.lastSeg && performance.now() - state.lastSegAt < 2500) {
      seg = state.lastSeg;
      at = seg.end;
    }
    if (seg) {
      c = chunkAt(seg.text, seg.start, seg.end, at);
      const shown = state.translates ? seg.translation : seg.text;  // transcribe only: in its language
      es = shown ? chunkAt(shown, seg.start, seg.end, at) : "";
    }
  }
  if (es && state.translates && sameText(`${c} ${tt}`, es)) c = tt = "";  // two identical lines: only one
  capEn.querySelector(".c").textContent = c;
  capEn.querySelector(".t").textContent = c && tt && !tt.startsWith(" ") ? " " + tt : tt;
  capEn.classList.toggle("hidden", !c && !tt);
  capEs.querySelector(".c").textContent = es;
  capEs.classList.toggle("hidden", !es);
  const wide = $("#cap-es-wide");
  wide.querySelector(".c").textContent = es;
  wide.classList.toggle("hidden", !es);
}

function fmt(t) {
  const s = Math.floor(t);
  const h = Math.floor(s / 3600);
  const mm = String(Math.floor(s / 60) % 60).padStart(h ? 2 : 1, "0");
  return (h ? h + ":" : "") + mm + ":" + String(s % 60).padStart(2, "0");
}

function renderTranscript() {
  const ol = $("#transcript");
  const frag = document.createDocumentFragment();
  // people numbered by order of appearance
  const speakers = new Map();
  for (const s of state.segments) {
    if (s.speaker != null && !speakers.has(s.speaker)) speakers.set(s.speaker, speakers.size + 1);
  }
  // stretches not yet transcribed, in their place among the sentences: that way a jump
  // forward doesn't look like an error (they are transcribed when played or when the queue gets there)
  const gaps = state.segments.length || state.covered.length ? transcriptGaps() : [];
  state.gapSig = gapSig(gaps);
  let g = 0;
  // what is written in the video (code, commands, links…), at its moment among the sentences (web/js/screentext.js)
  const els = state.elements || [];
  let k = 0;
  for (const s of state.segments) {
    while (g < gaps.length && gaps[g][0] <= s.start) frag.appendChild(gapItem(gaps[g++]));
    while (k < els.length && els[k].start <= s.start) frag.appendChild(elementItem(els[k++]));
    const li = document.createElement("li");
    li.dataset.start = s.start;
    li.dataset.id = s.id;
    const who = s.speaker != null && speakers.size > 1
      ? `<span class="spk ${whoClass(speakers.get(s.speaker))}">${escapeHtml(personName(s.speaker, speakers.get(s.speaker)))}</span>` : "";
    const time = `<time>${fmt(s.start)}${who}</time>`;
    const n = (state.comments[String(s.id)] || []).length;
    const time1 = time;
    li.innerHTML = `<div class="cell">${time1}<p></p></div><div class="cell">${time}<p></p></div>`;
    const [en, es] = li.querySelectorAll("p");
    en.textContent = s.text;
    const shown = state.translates ? s.translation : s.text;  // transcribe only: one column, in its language
    es.textContent = shown || "—";
    es.classList.toggle("pending", !shown);
    li.classList.toggle("same", !!(state.translates && shown && sameText(s.text, shown)));  // already in Spanish: one column
    const notes = state.comments[String(s.id)] || [];
    const editingHere = state.editing?.seg === s.id;
    li.classList.toggle("has-notes", notes.length > 0);
    // with comments: the button shows how many (always visible) and is used to add another
    li.append(n
      ? el("button", { type: "button", class: "cbtn has", title: n === 1 ? t("1 comment · add another") : t("{n} comments · add another", { n }) },
        icon("comment"), String(n))
      : el("button", { type: "button", class: "cbtn", title: t("Comment on this phrase"), "aria-label": t("Comment on this phrase") }, icon("plus")));
    if (notes.length || editingHere) li.append(renderNotes(s.id, notes));
    if (state.segEdit?.seg === s.id) li.append(segEditor(s));  // sentence editor (segedit.js)
    frag.appendChild(li);
  }
  while (g < gaps.length) frag.appendChild(gapItem(gaps[g++]));
  while (k < els.length) frag.appendChild(elementItem(els[k++]));
  const focused = document.activeElement?.closest?.(".ceditor") ? state.editing : null;
  const segFocused = !!document.activeElement?.closest?.(".seditor");
  ol.replaceChildren(frag);
  if (!state.segments.length) ol.append(emptyState("comment", t("No transcript yet"),
    t("The transcript appears here as the audio is recognized."), "li"));
  if (focused) {  // on redraw (a new sentence arrives) the box stays where it was
    const ta = ol.querySelector(".ceditor .area");
    ta?.focus();
    ta?.setSelectionRange(ta.value.length, ta.value.length);
  }
  if (segFocused) focusSegEdit(false);  // on redraw, the box stays where it was
  renderActive(true);
  if (typeof lib !== "undefined") updateSideTabs();  // "People" appears when there are people
}

/* ------------------------------------------------------------ standby */
// status in plain words; the technical detail shows on mouse hover
function renderPower() {
  if (!state.ready) return;
  const p = state.power || "idle";
  const q = typeof lib !== "undefined" ? lib.queue : null;
  const run = q?.jobs.find((j) => j.state === "processing");
  const dl = q?.jobs.find((j) => j.dl);
  if (run) setStatus("ok", t("processing · {pct} %", { pct: Math.round(run.dub * 100) }));
  else if (dl) setStatus("busy", dl.dl.speed ? t("downloading · {speed}/s", { speed: fmtBytes(dl.dl.speed) }) : t("downloading"));
  else if (p === "loading") setStatus("busy", t("loading models"));
  else if (p === "idle") setStatus("sleep", t("idle"));
  else setStatus("ok", t("ready"));
  $("#status").title = [state.models, state.metrics].filter(Boolean).join(" · ");
  if (typeof renderQueuePanel === "function" && lib.queue) renderQueuePanel();  // "preparing the models" in the Queue
}

// below the title: the video's short description (it appears with a fade when it arrives)
function renderVideoDesc() {
  const p = $("#file-desc");
  const text = lib.videos[state.videoId]?.description || "";
  if (p.textContent === text) return;
  p.textContent = text;
  p.title = text;
  p.hidden = !text;
  if (text) p.animate?.([{ opacity: 0 }, { opacity: 1 }], { duration: 300, easing: "ease-out" });
}

/* ------------------------------------------------------------ enlarged / split view */
function setLayout(wide, save = true) {
  document.body.classList.toggle("layout-wide", wide);
  setBtn($("#layout"), wide ? t("Split view") : t("Wide view"), wide ? "columns" : "expand");
  if (save) setPref("layout", wide ? "expanded" : "split");
  renderActive(true);
}
$("#layout").addEventListener("click", () => setLayout(!document.body.classList.contains("layout-wide")));

/* ------------------------------------------------------------ comments and people: instantly */
OPTIMISTIC.comment_add = (m) => {
  if (m.video !== state.videoId) return;
  const k = String(m.seg);
  (state.comments[k] ||= []).push({ id: "tmp-" + Date.now(), text: m.text, created: Date.now() / 1000 });
  renderTranscript();
  renderTimeline();
};
OPTIMISTIC.comment_edit = (m) => {
  const c = (state.comments[String(m.seg)] || []).find((x) => x.id === m.id);
  if (c && m.video === state.videoId) { c.text = m.text; c.updated = Date.now() / 1000; renderTranscript(); }
};
OPTIMISTIC.comment_delete = (m) => {
  const k = String(m.seg);
  if (m.video !== state.videoId || !state.comments[k]) return;
  state.comments[k] = state.comments[k].filter((x) => x.id !== m.id);
  renderTranscript();
  renderTimeline();
};
OPTIMISTIC.people_set = (m) => {
  if (m.video !== state.videoId) return;
  if (m.name != null) state.people.names[String(m.spk)] = m.name;
  if (m.voice != null) state.people.voices[String(m.spk)] = m.voice;
  renderTranscript();
};

/* ------------------------------------------- tabs: transcript / summary / next / people */
function setSideTab(tab) {
  for (const b of $("#side-tabs").querySelectorAll("button")) b.classList.toggle("on", b.dataset.tab === tab);
  $("#transcript").hidden = tab !== "transcript";
  $("#upnext").hidden = tab !== "upnext";
  $("#people").hidden = tab !== "people";
  $("#summary").hidden = tab !== "summary";
  if (tab === "transcript") renderActive(true);
  else if (tab === "people") renderPeople();
  else if (tab === "summary") { renderSummary(); agentOpen(); renderAgent(); $("#ag-input").focus({ preventScroll: true }); }
  else renderUpNext(true);
}

// the tab bar only appears if there is something besides the transcript
function updateSideTabs() {
  const up = $('#side-tabs [data-tab="upnext"]');
  const pe = $('#side-tabs [data-tab="people"]');
  const su = $('#side-tabs [data-tab="summary"]');
  const items = typeof contextItems === "function" ? contextItems().filter((id) => lib.videos[id]) : [];
  up.hidden = items.length < 2;
  pe.hidden = !state.segments.some((s) => s.speaker != null);
  su.hidden = !state.segments.length && !state.summary;
  if (typeof agentTabLabel === "function") agentTabLabel();
  $("#side-tabs").hidden = up.hidden && pe.hidden && su.hidden;
  const on = $("#side-tabs button.on");
  if (!on || on.hidden) setSideTab("transcript");
}
$("#side-tabs").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (b) setSideTab(b.dataset.tab);
});

/* ------------------------------------------------------------ downloads */
const DOWNLOAD_STEPS = [["searching", t("Searching")], ["video", t("Video")], ["audio", t("Audio")],
  ["merging", t("Merging")], ["preparing", t("Preparing")]];
i18nTrack(DOWNLOAD_STEPS);  // when the language changes, its texts change too (i18n.js)
function downloadText(m) {
  if (m.stage === "video") return t("downloading video {pct} %", { pct: m.pct });
  if (m.stage === "audio") return t("downloading audio {pct} %", { pct: m.pct });
  const name = { searching: t("searching"), merging: t("merging"), preparing: t("preparing") }[m.stage] || m.stage;
  return `${name}…`;
}

/* ------------------------------------------------------------ notices */
let toastTimer = null;
// action: { label, onClick } — a button in the notice (e.g. "Undo")
function toast(text, kind = "error", action = null) {
  const t = $("#toast");
  t.replaceChildren(...[el("span", { class: "toast-text", text }),
    action ? btn(action.label, { size: "xs", cls: "toast-act", onClick: (e) => { e.stopPropagation(); hideToast(); action.onClick(); } }) : null]
    .filter(Boolean));
  t.dataset.kind = kind;  // error (red) · ok (green) · warn (amber)
  t.classList.remove("out");
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(hideToast, action ? 12000 : 15000);
}
// it fades out (overlays.css · toast-out) and is then hidden
function hideToast() {
  const t = $("#toast");
  clearTimeout(toastTimer);
  if (!t || t.hidden || t.classList.contains("out")) return;  // without it: the sign-in screen already replaced the page
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) { t.hidden = true; return; }
  t.classList.add("out");
  t.addEventListener("animationend", () => { if (t.classList.contains("out")) { t.hidden = true; t.classList.remove("out"); } }, { once: true });
}
$("#toast").addEventListener("click", hideToast);

/* ------------------------------------------------------------ browser notifications */
function requestNotify() {
  if (!("Notification" in window)) {
    toast(t("This browser doesn't support notifications"), "warn");
    setPref("notify", false);
    renderPrefs();
    return;
  }
  Notification.requestPermission().then((p) => {
    if (p !== "granted") {
      toast(t("The browser blocked notifications"), "warn");
      setPref("notify", false);
      renderPrefs();
    } else {
      notifyUser(t("Notifications on"), t("You'll get an alert when a download, a video or an export finishes."), true);
    }
  });
}
// only with the tab in the background (if someone is looking at it, the page's notice is enough)
function notifyUser(title, body, force = false) {
  if (!prefs.notify || !("Notification" in window) || Notification.permission !== "granted") return;
  if (!force && !document.hidden) return;
  const n = new Notification(title, { body, tag: `vt-${title}` });
  n.onclick = () => { window.focus(); n.close(); };
}
// several events in a row are combined into a single notification (with thousands in the queue there would be too many)
const notifyBuf = {};
function notifyLater(kind, name) {
  const b = (notifyBuf[kind] ||= { names: [], timer: null });
  b.names.push(name);
  clearTimeout(b.timer);
  b.timer = setTimeout(() => {
    const n = b.names.length;
    // kind is an identifier library.js sends ("translated", "downloaded"): each one has its own phrases
    const one = { translated: t("Translated: {name}", { name: b.names[0] }), downloaded: t("Downloaded: {name}", { name: b.names[0] }) }[kind];
    const many = { translated: t("{n} videos translated", { n }), downloaded: t("{n} videos downloaded", { n }) }[kind];
    notifyUser(n === 1 ? one || `${kind[0].toUpperCase() + kind.slice(1)}: ${b.names[0]}` : many || `${n} videos ${kind}`,
      n === 1 ? "" : b.names.slice(0, 3).join(" · ") + (n > 3 ? "…" : ""));
    b.names = [];
  }, 4000);
}

// Enter in a dialog's text box accepts (implicit submission would take "Cancel", the first one)
document.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || e.isComposing) return;
  const inp = e.target.closest?.("dialog form[method=dialog] input");
  if (!inp) return;
  e.preventDefault();
  const ok = inp.form.querySelector('button[value="ok"]');
  if (ok && !ok.disabled) inp.form.requestSubmit(ok);
}, true);
