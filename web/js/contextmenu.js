"use strict";
// Context menu (right click): changes with where you click. Uses openMenu() from
// web/js/menu.js and the globals of app.js, library.js, vaults.js, home.js and patterns.js.
//   video card · collection (sidebar, home row, banner) · queue job
//   transcript sentence · video · Next · empty space
// In text fields, or with text selected, the browser's menu stays.

const isOwner = () => !document.body.classList.contains("guest");
const canImport = () => document.body.classList.contains("can-import");
const ytUrl = (v) => (v?.source === "youtube" ? `https://www.youtube.com/watch?v=${v.id.slice(3)}` : "");
const shareUrl = (v) => ytUrl(v) || (v?.source === "link" ? v.url || "" : "");
// language spoken (what was already recognized in another language is redone)
async function setVideoLang(v, lang) {
  if (v.lang === lang) return;
  if (v.progress?.asr > 0 && !(await confirmDlg(t("Change the video language?"),
    t("The current transcript will be deleted and the video will be processed again."), t("Change")))) return;
  v.lang = lang;
  if (v.id === state.videoId) applyLang(lang, translatesV(v));
  send({ type: "video_lang", video: v.id, lang });
}
// what was already processed is redone from the audio (e.g. a video from when the transcript was losing punctuation)
async function retranscribe(v) {
  if (await confirmDlg(t("Transcribe this video again?"), translatesV(v)
    ? t("It's transcribed, translated and dubbed again from its audio. Your comments, names and voices are kept; a correction of yours whose sentence changes stays as a comment.")
    : t("It's transcribed again from its audio. Your comments are kept."), t("Transcribe again"))) {
    send({ type: "retranscribe", video: v.id });
  }
}
// translate and dub, or only transcribe: deletes nothing (what was recognized serves both)
function setVideoMode(v, mode) {
  v.mode = mode;
  if (v.id === state.videoId) { applyLang(v.lang, translatesV(v)); renderTranscript(); }
  send({ type: "video_lang", video: v.id, mode });
}
async function renameVideo(v) {
  const title = (await promptDlg(t("Rename video"), v.title || v.id, t("Save")))?.trim();
  if (title && title !== v.title) send({ type: "lib_rename", video: v.id, title });
}
const langMenu = (v) => ({ label: transcribeMode() ? t("Language") : t("Language and translation"), icon: "globe", sub: [
  { head: t("Video language") },
  ...Object.keys(LANGS).map((c) => ({ label: cap(langName(c)), check: (v.lang || "en") === c, onClick: () => setVideoLang(v, c) })),
  ...(transcribeMode() ? [] : langModes(v)),
] });
const langModes = (v) => [
  "sep",
  (v.lang || "en") !== targetLang() && (v.lang || "en") in LANGS && { label: t("Translate and dub"), icon: "spark", check: translatesV(v),
    onClick: () => setVideoMode(v, "translate") },
  { label: t("Transcribe only"), icon: "comment", check: !translatesV(v), onClick: () => setVideoMode(v, "transcribe") },
];
// copy: the modern clipboard only exists on secure connections (not from another computer over http)
function copyText(text, what) {
  // `what` is a noun («Link») or the whole notice («Path copied», already translated or not)
  const ok = () => toast(/\b(copiad[oa]s?|copied)\b/i.test(what) ? what : t("{what} copied", { what }), "ok");
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(ok, () => legacyCopy(text) ? ok() : toast(t("Couldn't copy")));
  } else if (legacyCopy(text)) ok();
  else toast(t("Couldn't copy"));
}
function legacyCopy(text) {
  const t = el("textarea", { style: "position:fixed;opacity:0;pointer-events:none" });
  t.value = text;
  (document.querySelector("dialog[open]") || document.body).append(t);
  t.select();
  let done = false;
  try { done = document.execCommand("copy"); } catch (e) { done = false; }
  t.remove();
  return done;
}

/* ------------------------------------------------------------ video */
function videoMenu(v, coll) {
  const job = jobOf(v.id);
  const canOpen = !!v.media || isRemote(v);
  const own = lib.collections.filter((c) => c.kind === "own");
  const others = typeof vaults !== "undefined" ? vaults.list.filter((x) => x.id !== vaults.current) : [];
  const picked = lib.picked.has(v.id);
  const open = () => { if (coll) setContext({ name: coll.name, coll: coll.id, auto: coll.kind === "playlist" }); playItem(v.id); };
  return [
    { head: v.title || v.id },
    canOpen && { label: v.position > 5 ? t("Continue") : t("View@@action"), icon: "play", onClick: open },
    canOpen && v.position > 5 && { label: t("Watch from the start"), icon: "reload", onClick: () => { v.position = 0; open(); } },
    canDownload(v) && { label: t("Download without opening"), icon: "download", onClick: () => downloadOnly(v) },
    "sep",
    canImport() && canProcess(v) && { label: translatesV(v) ? t("Translate and dub") : t("Transcribe"), icon: "spark", onClick: () => send({ type: "queue_add", video: v.id }) },
    canImport() && langMenu(v),
    isOwner() && { label: t("Rename…"), icon: "pencil", onClick: () => renameVideo(v) },
    canImport() && v.audio_only && isRemote(v) && !job?.fetch_video && { label: t("Download the full video"), icon: "film", onClick: () => fetchVideo(v.id) },
    // the final pass for a video dubbed earlier (vt/fit.py): in the background, without processing it again
    isOwner() && v.final === "need" && { label: t("Improve dubbing"), icon: "mic", onClick: () => improveDub([v.id]) },
    isOwner() && v.media && v.progress?.asr > 0 && (!job || ["done", "error"].includes(job.state))
      && { label: t("Transcribe again"), icon: "reload", onClick: () => retranscribe(v) },
    isOwner() && v.final === "queued" && { label: t("Improving the dubbing"), icon: "mic", disabled: true },
    isOwner() && job && !["done", "error"].includes(job.state) && { label: t("Remove from the queue"), icon: "x", onClick: () => send({ type: "queue_remove", video: v.id }) },
    "sep",
    isOwner() && { label: t("Save to"), icon: "bookmark", sub: [
      ...own.map((c) => ({ label: c.name, badge: collBadge(c), check: c.items.includes(v.id),
        onClick: () => send({ type: "coll_toggle", coll: c.id, video: v.id, on: !c.items.includes(v.id) }) })),
      own.length ? "sep" : null,
      { label: t("New collection…"), icon: "plus", onClick: async () => {
        const name = await promptDlg(t("New collection"), "", t("Create"));
        if (name) send({ type: "coll_create", name, video: v.id });
      } },
    ] },
    isOwner() && others.length && { label: t("Move to"), icon: "folder", sub: others.map((x) => ({ label: x.name, badge: vaultBadge(x),
      onClick: () => send({ type: "vault_move", videos: [v.id], to: x.id }) })) },
    { label: t("Export…"), icon: "download", onClick: () => openExport([v.id]) },
    "sep",
    ytUrl(v) && { label: t("Open on YouTube"), icon: "external", onClick: () => window.open(ytUrl(v), "_blank", "noopener") },
    ytUrl(v) && { label: t("Copy link"), icon: "link", onClick: () => copyText(ytUrl(v), t("Link")) },
    { label: picked ? t("Remove from the selection") : t("Select"), icon: "check", onClick: () => {
      if (picked) lib.picked.delete(v.id); else lib.picked.add(v.id);
      if (currentView() === "library") renderLibrary();
    } },
    "sep",
    v.progress?.asr > 0 && { label: t("Copy for an agent"), icon: "agent", onClick: () => copyForAgent(v.id, false) },
    isOwner() && coll?.kind === "own" && { label: t("Remove from collection"), icon: "x", onClick: () => send({ type: "coll_toggle", coll: coll.id, video: v.id, on: false }) },
    isOwner() && { label: t("Delete video"), icon: "trash", danger: true, onClick: async () => {
      if (await confirmDlg(t("Delete this video?"), t("It will move to the trash with its translation, voices and downloaded files. You can restore it for 30 days."), t("Delete"))) {
        send({ type: "lib_delete", videos: [v.id] });
      }
    } },
  ];
}

/* ------------------------------------------------------------ collection */
function collMenu(c) {
  const auto = c.kind === "auto" || ["home", "recent", "all"].includes(c.id);
  const go = () => { lib.sel = c.id; lib.picked.clear(); if (typeof closeSearch === "function") closeSearch(); currentView() === "library" ? renderLibrary() : setView("library"); };
  const first = c.items?.find((id) => lib.videos[id]?.media) || c.items?.[0];
  return [
    { head: c.name },
    { label: t("Open"), icon: "arrow", onClick: go },
    first && { label: c.kind === "playlist" ? t("Play the playlist") : t("Play"), icon: "play", onClick: () => {
      setContext({ name: c.name, coll: c.id, auto: true });
      playItem(first);
    } },
    canImport() && ["own", "category", "playlist"].includes(c.kind) && { label: t("Add here…"), icon: "plus", onClick: () => openMulti("", c.id) },
    c.items?.length && { label: t("Export all…"), icon: "download", onClick: () => openExport(c.items, c.name, c) },
    isOwner() && needsFinal(c.items || []).length && { label: t("Improve dubbing ({n})", { n: needsFinal(c.items).length }), icon: "mic",
      onClick: () => improveDub(needsFinal(c.items)) },
    "sep",
    !auto && c.kind !== "channel" && { label: t("Another color"), icon: "shuffle", onClick: () => { reshufflePattern(c.id); renderLibrary(); } },
    c.kind === "playlist" && c.url && { label: t("Open on YouTube"), icon: "external", onClick: () => window.open(c.url, "_blank", "noopener") },
    isOwner() && c.kind === "own" && { label: t("Rename…"), icon: "pencil", onClick: async () => {
      const name = await promptDlg(t("Rename collection"), c.name, t("Save"));
      if (name && name !== c.name) send({ type: "coll_rename", coll: c.id, name });
    } },
    "sep",
    isOwner() && (c.kind === "own" || c.kind === "playlist") && { label: c.kind === "playlist" ? t("Delete playlist") : t("Delete collection"), icon: "trash", danger: true,
      onClick: async () => {
        const extra = c.kind === "playlist" ? t("Downloaded videos are kept. Pending ones are removed from the queue.") : t("Videos aren't deleted.");
        if (await confirmDlg(t("Delete “{name}”?", { name: c.name }), extra, t("Delete"))) send({ type: "coll_delete", coll: c.id });
      } },
  ];
}

/* ------------------------------------------------------------ queue */
function jobMenu(j) {
  const v = videoInfo(j.id) || { id: j.id, title: j.id };
  const active = jobActive(j) && !j.watching;
  return [
    { head: v.title || j.id },
    { label: t("Open the video"), icon: "arrow", disabled: !v.media && !isRemote(v), onClick: () => openJob(j, v) },
    "sep",
    isOwner() && active && { label: j.held ? t("Continue") : t("Stop"), icon: j.held ? "resume" : "stop",
      onClick: () => send({ type: "queue_hold", video: j.id, held: !j.held }) },
    canImport() && j.state === "queued" && !j.prio && !j.watching && { label: t("Prioritize"), icon: "first",
      onClick: () => send({ type: "queue_add", video: j.id, front: true }) },
    canImport() && j.state === "error" && { label: t("Try again"), icon: "resume", onClick: () => send({ type: "queue_add", video: j.id }) },
    isOwner() && { label: lib.queue.paused ? t("Resume the whole queue") : t("Pause the whole queue"), icon: lib.queue.paused ? "resume" : "stop",
      onClick: () => send({ type: lib.queue.paused ? "queue_resume" : "queue_pause" }) },
    shareUrl(v) && { label: t("Copy link"), icon: "link", onClick: () => copyText(shareUrl(v), t("Link")) },
    "sep",
    isOwner() && { label: t("Remove from the queue"), icon: "x", danger: true, onClick: () => send({ type: "queue_remove", video: j.id }) },
  ];
}

/* ------------------------------------------------------------ transcript and video */
function lineMenu(li) {
  const s = state.segments.find((x) => String(x.id) === li.dataset.id);
  if (!s) return null;
  return [
    { label: t("Go to this moment"), icon: "play", kbd: fmt(s.start), onClick: () => { vEn.currentTime = s.start; } },
    "sep",
    state.translates && s.translation && { label: t("Copy in {lang}", { lang: langName(targetLang()) }), icon: "copy", onClick: () => copyText(s.translation, t("Text copied")) },
    { label: state.translates ? t("Copy in {lang}", { lang: langName(state.lang) }) : t("Copy"), icon: "copy", onClick: () => copyText(s.text, t("Text copied")) },
    ytUrl(lib.videos[state.videoId]) && { label: t("Copy link to this moment"), icon: "link",
      onClick: () => copyText(`${ytUrl(lib.videos[state.videoId])}&t=${Math.floor(s.start)}s`, t("Link")) },
    { label: t("Copy everything for an agent"), icon: "agent", onClick: () => copyForAgent(state.videoId, true) },
    "sep",
    canEditSeg() && s.translation && { label: t("Edit translation"), icon: "pencil", onClick: () => openSegEdit(s.id) },
    // on-time dubbing (vt/fit.py): the sentence was said shorter to fit; the full translation comes back (it stays as
    // hand-corrected and is dubbed again)
    canEditSeg() && s.fit?.draft && s.fit.draft !== s.translation && { label: t("Use the full translation"), icon: "undo",
      onClick: () => send({ type: "seg_edit", video: state.videoId, seg: s.id, translation: s.fit.draft, takes: 0 }) },
    isOwner() && { label: t("Comment@@action"), icon: "comment", onClick: () => {
      state.editing = { seg: s.id, id: null, draft: "" };
      renderTranscript();
      focusEditor();
    } },
  ];
}

// an item from the video in the transcript (code, command, link…)
function elementMenu(li) {
  const e = (state.elements || []).find((x) => String(x.id) === li.dataset.el);
  if (!e) return null;
  return [
    { label: t("Go to this moment"), icon: "play", kbd: fmt(e.start), onClick: () => { vEn.currentTime = e.start; } },
    "sep",
    { label: t("Copy {what}", { what: (ELEMENT_LABEL[e.kind] || t("Text")).toLowerCase() }), icon: "copy", onClick: () => copyText(e.text, ELEMENT_LABEL[e.kind] || t("Text")) },
    canImport() && { label: t("Ask Lumi"), icon: "agent", onClick: () => askAgentAbout(e) },
    e.kind === "link" && { label: t("Open the link"), icon: "external", onClick: () => window.open(/^https?:/i.test(e.text) ? e.text : `https://${e.text}`, "_blank", "noopener") },
    { label: t("Copy all elements"), icon: "copy", onClick: () => copyText(elementsText(), t("Elements copied")) },
    { label: t("Copy everything for an agent"), icon: "agent", onClick: () => copyForAgent(state.videoId, true) },
  ];
}

// right click on something written in the video: copy it or ask the agent about it, and the video's items below
function screenHitMenu(it) {
  const label = HIT_LABEL[it.kind] || t("Text");
  return [
    { label: t("Copy {what}", { what: label.toLowerCase() }), icon: "copy", onClick: () => copyText(hitText(it), label) },
    it.kind === "link" && { label: t("Open the link"), icon: "external", onClick: () => window.open(/^https?:/i.test(it.text) ? it.text : `https://${it.text}`, "_blank", "noopener") },
    canImport() && { label: t("Ask Lumi"), icon: "agent", onClick: () => askAgentAbout(it) },
    "sep",
    ...playerMenu(),
  ];
}

function playerMenu() {
  const dub = !!$("#c-lang button.on[data-v='es']");
  return [
    { label: vEn.paused ? t("Play") : t("Pause"), icon: vEn.paused ? "play" : "pause", kbd: t("Space"), onClick: togglePlay },
    state.translates && { label: dub ? t("Listen to the original") : t("Listen in {lang}", { lang: langName(targetLang()) }), icon: "speaker", onClick: () => $(`#c-lang button[data-v='${dub ? "en" : "es"}']`)?.click() },
    { label: t("Full screen"), icon: "fullscreen", onClick: toggleFull },
    { label: t("Subtitles"), icon: "captions", kbd: "C", sub: subsMenu() },
    "sep",
    { label: t("Copy for an agent"), icon: "agent", onClick: () => copyForAgent(state.videoId, true) },
    { label: document.body.classList.contains("side-off") ? t("Show the panel") : t("Hide the panel"), icon: "sidebar", onClick: () => setSide(document.body.classList.contains("side-off")) },
    isOwner() && lib.videos[state.videoId] && { label: t("Rename…"), icon: "pencil", onClick: () => renameVideo(lib.videos[state.videoId]) },
    isOwner() && { label: t("Save to…"), icon: "bookmark", onClick: () => $("#save").click() },
    canImport() && needsVideo(lib.videos[state.videoId]) && !jobOf(state.videoId)?.fetch_video
      && { label: t("Download the full video"), icon: "film", onClick: () => fetchVideo(state.videoId) },
    { label: t("Export…"), icon: "download", onClick: () => $("#export-btn").click() },
    ytUrl(lib.videos[state.videoId]) && { label: t("Copy link to this moment"), icon: "link",
      onClick: () => copyText(`${ytUrl(lib.videos[state.videoId])}&t=${Math.floor(vEn.currentTime)}s`, t("Link")) },
  ];
}

/* ------------------------------------------------------------ general */
function generalMenu() {
  const mini = document.body.classList.contains("side-mini");
  return [
    canImport() && { label: t("Add links…"), icon: "plus", onClick: () => openMulti("", lib.collections.some((c) => c.id === lib.sel && ["own", "category", "playlist"].includes(c.kind)) ? lib.sel : "") },
    canImport() && { label: t("Add files…"), icon: "upload", onClick: () => $("#file").click() },
    isOwner() && { label: t("New collection…"), icon: "plus", onClick: async () => {
      const name = await promptDlg(t("New collection"), "", t("Create"));
      if (name) send({ type: "coll_create", name });
    } },
    "sep",
    { label: t("Home"), icon: "home", onClick: goHome },
    { label: t("Queue"), icon: "queue", onClick: () => setView("queue") },
    isOwner() && { label: t("Settings"), icon: "gear", onClick: () => setView("prefs") },
    "sep",
    currentView() !== "player" && innerWidth > 760 && { label: mini ? t("Expand the sidebar") : t("Collapse the sidebar"), icon: "sidebar", onClick: () => setSideMini(!mini) },
    { label: t("Reload"), icon: "reload", kbd: "F5", onClick: () => location.reload() },
  ];
}

/* ------------------------------------------------------------ an export (Queue) */
function exportMenu(x) {
  const done = x.state === "done" || x.state === "error";
  return [
    x.state === "done" && x.path && state.access?.local && { label: t("Show in Explorer"), icon: "folder", onClick: () => revealExport(x) },
    x.state === "done" && x.path && { label: t("Copy the path"), icon: "copy", onClick: () => copyText(x.path, t("Path copied")) },
    x.state === "done" && !x.path && { label: t("Download"), icon: "download", onClick: () => download(x) },
    { label: done ? t("Remove from list") : t("Cancel"), icon: "x", onClick: () => send({ type: "export_remove", job: x.id }) },
  ].filter(Boolean);
}

/* ------------------------------------------------------------ summary (side panel) */
function summaryMenu() {
  const s = state.summary;
  const job = state.summaryJob && state.summaryJob.state !== "error";
  return [
    s && { label: t("Copy the summary"), icon: "copy", onClick: () => copyText(summaryText(), t("Summary copied")) },
    s && { label: t("Export the summary"), icon: "download", onClick: () => { openExport([state.videoId]); checkOnlyKind("summary"); } },
    canImport() && s && !job && { label: t("Regenerate the summary"), icon: "reload", onClick: () => requestSummary(true) },
    canImport() && job && { label: t("Cancel the summary"), icon: "x", onClick: () => send({ type: "summary_cancel", video: state.videoId }) },
  ].filter(Boolean);
}

/* ------------------------------------------------------------ where the click happened */
// right click on the seek bar: that moment (ask the agent about it, go there, copy it)
function trackMenu(x) {
  const r = $("#track").getBoundingClientRect();
  const d = vEn.duration || 0;
  if (!d || !r.width) return null;
  const at = Math.max(0, Math.min(d, ((x - r.left) / r.width) * d));
  return [
    canImport() && { label: t("Ask {agent} about {time}", { agent: agentName(), time: fmt(at) }), icon: "agent", onClick: () => agentMention(at) },
    { label: t("Go to {time}", { time: fmt(at) }), icon: "play", onClick: () => { vEn.currentTime = at; } },
    { label: t("Copy the timestamp"), icon: "copy", onClick: () => copyText(fmt(at), t("Timestamp copied")) },
  ];
}

function menuFor(target) {
  const collOf = (id) => lib.collections.find((c) => c.id === id) || (id === "home" ? { id, name: t("Home"), kind: "auto", items: [] } : null);
  const card = target.closest(".card[data-id]");
  if (card && lib.videos[card.dataset.id]) return videoMenu(lib.videos[card.dataset.id], collOf(card.dataset.coll));
  const up = target.closest("#upnext li[data-id]");
  if (up && lib.videos[up.dataset.id]) return videoMenu(lib.videos[up.dataset.id], null);
  const ex = target.closest(".qitem[data-export]");
  if (ex) { const x = lib.exports.find((j) => j.id === ex.dataset.export); if (x) return exportMenu(x); }
  const q = target.closest(".qitem[data-id]");
  if (q) { const j = lib.queue.jobs.find((x) => x.id === q.dataset.id); if (j) return jobMenu(j); }
  const nav = target.closest("[data-coll]") || (target.closest(".shelf-head.has-banner, .cbanner") && { dataset: { coll: lib.sel } });
  if (nav) { const c = collOf(nav.dataset.coll); if (c) return collMenu(c); }
  if (target.closest("#ag-summary")) { const items = summaryMenu(); if (items.length) return items; }
  const msg = target.closest("#ag-msgs li[data-i]");
  if (msg) return agentMsgMenu(msg);
  const line = target.closest("#transcript li[data-id]");
  if (line && !target.closest(".notes")) return lineMenu(line);
  const elRow = target.closest("#transcript li.el-row");
  if (elRow) return elementMenu(elRow);
  const hit = target.closest(".st-hit, .st-item");
  if (hit?._item) return screenHitMenu(hit._item);
  if (target.closest(".stage .screen")) return playerMenu();  // also the video in Spanish (split view)
  return generalMenu();
}

document.addEventListener("contextmenu", (e) => {
  const t = e.target;
  // text fields, selected text and links: the browser's menu
  // (not a thumbnail's checkbox: the video's menu goes there)
  if (t.closest("input:not([type=checkbox]), textarea, [contenteditable], a[href]") || String(getSelection()).trim()) return;
  if (t.closest(".login, dialog")) return;
  const items = t.closest("#track") ? trackMenu(e.clientX) : menuFor(t);
  if (!items) return;
  e.preventDefault();
  openMenu(items, { x: e.clientX, y: e.clientY });
});
