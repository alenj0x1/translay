"use strict";
// Library: translated videos, collections and playlists; multiple selection of
// videos; "Next" for the video being watched; queue and exports. Uses the globals
// of app.js ($, state, send, loadVideo, vEn, toast, setStatus…).

const lib = { videos: {}, collections: [], sel: "home", promptSave: false,
  queue: { paused: false, current: null, jobs: [] },
  picked: new Set(),     // videos selected on the shelf
  ctx: null,             // collection of the video being watched: {name, coll?, items?, auto}
  keepCtxFor: null,      // video opened from "Next" (keeps the context)
  exports: [], mine: new Set(), delivered: new Set(),
  lastView: "library" };

/* ------------------------------------------------------------ views */
function currentView() {
  const b = document.body.classList;
  return b.contains("view-prefs") ? "prefs" : b.contains("view-queue") ? "queue" : b.contains("view-library") ? "library" : "player";
}
function setView(view) {
  const before = currentView();
  if (before !== "prefs" && before !== "queue" && (view === "prefs" || view === "queue")) lib.lastView = before;
  document.body.classList.toggle("view-library", view === "library");
  document.body.classList.toggle("view-prefs", view === "prefs");
  document.body.classList.toggle("view-queue", view === "queue");
  // the bar's buttons don't change text or place: the one for the open screen gets marked
  $("#prefs-btn").classList.toggle("on", view === "prefs");
  $("#view").classList.toggle("on", view === "library");
  // outside the player, the open video stays as a miniature (bottom right), also when paused:
  // it's the way back to it (like YouTube)
  if (view !== "player" && before === "player" && state.videoId) {
    lib.mini = true;
    if (vEn.paused) send({ type: "unwatch" });
  }
  if (view === "player") lib.mini = false;
  document.body.classList.toggle("mini", !!lib.mini && view !== "player");
  // back to the video: the queue gives it priority again from where it left off
  if (view === "player" && before !== "player" && state.videoId && state.serverSide && canImport()) {
    send({ type: "watch", video: state.videoId, t: vEn.currentTime || 0 });
  }
  if (view === "library") {
    send({ type: "library" });
    renderLibrary();
  }
  if (view === "player") renderSidebar();
  if (view === "prefs") markPrefsNav();
  if (view === "queue") { $("#qnav").dataset.sig = ""; $("#qhead").dataset.sig = ""; $("#qlist").dataset.sig = ""; renderQueueScreen(); }
  closeSave();  if (typeof syncRoute === "function") syncRoute();  // the address (web/js/route.js)
  syncFetchBtn();
  syncExportBtn();
}
function togglePrefs() {
  // from the header: the Settings home, with all the sections (also when inside one of them)
  if (currentView() === "prefs" && lib.prefSec === "home") return;
  lib.prefSec = "home";
  if (currentView() !== "prefs") setView("prefs");
  if (typeof renderPrefs === "function") renderPrefs();
  $("#prefs-body").scrollTop = 0;
}
$("#view").addEventListener("click", () => { if (currentView() !== "library") setView("library"); });

/* ------------------------------------------------------------ instant changes (web/js/app.js · send) */
function refreshLibraryViews() {
  lib.shelfSig = null;
  if (currentView() === "library") renderLibrary();
  renderSaveList();
  renderUpNext();
}
OPTIMISTIC.coll_rename = (m) => {
  const c = lib.collections.find((x) => x.id === m.coll);
  if (c && m.name) { c.name = m.name; refreshLibraryViews(); }
};
OPTIMISTIC.lib_rename = (m) => {
  const v = lib.videos[m.video];
  if (!v || !m.title) return;
  v.title = m.title;
  if (m.video === state.videoId) {
    state.videoName = m.title;
    $("#file-name").textContent = $("#file-name").title = m.title;
    document.title = `${m.title} · Translay`;
  }
  refreshLibraryViews();
};
OPTIMISTIC.coll_toggle = (m) => {
  const c = lib.collections.find((x) => x.id === m.coll);
  if (!c) return;
  c.items = c.items.filter((i) => i !== m.video);
  if (m.on) c.items.unshift(m.video);
  refreshLibraryViews();
};
OPTIMISTIC.coll_delete = (m) => {
  lib.collections = lib.collections.filter((x) => x.id !== m.coll);
  if (lib.sel === m.coll) lib.sel = "home";
  refreshLibraryViews();
};
OPTIMISTIC.lib_delete = (m) => {
  for (const id of m.videos || []) delete lib.videos[id];
  for (const c of lib.collections) c.items = c.items.filter((i) => !(m.videos || []).includes(i));
  refreshLibraryViews();
};

function libraryUpdate(m) {
  lib.loaded = true;
  lib.videos = m.videos;
  lib.collections = m.collections;
  lib.hero = m.hero || null;  // what was being watched (home hero)
  if (lib.sel !== "home" && !lib.collections.some((c) => c.id === lib.sel)) lib.sel = "home";
  for (const id of [...lib.picked]) if (!lib.videos[id]) lib.picked.delete(id);
  softRenderLibrary();
  renderSaveList();
  if (typeof maybeWelcome === "function") maybeWelcome();
  if (lib.openAfterSwitch && lib.videos[lib.openAfterSwitch]) {  // from the queue: video from another library
    const id = lib.openAfterSwitch;
    lib.openAfterSwitch = null;
    playItem(id);
  }
  const wait = lib.openWhenReady && lib.videos[lib.openWhenReady];
  if (wait?.media) {  // what was asked to open has already downloaded
    lib.openWhenReady = null;
    playFromLibrary(wait);
  }
  syncFetchBtn();
  syncExportBtn();
  if (currentView() === "player") renderSidebar();
  syncOpenVideo();
  if (typeof routeRestore === "function") routeRestore();  // on reload: go back to where you were
  renderUpNext();
  if (lib.promptSave && state.videoId && lib.videos[state.videoId]) {
    lib.promptSave = false;
    openSave();  // when translating a new video: choose whether to save it in a collection
  }
}

// the open video when its progress changes: the summary was only redrawn on opening it (once the
// transcript finished it stayed at «when it finishes…» until you left and came back), and if the server already has
// sentences that this tab didn't receive (there are none), the transcript is requested again
function syncOpenVideo() {
  const v = state.videoId && lib.videos[state.videoId];
  if (!v) return;
  if (typeof renderSummary === "function") renderSummary();
  if (state.serverSide && !state.segments.length && v.progress?.asr > 0 && lib.resynced !== v.id) {
    lib.resynced = v.id;  // once per video: if it really has no sentences, don't insist
    send({ type: "open", id: v.id, name: state.videoName });
  }
}

function fmtDur(s) {
  s = Math.round(s || 0);
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, ss = s % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(ss).padStart(2, "0");
}


const jobOf = (id) => lib.queue.jobs.find((j) => j.id === id);
const playlistOf = (id) => lib.collections.find((c) => c.kind === "playlist" && c.items.includes(id));

// status of a video not yet downloaded (playlist)
// «downloading 40% · 2.3 MB/s · 0:12 left»
function fmtBytes(b) {
  if (!b) return "";
  const u = ["B", "KB", "MB", "GB"];
  let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return `${b.toFixed(b < 10 && i ? 1 : 0).replace(".", I18N.lang === "en" ? "." : ",")} ${u[i]}`;
}
function dlText(d) {
  if (d.stage !== "video" && d.stage !== "audio") return `${d.stage}…`;
  const parts = [t("downloading {pct} %", { pct: d.pct })];
  if (d.speed) parts.push(`${fmtBytes(d.speed)}/s`);
  if (d.eta != null && d.eta > 0) parts.push(t("{time} left", { time: fmtDur(d.eta) }));
  return parts.join(" · ");
}

function pendingText(v) {
  const j = jobOf(v.id);
  if (v.media) {  // downloaded: queued or processing until it has the voice
    if (!j || ["done", "error", "downloaded"].includes(j.state) || (v.progress && v.progress.dub >= 0.97)) return "";
    return j.state === "processing" ? t("processing") : t("queued");  // the % goes on the card's bar
  }
  if (j?.dl) return dlText(j.dl);
  if (j?.state === "error") return t("download failed");
  return j ? t("queued · not downloaded") : t("not downloaded");
}

/* ------------------------------------------------------------ library */
// What arrives on its own (queue progress, downloads) does NOT redraw the library: if the
// shelf is replaced between pressing and releasing a button, the click is lost
// (that's why "View" took two clicks). It is redrawn only if what is shown changed; if not,
// the cards are updated in place.
function shelfSignature() {
  const c = lib.collections.find((x) => x.id === lib.sel);
  return JSON.stringify([lib.sel, c?.items, [...lib.picked], [...lib.picked].map((id) => lib.videos[id]?.final), prefs.lib_channels,
    lib.collections.map((x) => [x.id, x.name, x.items.length]),
    c?.items.map((id) => [lib.videos[id]?.title, lib.videos[id]?.thumb, !!lib.videos[id]?.media])]);
}
function softRenderLibrary() {
  if (currentView() !== "library") return;
  if (shelfSignature() !== lib.shelfSig) renderLibrary();
  else refreshCards();
}
function refreshCards() {
  if (currentView() !== "library") return;
  for (const art of document.querySelectorAll("#grid .card[data-id]")) {
    const v = lib.videos[art.dataset.id];
    if (!v) continue;
    const old = art.querySelector(".stage-bar");
    const bar = progressBar(v);
    if (old && bar) { if (old.outerHTML !== bar.outerHTML) old.replaceWith(bar); }
    else if (old) old.remove();
    else if (bar) (art.querySelector(".actions") || art.lastChild).before(bar);
    const fb = art.querySelector(".act-fetch");
    if (fb) {
      const label = fetchLabel(jobOf(v.id));
      if (fb.textContent !== (label || t("Download video"))) setBtn(fb, label || t("Download video"), "film");
      fb.disabled = !!label;
    }
    const pend = art.querySelector(".pending-dl");
    const text = pendingText(v);
    if (pend && text) { if (pend.textContent !== cap(text)) pend.textContent = cap(text); }
    else if (pend) pend.remove();
    else if (text) art.querySelector(".thumb").append(el("span", { class: "pending-dl", text: cap(text) }));
    art.classList.toggle("pending", !!text);
    const ring = art.querySelector(".thumb .ring");  // progress ring (web/js/home.js)
    const j = jobOf(v.id);
    const nr = v.media ? progressRing(j && j.state !== "done" ? j : v.progress) : null;
    if (ring && nr) { if (ring.outerHTML !== nr.outerHTML) ring.replaceWith(nr); }
    else if (ring) ring.remove();
    else if (nr) art.querySelector(".thumb").append(nr);
    const disc = art.querySelector(".thumb .play");
    const dlNow = downloadPct(v);
    // the download progress appears and goes away on its own (with no download, the thumbnail stays clean)
    if (!disc && dlNow !== null && (v.media || isRemote(v))) art.querySelector(".thumb")?.append(playDisc(dlNow));
    else if (disc && dlNow === null) disc.remove();
    else if (disc) {  // only changes what differs
      const dl = dlNow;
      if (dl !== null) {
        disc.style.setProperty("--p", dl);
        if (disc.firstChild.textContent !== `${dl}%`) disc.firstChild.textContent = `${dl}%`;
      }
    }
  }
}

// the selection's actions: with their text if they fit in the row; if not, just the icon (the name stays as title)
const measurePickActs = () => {
  const acts = document.querySelector("#shelf-head.picking .acts");
  if (!acts) return;
  acts.classList.remove("compact");
  acts.classList.toggle("compact", acts.scrollWidth > acts.clientWidth + 1);
};
const pickFit = new ResizeObserver(measurePickActs);
pickFit.observe($("#shelf-head"));  // the header stays; what's inside changes
function fitPickActs() {
  for (const b of document.querySelectorAll("#shelf-head.picking .acts .btn")) if (!b.title) b.title = b.textContent.trim();
  measurePickActs();
}
let welcomeShown = false;  // the add box has already made its animated entrance on this visit to home
function renderLibrary() {
  if (currentView() !== "library") { welcomeShown = false; return; }
  if (lib.sel !== "home" || lib.search) welcomeShown = false;
  if (typeof syncRoute === "function") syncRoute();
  lib.shelfSig = shelfSignature();
  // with the add box in view, the header's «Add» isn't another primary button
  renderSidebar();
  if (!lib.loaded) return renderSkeleton();  // no data yet: the shape of the page, not «Translate your first video»
  renderShelf();
}

// open a collection from the sidebar (also from the player: the video stays as a miniature)
function goColl(id) {
  lib.sel = id;
  lib.picked.clear();
  closeSearch();
  if (currentView() !== "library") setView("library");
  else renderLibrary();
}

// sidebar (library and player)
function renderSidebar() {
  // collections column, grouped by type
  // at the top, fixed: Home, Recent and All; below, with its own scroll: collections, playlists, channels…
  const top = $("#side-main");
  const nav = $("#collections");
  nav.replaceChildren();
  top.replaceChildren(el("button", { class: "item" + (lib.sel === "home" && !lib.search ? " active" : ""), type: "button",
    on: { click: () => goColl("home") } },
    el("span", {}, icon("home"), t("Home"))));
  top.firstChild.title = t("Home");
  const KIND_ICON = { recent: "clock", all: "grid", own: "bookmark", playlist: "queue", channel: "user", category: "tag" };
  const groups = [["auto", null], ["own", t("Collections")], ["playlist", t("Playlists")], ["channel", t("Channels")],
    ["category", t("Categories")]];
  for (const [kind, label] of groups) {
    if (kind === "channel" && prefs.lib_channels === false) continue;  // Settings → Library
    const items = lib.collections.filter((c) => c.kind === kind);
    if (label && (items.length || kind === "own")) {
      nav.append(kind === "own"
        ? el("h4", { class: "with-add" }, label, btn(t("New collection"), { icon: "plus", size: "xs", variant: "ghost", cls: "icon owner-only",
          title: t("New collection"), onClick: async () => {
            if (innerWidth <= 760) {  // phone: the bar is a row of pills, with no room for the form
              const name = await promptDlg(t("New collection"), "", t("Create"));
              if (name) send({ type: "coll_create", name });
              return;
            }
            const f = nav.querySelector(".inline-form"); f.hidden = !f.hidden; if (!f.hidden) f.querySelector("input").focus();
          } }))
        : el("h4", { text: label }));
    }
    for (const c of items) {
      (kind === "auto" ? top : nav).append(el("button", {
        class: "item" + (c.id === lib.sel ? " active" : ""), type: "button", title: c.name, "data-coll": c.id,
        on: { click: () => goColl(c.id) },
      }, el("span", {}, kind === "auto" ? icon(KIND_ICON[c.id] || "grid") : collBadge(c, "sm"), c.name),
        el("span", { text: String(c.items.length) })));
    }
    if (kind === "own") {
      const input = el("input", { class: "input sm", type: "text", placeholder: t("Collection name"), maxlength: 80,
        on: { keydown: (e) => { if (e.key === "Escape") { input.value = ""; form.hidden = true; } } } });
      const form = el("form", { class: "inline-form owner-only", hidden: true, on: { submit: (e) => {
        e.preventDefault();
        if (input.value.trim()) send({ type: "coll_create", name: input.value.trim() });
        input.value = "";
        form.hidden = true;
      } } }, input, btn(t("Create"), { type: "submit", size: "sm" }));
      nav.append(form);
    }
  }
}

function renderShelf() {
  $("#shelf-head").hidden = false;
  $("#grid").classList.remove("home", "skeleton");
  if (lib.search) return renderSearch();
  if (lib.sel === "home" && Object.keys(lib.videos).length) return renderHome();  // home (web/js/home.js)
  const c = lib.collections.find((x) => x.id === lib.sel) || lib.collections.find((x) => x.id === "recent")
    || { name: t("Recent"), items: [], kind: "auto" };
  renderShelfHead(c);
  const grid = $("#grid");
  grid.classList.remove("results");
  grid.replaceChildren();
  if (!Object.keys(lib.videos).length) {  // empty library
    grid.append(emptyLibrary());
    return;
  }
  grid.classList.toggle("picking", lib.picked.size > 0);
  if (!c.items.length) {
    grid.append(el("div", { class: "empty-state" }, el("span", { class: "vnew-ic" }, icon(collIcon(c))),
      el("h3", { text: c.kind === "own" ? t("No videos yet") : t("No videos") }),
      el("p", { text: c.kind === "own" ? t("Import YouTube links into this collection or save a video from the player.") : t("Its videos will show up here.") }),
      c.kind === "own" || c.kind === "category" ? el("div", { class: "acts" },
        btn(t("Add"), { icon: "plus", variant: "dark", cls: "import-only", onClick: () => openMulti("", c.id) })) : null));
    return;
  }
  // 200 cards at a time (with thousands of videos, drawing them all would freeze the page)
  if (lib.limitFor !== c.id) { lib.limitFor = c.id; lib.limit = 200; }
  c.items.slice(0, lib.limit).forEach((id, i) => {
    const v = lib.videos[id];
    if (v) grid.append(card(v, c, i));
  });
  if (c.items.length > lib.limit) {
    grid.append(el("div", { class: "more" }, btn(t("Show more ({n})", { n: c.items.length - lib.limit }), {
      icon: "plus", onClick: () => { lib.limit += 200; renderLibrary(); } })));
  }
}

const KIND_NAME = { own: t("Collection"), playlist: t("YouTube playlist"), channel: t("Channel"), category: t("Category") };
i18nTrack(KIND_NAME);  // when the language changes, its texts change too (i18n.js)
// while the library arrives (on reload): the silhouette of what is about to be seen
function renderSkeleton() {
  lib.shelfSig = null;
  $("#shelf-head").hidden = true;
  const grid = $("#grid");
  const coll = /^#\/c\//.test(location.hash);
  const cards = (n) => Array.from({ length: n }, () => el("div", { class: "sk-card" },
    el("div", { class: "sk sk-thumb" }), el("div", { class: "sk sk-line" }), el("div", { class: "sk sk-line short" })));
  grid.className = coll ? "grid skeleton" : "grid home skeleton";
  grid.replaceChildren(...(coll
    ? [el("div", { class: "sk-head" }, el("div", { class: "sk sk-banner" }), el("div", { class: "sk sk-title" })), ...cards(8)]
    : [el("div", { class: "sk sk-hero" }), el("div", { class: "sk sk-title" }), el("div", { class: "strip" }, ...cards(4))]));
}

function renderShelfHead(c) {
  const head = $("#shelf-head");
  head.classList.remove("has-banner", "has-light", "picking");
  const n = lib.picked.size;
  if (n) {  // with a selection: actions on what was picked
    head.classList.add("picking");
    head.replaceChildren(
      el("h2", { text: c.name }),
      el("span", { class: "label", text: n === 1 ? t("1 selected") : t("{n} selected", { n }) }),
      el("div", { class: "acts" },
        btn(t("Open"), { icon: "play", variant: "dark", onClick: () => openPicked(c) }),
        btn(t("Process"), { icon: "spark", cls: "import-only", onClick: () => {
          for (const id of pickedIn(c)) send({ type: "queue_add", video: id });
          lib.picked.clear();
          renderLibrary();
        } }),
        btn(t("Export"), { icon: "download", onClick: () => openExport(pickedIn(c), n === 1 ? "" : `${c.name} (${n})`, c) }),
        audioOnly(pickedIn(c)).length ? btn(t("Download video ({n})", { n: audioOnly(pickedIn(c)).length }), { icon: "film", cls: "import-only",
          title: t("Downloads the full video of the selected items that only have audio"),
          onClick: () => { send({ type: "queue_video", videos: audioOnly(pickedIn(c)) }); lib.picked.clear(); renderLibrary(); } }) : null,
        needsFinal(pickedIn(c)).length ? btn(t("Improve dubbing ({n})", { n: needsFinal(pickedIn(c)).length }), { icon: "mic", cls: "owner-only",
          onClick: () => { improveDub(needsFinal(pickedIn(c))); lib.picked.clear(); renderLibrary(); } }) : null,
        moveMenu(() => pickedIn(c), () => { lib.picked.clear(); renderLibrary(); }),
        btn(t("Delete"), { icon: "trash", variant: "danger", cls: "owner-only", onClick: async () => {
          const ids = pickedIn(c);
          const what = ids.length === 1 ? t("Delete this video?") : t("Delete these {n} videos?", { n: ids.length });
          if (await confirmDlg(what,
            t("They'll move to the trash with their translation, voices and downloaded files. You can restore them for 30 days."), t("Delete"))) {
            send({ type: "lib_delete", videos: ids });
            lib.picked.clear();
          }
        } }),
        btn(t("Clear selection"), { icon: "x", variant: "ghost", onClick: () => { lib.picked.clear(); renderLibrary(); } })));
    fitPickActs();
    return;
  }
  const acts = el("div", { class: "acts" });
  if ((c.kind === "own" || c.kind === "category" || c.kind === "playlist") && c.items.length) {  // import directly here
    acts.append(btn(t("Add"), { icon: "plus", variant: c.kind === "playlist" ? "" : "dark", cls: "import-only", onClick: () => openMulti("", c.id) }));
  }
  if (c.kind === "playlist") {
    acts.append(
      btn(t("Play"), { icon: "play", variant: "dark", disabled: !c.items.length,
        onClick: () => { setContext({ name: c.name, coll: c.id, auto: true }); playItem(c.items[0]); } }),
      btn(t("Open on YouTube"), { icon: "external", href: c.url }));
  }
  if (c.items.length) {
    // only what is already on the computer (with its audio), without what is still queued: to export or move it
    const got = downloaded(c.items);
    if (got.length && got.length < c.items.length) acts.append(btn(t("Select downloaded ({n})", { n: got.length }), {
      icon: "check", onClick: () => { for (const id of got) lib.picked.add(id); renderLibrary(); } }));
    // with part not downloaded: only what was downloaded (exporting the rest would download it from YouTube one by one);
    // the whole collection is still in the context menu («Export all…»)
    if (got.length && got.length < c.items.length) {
      acts.append(btn(t("Export downloaded ({n})", { n: got.length }), { icon: "download", onClick: () => openExport(got, t("{name} (downloaded)", { name: c.name }), c) }));
    } else acts.append(btn(t("Export"), { icon: "download", onClick: () => openExport(c.items, c.name, c) }));
    const ao = audioOnly(c.items);
    if (ao.length) acts.append(btn(ao.length === 1 ? t("Download the video of 1 that only has audio") : t("Download the video of {n} that only have audio", { n: ao.length }), {
      icon: "film", cls: "import-only", onClick: async () => {
        if (ao.length < 20 || await confirmDlg(t("Download {n} full videos?", { n: ao.length }),
          t("They'll download one by one, with pauses, from the queue. They aren't translated again."), t("Download videos"))) {
          send({ type: "queue_video", videos: ao });
        }
      } }));
  }
  if (c.kind === "own" || c.kind === "playlist") {
    acts.append(btn(c.kind === "playlist" ? t("Delete playlist") : t("Delete collection"), { icon: "trash", variant: "ghost", cls: "owner-only",
      onClick: async () => {
        const extra = c.kind === "playlist" ? t("Downloaded videos are kept. Pending ones are removed from the queue.") : t("Videos aren't deleted.");
        const ask = c.kind === "playlist" ? t("Delete the playlist “{name}”?", { name: c.name }) : t("Delete the collection “{name}”?", { name: c.name });
        if (await confirmDlg(ask, extra, t("Delete"))) send({ type: "coll_delete", coll: c.id });
      } }));
  }

  const own = c.kind !== "auto";  // collections, playlists, channels and categories: large badge with its light behind
  head.classList.toggle("has-light", own);
  head.replaceChildren(...[
    own ? collLight(c) : null,
    own ? collBadge(c, "lg") : null,
    el("div", { class: "sh-title" },
      el("h2", { text: c.name, title: c.name }),
      own ? el("small", { text: [KIND_NAME[c.kind], c.kind === "playlist" ? c.channel : "",
        c.items.length === 1 ? t("1 video") : t("{n} videos", { n: c.items.length })].filter(Boolean).join(" · ") }) : null),
    acts].filter(Boolean));
}

const pickedIn = (c) => c.items.filter((id) => lib.picked.has(id));
// the ones already downloaded (they have their audio or video on the computer)
const downloaded = (ids) => ids.filter((id) => lib.videos[id]?.media);
// the ones downloaded with audio only (and whose video hasn't been requested yet)
const audioOnly = (ids) => ids.filter((id) => lib.videos[id]?.audio_only && isRemote(lib.videos[id]) && !jobOf(id)?.fetch_video);

// already dubbed ones missing the final pass (vt/fit.py: people, reviewed translation, sentences on time)
const needsFinal = (ids) => ids.filter((id) => lib.videos[id]?.final === "need");
// «Improve dubbing»: the server skips the ones that don't need it and replies final_queued
function improveDub(ids) {
  if (ids.length) send({ type: "final_pass", videos: ids });
}
// why each one was skipped (vt/session_library.py: why): a single video, one among several or several
const FINAL_WHY = {
  done: [() => t("Its dubbing is already improved."), () => t("1 already has its dubbing improved."), (n) => t("{n} already have their dubbing improved.", { n })],
  waiting: [() => t("It's already being improved."), () => t("1 is already being improved."), (n) => t("{n} are already being improved.", { n })],
  queue: [() => t("It's in the queue: it's improved when it finishes."), () => t("1 is in the queue: it's improved when it finishes."),
    (n) => t("{n} are in the queue: they're improved when they finish.", { n })],
  unfinished: [() => t("It hasn't finished dubbing yet."), () => t("1 hasn't finished dubbing yet."), (n) => t("{n} haven't finished dubbing yet.", { n })],
  error: [() => t("It couldn't be requested. Check the log."), () => t("1 couldn't be requested."), (n) => t("{n} couldn't be requested.", { n })],
};
function finalQueued(m) {
  if (m.off === "voice") return toast(t("Improving the dubbing needs the voice engine."), "warn");
  if (m.off) return toast(t("Turn on «Timed dubbing» in Settings to improve the dubbing."), "warn");
  const alone = m.count + m.skipped === 1;
  const why = Object.entries(m.why || {}).filter(([k, n]) => n && FINAL_WHY[k])
    .map(([k, n]) => FINAL_WHY[k][alone ? 0 : n === 1 ? 1 : 2](n));
  const head = !m.count ? "" : m.count === 1 ? t("Improving the dubbing in the background.") : t("Improving the dubbing of {n} videos in the background.", { n: m.count });
  toast([head, ...why].filter(Boolean).join(" "), m.count ? "ok" : "warn");
}
// the final pass was left waiting or finished: the menu and the selection's actions reflect it
function finalState(m) {
  for (const [id, st] of Object.entries(m.videos || {})) {
    const v = lib.videos[id];
    if (!v) continue;
    if (st) v.final = st; else delete v.final;
  }
  if (lib.picked.size) softRenderLibrary();
}

function openPicked(c) {
  const ids = pickedIn(c);
  lib.picked.clear();
  if (!ids.length) return;
  setContext({ name: c.name, items: ids, auto: true });
  playItem(ids[0]);
}

// Add from the page: the link field and, in view, upload, record and several links.
// Large, with its title, at the top of home (with or without videos); compact where needed.
function addBox(big, more = false) {
  const input = el("input", { type: "text", spellcheck: "false", "aria-label": t("YouTube or Dropbox link"),
    placeholder: t("YouTube or Dropbox link") });
  const file = el("input", { type: "file", accept: "video/*,audio/*,.csv,text/csv", multiple: true, hidden: true,
    on: { change: (e) => { $("#file").files = e.target.files; $("#file").dispatchEvent(new Event("change")); e.target.value = ""; } } });
  const form = el("form", { class: "field", on: { submit: (e) => { e.preventDefault(); if (addFromText(input.value.trim())) input.value = ""; } } },
    icon("link"), input, btn(t("Add"), { icon: "plus", variant: "dark", type: "submit" }));
  const acts = el("div", { class: "add-acts" },
    el("label", { class: "btn sm" + (big ? "" : " ghost"), title: t("Videos or audio files from this computer") }, icon("upload"), el("span", { class: "btn-text", text: t("Upload files") }), file),
    canCapture() ? btn(t("Record screen"), { icon: "record", variant: big ? "" : "ghost", title: t("A tab, a window or the whole screen, with its sound"), onClick: openCapture }) : null,
    btn(t("Several links"), { icon: "queue", variant: big ? "" : "ghost", title: t("Playlists and channels too"), onClick: () => openMulti("") }));
  if (!big) return el("div", { class: "addbar" }, form, acts);
  // makes an animated entrance only on arriving at home, not each time the library is redrawn (picking a card, the queue)
  const fresh = !welcomeShown;
  welcomeShown = true;
  return el("div", { class: "welcome" + (fresh ? " enter" : ""), "data-more": more ? "1" : "" },
    // the title follows what is going to be done (the app's mode or «Transcribe only» chosen here)
    el("h2", {}, el("span", { text: welcomeTitle(more) })),
    form, importTaskSegs(), acts,
    el("small", { text: t("or drag a video here") }));
}
function welcomeTitle(more) {
  return transcribeMode() || importTask === "transcribe" ? (more ? t("Transcribe a video") : t("Transcribe your first video"))
    : (more ? t("Translate a video") : t("Translate your first video"));
}
// on choosing «Translate and dub» or «Transcribe only»: the title leaves upward and the new one comes in from below
function swapWelcomeTitle() {
  const w = document.querySelector(".welcome");
  const span = w?.querySelector("h2 > span");
  if (!span) return;
  const next = welcomeTitle(!!w.dataset.more);
  if (span.textContent === next) return;
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) { span.textContent = next; return; }
  span.getAnimations().forEach((a) => a.cancel());
  const out = span.animate([{ opacity: 1, transform: "none" }, { opacity: 0, transform: "translateY(-8px)" }], { duration: 140, easing: "ease-in", fill: "forwards" });
  out.finished.then(() => {
      span.textContent = next;
      out.cancel();  // without this, its «fill» left the title invisible when the entrance ended
      span.animate([{ opacity: 0, transform: "translateY(8px)" }, { opacity: 1, transform: "none" }], { duration: 260, easing: "cubic-bezier(.2, .7, .2, 1)" });
    }).catch(() => { span.textContent = next; });
}

// translation and dubbing progress of a video already on the computer
function progressBar(v) {
  if (!v.media) return null;
  const j = jobOf(v.id);
  const p = j && j.state !== "done" ? { dub: j.dub } : v.progress || { dub: 0 };
  const pct = Math.round(p.dub * 100);
  if (p.dub >= 0.97) return el("div", { class: "stage-bar done" }, el("span", {}, icon("check"), translatesV(v) ? t("Ready in {lang}", { lang: langName(targetLang()) }) : t("Transcribed")));
  if (j?.state === "downloaded" && !pct) return el("div", { class: "stage-bar" }, el("span", { text: translatesV(v) ? t("Downloaded, not translated") : t("Downloaded, not transcribed") }));
  const label = j?.state === "processing" ? t("processing · {pct} %", { pct })
    : j?.state === "queued" ? t("queued · {pct} %", { pct }) : pct ? (translatesV(v) ? t("dubbed {pct} %", { pct }) : t("transcribed {pct} %", { pct })) : "";
  if (!label) return null;
  return el("div", { class: "stage-bar" + (j?.state === "processing" ? " run" : "") }, meter(pct), el("span", { text: cap(label) }));
}

/* preview on mouse hover (like YouTube): after half a second, the downloaded video plays without
   sound in the thumbnail, from where you were or from 10%; on leaving it is removed. Only one at a time, never with
   the system's «reduce motion» or on touch screens, and never if only the audio was downloaded. */
const hoverState = { timer: 0, video: null };
function hoverPreview(thumb, v) {
  clearTimeout(hoverState.timer);
  hoverState.video?.remove();
  hoverState.video = null;
  if (!thumb || !v?.media || v.audio_only || !matchMedia("(hover: hover)").matches
    || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  hoverState.timer = setTimeout(() => {
    const start = (v.position || 0) > 5 && v.duration && v.position < v.duration - 10 ? v.position : (v.duration || 0) * 0.1;
    const vid = el("video", { class: "hover-preview", muted: true, autoplay: true, playsinline: true, loop: true, preload: "auto",
      src: `${v.media}#t=${Math.floor(start)}` });
    vid.muted = true;
    vid.addEventListener("canplay", () => vid.paused && vid.play().catch(() => {}), { once: true });
    vid.addEventListener("playing", () => vid.classList.add("on"), { once: true });
    thumb.append(vid);
    hoverState.video = vid;
    vid.play().catch(() => {});
  }, 500);
}

function card(v, coll, i) {
  const pct = v.duration ? Math.min(100, (v.position || 0) / v.duration * 100) : 0;
  const pending = pendingText(v);
  const pick = el("input", { type: "checkbox", class: "pick", "aria-label": t("Select"), checked: lib.picked.has(v.id),
    on: { change: (e) => {
      if (e.target.checked) lib.picked.add(v.id); else lib.picked.delete(v.id);
      renderLibrary();
    } } });
  const canOpen = !!v.media || isRemote(v);
  // open: the whole thumbnail (and the title), as on YouTube; on mouse hover the play button appears
  const open = (e) => {
    if (!canOpen || e.target.closest(".pick")) return;
    setContext({ name: coll.name, coll: coll.id, auto: coll.kind === "playlist" });
    playItem(v.id);
  };
  const thumb = el("div", { class: "thumb" + (canOpen ? " open" : ""), title: canOpen ? t("View@@action") : t("The file's copy isn't in the library yet"),
    on: { click: open, mouseenter: () => hoverPreview(thumb, v), mouseleave: () => hoverPreview(null) } }, pick,
    v.thumb ? el("img", { src: v.thumb, alt: "", loading: "lazy" }) : patternEl(v.id, "fill", 8, 4.5),
    coll.kind === "playlist" ? el("span", { class: "chip solid num", text: String(i + 1) }) : null,
    pending ? el("span", { class: "pending-dl", text: cap(pending) }) : null,
    // bottom right: the language spoken (EN, PT…) and the duration
    v.lang || v.duration ? el("span", { class: "tchips" },
      v.lang ? el("span", { class: "chip lang", text: v.lang.toUpperCase(), title: t("In {lang}", { lang: langName(v.lang) }) }) : null,
      v.duration ? el("span", { class: "chip dur", text: fmtDur(v.duration) }) : null) : null,
    v.audio_only ? el("span", { class: "chip aud", title: t("Only the audio was downloaded") }, icon("music"), t("Audio only")) : null,
    pct > 1 ? el("div", { class: "prog" }, Object.assign(el("i"), { style: `width:${pct}%` })) : null,
    v.media ? progressRing(jobOf(v.id) && jobOf(v.id).state !== "done" ? jobOf(v.id) : v.progress) : null,
    canOpen ? playDisc(downloadPct(v)) : null);
  const sub = [v.channel, { youtube: "YouTube", link: "Dropbox" }[v.source] || t("file")].filter(Boolean).join(" · ");
  const job = jobOf(v.id);
  const acts = [
    // no «View» or «Continue»: the whole card opens it (as on video platforms); here, what can be
    // done according to its state and, on the right, export
    canDownload(v) ? btn(t("Download without opening"), { icon: "download", variant: "ghost", cls: "icon", title: t("Download without opening"),
      onClick: () => downloadOnly(v) }) : null,
    canProcess(v) ? btn(t("Process"), { icon: "spark", variant: "ghost", cls: "import-only", title: t("Translate and dub in the background"),
      onClick: () => send({ type: "queue_add", video: v.id }) }) : null,
    v.audio_only && isRemote(v) ? btn(fetchLabel(job) || t("Download video"), { icon: "film", variant: "ghost", cls: "import-only act-fetch",
      disabled: !!fetchLabel(job),
      title: t("Only the audio was downloaded. Download the full video without translating it again"),
      onClick: () => send({ type: "queue_video", videos: [v.id] }) }) : null,
    el("span", { class: "grow" }),
    // «⋯»: the same right-click menu (there «Remove from collection» is read by its name; an «X» alone was
    // confused with canceling a process)
    btn(t("More options"), { icon: "dots", variant: "ghost", cls: "icon", title: t("More options"),
      onClick: (e) => { e.stopPropagation(); openMenu(videoMenu(v, coll), e.currentTarget.getBoundingClientRect()); } }),
    btn(t("Export"), { icon: "download", variant: "ghost", cls: "icon", title: t("Export (video, audio, subtitles…)"), onClick: () => openExport([v.id]) }),
  ].flat().filter(Boolean);
  const card = el("article", { class: "card" + (lib.picked.has(v.id) ? " picked" : "") + (pending ? " pending" : "") + (canOpen ? " open" : ""),
    "data-id": v.id, "data-coll": coll.id, tabIndex: canOpen ? 0 : null,
    on: {
      // a click anywhere opens it, except on its buttons and the selection checkbox
      click: (e) => { if (!e.target.closest("button, a, input, .thumb, h3")) open(e); },
      keydown: (e) => { if (e.key === "Enter" && e.target === e.currentTarget) open(e); },
    } }, thumb,
    el("div", { class: "meta" }, el("h3", { class: canOpen ? "open" : "", text: v.title || v.id, on: { click: open } }), el("p", { text: sub })),
    progressBar(v),
    acts.length ? el("div", { class: "actions" }, ...acts) : null);
  return card;
}

// center of the thumbnail: play, or a ring with the progress while downloading
// not downloaded yet (YouTube) and not downloading right now: it can be downloaded without opening it
const canDownload = (v) => !v.media && isRemote(v) && downloadPct(v) === null && document.body.classList.contains("can-import");
function downloadOnly(v) {
  send({ type: "queue_add", video: v.id, front: true, download_only: true });
  toast(t("It will download and stay in the library without opening"), "ok");
}

// only a download's progress goes over the thumbnail; the play button doesn't (the one below already says «View»)
function playDisc(dl) {
  return dl === null
    ? null
    : el("span", { class: "play dl", style: `--p:${dl}`, title: t("Downloading {pct} %", { pct: dl }) }, el("b", { text: `${dl}%` }));
}

// download progress of a video with no copy (the queue or on opening it); null if not downloading
function downloadPct(v) {
  if (v.media) return null;
  const d = state.downloads[v.id.slice(3)] || jobOf(v.id)?.dl;
  if (!d) return null;
  // video and audio are downloaded separately: they share the bar; merging and preparing is the end
  return d.stage === "video" ? Math.round(d.pct * 0.85) : d.stage === "audio" ? 85 + Math.round(d.pct * 0.1)
    : d.stage === "searching" ? 0 : 97;
}

function playFromLibrary(v) {
  const resume = v.position > 5 && v.position < (v.duration || 0) - 10 ? v.position : 0;
  loadVideo(v.media, v.id, v.title, v.audio, { fromLibrary: true, position: resume, keepContext: true });
  setView("player");
}

// opens a video from the current collection (if it's from a playlist and isn't
// downloaded, it is downloaded first and opened when done)
function playItem(id) {
  const v = lib.videos[id];
  if (!v) return;
  if (v.media) return playFromLibrary(v);
  if (isRemote(v)) {
    lib.openWhenReady = id;
    send({ type: "queue_add", video: id, front: true });
    toast(t("It will open when the download finishes"), "ok");
  }
}

function canProcess(v) {
  const job = jobOf(v.id);
  const inQueue = job && (job.state === "queued" || job.state === "processing");
  return (!!v.media || isRemote(v)) && !inQueue && (!v.progress || v.progress.dub < 0.97);
}

/* ------------------------------------------------------------ next */
function setContext(ctx) { lib.ctx = ctx; }

function contextItems() {
  const c = lib.ctx;
  if (!c) return [];
  if (c.coll) return (lib.collections.find((x) => x.id === c.coll) || { items: c.items || [] }).items;
  return c.items || [];
}

// open video of which only the audio was downloaded: «Download video» on its bar (and on right click)
const needsVideo = (v) => !!v && v.audio_only && isRemote(v);
// text of a button at work: «Downloading video 42%» (or waiting, if it hasn't started yet)
function fetchLabel(j) {
  if (!j?.fetch_video) return null;
  if (!j.dl) return t("Waiting to download");
  const pct = j.dl.stage === "video" ? Math.round(j.dl.pct * 0.9) : j.dl.stage === "audio" ? 90 + Math.round(j.dl.pct * 0.08) : 99;
  return t("Downloading video {pct} %", { pct });
}
// button at work: with the narrow bar (icons only) it still shows the short form (the percentage)
function setWorking(b, label) {
  b.classList.toggle("working", !!label);
  b.dataset.short = label ? ((label.match(/\d+ %/) || ["…"])[0]) : "";
}
function syncFetchBtn() {
  const b = $("#fetch-video");
  const v = lib.videos[state.videoId];
  b.hidden = !needsVideo(v);
  if (b.hidden) return;
  const label = fetchLabel(jobOf(v.id));
  setBtn(b, label || t("Download video"), "film");
  b.disabled = !!label;
  setWorking(b, label);
}
// «Export» of the open video: «Exporting 40%» while it is being built
function syncExportBtn() {
  const b = $("#export-btn");
  const x = state.videoId && lib.exports.find((e) => (e.videos || []).includes(state.videoId) && !["done", "error"].includes(e.state));
  const label = x ? (x.state === "exporting" ? t("Exporting {pct} %", { pct: x.pct || 0 }) : t("Waiting to export")) : "";
  setBtn(b, label || t("Export"), "download");
  b.disabled = !!x;
  setWorking(b, label);
}
function fetchVideo(id) {
  send({ type: "queue_video", videos: [id] });
  toast(t("Full video added to the download queue. The translation is kept."), "ok");
  const b = $("#fetch-video");
  setBtn(b, t("Waiting to download"), "film");
  b.disabled = true;
}
$("#fetch-video").addEventListener("click", () => state.videoId && fetchVideo(state.videoId));

function renderUpNext(scroll) {
  const items = contextItems().filter((id) => lib.videos[id]);
  const has = items.length > 1;
  updateSideTabs();
  if (!has) return;
  if (lib.showUpNext) { lib.showUpNext = false; setSideTab("upnext"); return; }
  const ol = $("#upnext");
  const pl = lib.ctx.coll && lib.collections.find((x) => x.id === lib.ctx.coll)?.kind === "playlist";
  const frag = document.createDocumentFragment();
  frag.append(el("li", { class: "head", text: pl ? t("Playlist · {name}", { name: lib.ctx.name }) : lib.ctx.name }));
  items.forEach((id, i) => {
    const v = lib.videos[id];
    const now = id === state.videoId;
    const info = [fmtDur(v.duration), cap(pendingText(v)) || (v.progress && v.progress.dub >= 0.97 ? (translatesV(v) ? t("Ready in {lang}", { lang: langName(targetLang()) }) : t("Transcribed")) : "")]
      .filter(Boolean).join(" · ");
    frag.append(el("li", { class: now ? "now" : "", "data-id": id, on: { click: () => { if (!now) playItem(id); } } },
      el("span", { class: "n", text: String(i + 1) }),
      el("div", { class: "qthumb" }, v.thumb ? el("img", { src: v.thumb, alt: "", loading: "lazy" }) : null),
      el("div", {}, el("strong", { text: v.title || id }), el("small", { text: info }))));
  });
  const top = ol.scrollTop;
  ol.replaceChildren(frag);
  ol.scrollTop = top;
  if (scroll) ol.querySelector("li.now")?.scrollIntoView({ block: "center" });
}

function playNextInContext() {
  if (!lib.ctx || prefs.autoplay_next === false) return;  // Settings → Video
  const items = contextItems();
  const i = items.indexOf(state.videoId);
  if (i >= 0 && i + 1 < items.length) playItem(items[i + 1]);
}

/* ------------------------------------------------------------ playlists */
function playlistAdded(m) {
  toast(t("Playlist “{name}” added: {n} videos in the queue.", { name: m.name, n: m.count }), "ok");
  lib.sel = m.coll;
  lib.picked.clear();
  if (currentView() !== "player") setView("library");  // watching a video: don't leave it
}

/* ------------------------------------------------------------ extra local files */
// Copies a file to the library (with duration and thumbnail) and sends it to the queue.
function importLocal(file, id) {
  if (lib.videos[id]?.media) return;
  const url = URL.createObjectURL(file);
  const probe = document.createElement("video");
  probe.preload = "metadata";
  probe.muted = true;
  probe.src = url;
  probe.addEventListener("loadedmetadata", () => {
    send({ type: "lib_register", id, title: file.name, duration: probe.duration, source: "file" });
    fetch(`/api/upload/${id}?name=${encodeURIComponent(file.name)}&lib=${vaults.current || ""}`, { method: "PUT", body: file })
      .then(() => {
        if (prefs.import_mode !== "download") send({ type: "queue_add", video: id });
        send({ type: "library" });
      })
      .catch(() => {});
    makeThumb(url, id);
  }, { once: true });
}

/* ------------------------------------------------------------ background queue */
function queueUpdate(m) {
  const prev = new Map(lib.queue.jobs.map((j) => [j.id, j]));
  for (const j of m.jobs) {
    const p = prev.get(j.id);
    if (!p) continue;
    const title = lib.videos[j.id]?.title || j.id;
    // couldn't be downloaded (private, members only, asks for an account…): say so instead of staying silent in the queue
    if (p.state !== "error" && j.state === "error") toast(t("“{title}”: {error}", { title, error: j.error || t("couldn't be processed") }), "warn");
    else if (!p.downloaded && j.downloaded) notifyLater("downloaded", title);
  }
  // what finished leaves the queue (vt/processor.py, `done`): announced once, here
  for (const d of m.done || []) {
    if (!prev.has(d.id)) continue;
    notifyLater(d.state === "done" ? "translated" : "downloaded", lib.videos[d.id]?.title || d.id);
  }
  const busy = (jobs) => jobs.some((j) => j.state === "queued" || j.state === "processing");
  if (busy(lib.queue.jobs) && !busy(m.jobs) && (m.jobs.length || m.done?.length)) notifyUser(t("Queue complete"), t("All pending items were processed."));
  const before = lib.queue.jobs.map((j) => j.id + j.state + j.downloaded).join();
  delete m.done;
  lib.queue = m;
  // when a job finishes or changes, refresh the cards' progress
  if (before !== m.jobs.map((j) => j.id + j.state + j.downloaded).join()) send({ type: "library" });
  renderQueuePanel();
  renderPower();
  if (m.jobs.some((j) => j.dl || j.state === "processing")) { refreshCards(); renderUpNext(); }
  syncFetchBtn();
}

// Queue panel (like the browser's downloads): exports, downloads, what is processing now and what
// is waiting. What finishes leaves on its own (it stays in the library); what failed stays with its error.
// There is only one queue (one GPU, one order), but each library sees its own: the panel and the
// number show the open library; the Queue screen lets you see another one or all.
lib.qlib = null;  // null: the open one · "all": all · id: one in particular
function jobsOf(which) {
  const jobs = lib.queue.jobs;
  if (which === "all" || typeof vaults === "undefined" || vaults.list.length < 2) return jobs;
  const id = which || vaults.current;
  return jobs.filter((j) => (j.lib || "principal") === id);
}
const queueJobs = () => jobsOf(lib.qlib);

function renderQueuePanel() {
  const q = lib.queue;
  const mine = jobsOf(null);
  const active = mine.filter((j) => j.state === "queued" || j.state === "processing");
  const nDown = Object.keys(state.downloads).length;
  const nExp = lib.exports.filter((x) => x.state !== "done" && x.state !== "error").length;
  const badge = $("#queue-badge");
  badge.textContent = String(active.length + nDown + nExp);
  badge.hidden = !(active.length + nDown + nExp);
  $("#queue-btn").classList.toggle("busy", nDown > 0 || nExp > 0 || state.power === "loading"
    || q.jobs.some((j) => j.state === "processing" || j.dl));
  const running = q.jobs.find((j) => j.state === "processing");
  const blocked = q.blocked_until ? Math.max(1, Math.ceil((q.blocked_until * 1000 - Date.now()) / 60000)) : 0;
  const downloading = q.jobs.find((j) => j.dl);
  $("#queue-state").textContent = cap(blocked ? t("downloads on hold · YouTube asked for verification · {n} min", { n: blocked })
    : q.paused
    ? (running && running.watching ? t("queue stopped · processing the current video") : t("queue stopped"))
    : running ? t("processing") : downloading ? (q.careful ? t("downloading · careful mode") : t("downloading"))
    : state.power === "loading" ? t("preparing the models")
    : active.length ? t("waiting") : t("no jobs"));
  setBtn($("#queue-toggle"), q.paused ? t("Resume all") : t("Stop all"), q.paused ? "resume" : "stop");
  $("#queue-toggle").title = q.paused ? t("Resume downloads and queue processing") : t("Stop downloads and queue processing");
  $("#queue-clear").hidden = !q.jobs.some((j) => j.state === "error")
    && !lib.exports.some((x) => x.state === "done" || x.state === "error");
  const ul = $("#queue-list");
  ul.replaceChildren();
  // exports
  if (lib.exports.length) ul.append(el("li", { class: "qsec", text: t("Export") }));
  for (const x of lib.exports) ul.append(exportItem(x));
  // YouTube downloads in progress (on opening a link): each stage visible
  const downloads = Object.values(state.downloads);
  if (lib.exports.length && (downloads.length || q.jobs.length)) ul.append(el("li", { class: "qsec", text: t("Translate") }));
  for (const d of downloads) {
    const idx = DOWNLOAD_STEPS.findIndex(([k]) => k === d.stage);
    const steps = el("div", { class: "steps" }, ...DOWNLOAD_STEPS.map(([k, text], i) =>
      el("span", { class: i < idx ? "done" : i === idx ? "now" : "", text })));
    const pct = d.stage === "video" || d.stage === "audio" ? d.pct : idx >= 3 ? 100 : 0;
    ul.append(el("li", { class: "qitem run" },
      el("div", { class: "qthumb" }),
      el("div", { class: "qbody" },
        el("strong", { text: d.title || t("YouTube video") }),
        steps,
        meter(pct),
        el("small", { text: downloadText(d) })),
      el("div", { class: "qactions" })));
  }
  if (!mine.length && !downloads.length && !lib.exports.length) ul.append(qEmpty("queue", t("Nothing in the queue"),
    t("Videos you import into this library will show up here with their progress.")));
  // the jobs, in status order (what is downloading, first); the rest on the Queue screen
  const jobs = orderedJobs(null, mine);
  for (const j of jobs.slice(0, 50)) ul.append(jobItem(j));
  if (jobs.length > 50) ul.append(el("li", { class: "empty-row", text: t("And {n} more in “See all”", { n: jobs.length - 50 }) }));
  const others = q.jobs.length - mine.length;
  if (others > 0) ul.append(el("li", { class: "empty-row" }, btn(t("{n} in other libraries", { n: others }), { size: "xs", variant: "ghost",
    icon: "queue", onClick: () => { closeQueue(); lib.qlib = "all"; setView("queue"); } })));
  if (currentView() === "queue") renderQueueScreen();
  syncFetchBtn();
}

/* ------------------------------------------------------------ queue: order and items */
const JOB_ORDER = { downloading: 0, processing: 1, queued: 2, error: 3 };
const jobKind = (j) => (j.dl ? "downloading" : j.fetch_video ? "queued" : j.state);
function orderedJobs(kind = null, base = null) {
  const q = base || queueJobs();
  const list = kind ? q.filter((j) => jobKind(j) === kind) : q.slice();
  // stable: within each status the queue order is kept (what gets done first is already ahead)
  return list.map((j, i) => [j, i]).sort((a, b) => (JOB_ORDER[jobKind(a[0])] ?? 9) - (JOB_ORDER[jobKind(b[0])] ?? 9) || a[1] - b[1])
    .map(([j]) => j);
}

function jobLabel(j, v) {
  const q = lib.queue;
  const dl = !j.downloaded && j.state !== "done" && j.state !== "error";
  const pct = dl ? (j.dl?.pct || 0) : Math.round(j.dub * 100);
  const label = j.held && !j.watching && j.state !== "done" && j.state !== "error" ? (pct ? t("stopped · {pct} %", { pct }) : t("stopped"))
    : j.fetch_video && !j.dl ? (q.blocked_until ? t("video on hold · YouTube asked for verification") : t("waiting for the video download"))
    : j.state === "done" ? t("ready")
    : j.state === "error" ? t("error")
    : j.state === "downloaded" ? (transcribeMode() ? t("downloaded · not transcribed") : t("downloaded · not translated"))
    : j.dl ? dlText(j.dl)
    : dl && j.retry_at ? t("download error · will retry in a few minutes")
    : dl && q.blocked_until ? t("waiting · YouTube asked for verification")
    : dl ? pendingText(v) || t("not downloaded")
    : j.state === "processing" ? t("processing · {pct} %", { pct })
    : j.prio ? t("next") : t("waiting");
  return { pct, text: cap(j.error || label) };
}

// Can it be stopped or done first? (what failed is no longer in progress)
const jobActive = (j) => j.state === "queued" || j.state === "processing" || !!j.dl || !!j.fetch_video;

// Open a job's video (from its title or right click)
function openJob(j, v) {
  closeQueue();
  if (j.lib && j.lib !== vaults.current) return playAcross(v.id, j.lib);  // from another library
  const pl = playlistOf(j.id);
  if (pl) setContext({ name: pl.name, coll: pl.id, auto: true });
  playItem(v.id);
}

// Queue actions on a video: stop or resume, do first and remove. Watching the video is not a button
// (a play icon next to «waiting» was confused with resuming the queue): it is opened from its title.
function jobItem(j) {
  const v = videoInfo(j.id) || { id: j.id, title: j.id };
  const { pct, text } = jobLabel(j, v);
  // from another library: shows with its badge
  const away = j.lib && j.lib !== vaults.current ? vaultById(j.lib) : null;
  const canOpen = !!v.media || isRemote(v);
  return el("li", { class: "qitem" + (j.state === "processing" || j.dl ? " run" : "") + (j.held ? " held" : ""), "data-id": j.id },
    el("div", { class: "qthumb" }, v.thumb ? el("img", { src: v.thumb, alt: "", loading: "lazy" }) : null),
    el("div", { class: "qbody" },
      el("strong", { text: v.title || j.id, class: canOpen ? "open" : "", title: canOpen ? t("Open the video") : null,
        on: canOpen ? { click: () => openJob(j, v) } : {} }),
      meter(pct),
      el("small", {}, away ? vaultBadge(away, "xs") : null, away ? `${away.name} · ${text}` : text)),
    el("div", { class: "qactions" },
      j.state === "error" ? btn(t("Try again"), { icon: "resume", size: "xs", cls: "import-only", title: t("Put it back in the queue"),
        onClick: () => send({ type: "queue_add", video: j.id }) }) : null,
      jobActive(j) && !j.watching ? btn(j.held ? t("Continue") : t("Stop"), { icon: j.held ? "resume" : "stop", size: "xs", cls: "owner-only",
        title: j.held ? t("Resume the download and processing of this video") : t("Stop the download and processing of this video"),
        onClick: () => send({ type: "queue_hold", video: j.id, held: !j.held }) }) : null,
      j.state === "queued" && !j.prio && !j.watching ? btn(t("Prioritize"), { icon: "first", size: "xs", cls: "import-only",
        title: t("Move this video to the front of the queue"), onClick: () => send({ type: "queue_add", video: j.id, front: true }) }) : null,
      btn(t("Remove from the queue"), { icon: "x", variant: "ghost", size: "xs", cls: "owner-only", title: t("Remove from the queue"),
        onClick: () => send({ type: "queue_remove", video: j.id }) })));
}

/* ------------------------------------------------------------ Queue screen */
// Like the browser's downloads page: statuses on the left (with their count)
// and the list on the right, 100 at a time. Progress is updated in place (without losing clicks).
const QSECTIONS = [["all", t("All@@everything")], ["downloading", t("Downloading")], ["processing", t("Processing")],
  ["queued", t("Queued")], ["error", t("With errors")]];
i18nTrack(QSECTIONS);  // when the language changes, its texts change too (i18n.js)
lib.qsec = "all";
lib.qlimit = 100;

function renderQueueScreen() {
  if (currentView() !== "queue") return;
  const q = lib.queue;
  const all = queueJobs();
  const counts = Object.fromEntries(QSECTIONS.map(([k]) => [k, k === "all" ? all.length : all.filter((j) => jobKind(j) === k).length]));
  const multi = typeof vaults !== "undefined" && vaults.list.length > 1;
  // index
  const nav = $("#qnav");
  const libCounts = multi ? vaults.list.map((v) => jobsOf(v.id).length) : [];
  const navSig = JSON.stringify([lib.qsec, counts, lib.exports.length, lib.qlib, vaults.current, libCounts]);
  if (nav.dataset.sig !== navSig) {
    nav.dataset.sig = navSig;
    nav.replaceChildren(el("h4", { text: t("Queue") }), ...QSECTIONS.filter(([k]) => k === "all" || counts[k]).map(([k, name]) =>
      el("button", { type: "button", class: "item" + (lib.qsec === k ? " active" : ""),
        on: { click: () => { lib.qsec = k; lib.qlimit = 100; renderQueueScreen(); } } },
        el("span", { text: name }), el("span", { text: String(counts[k]) }))));
    if (multi) {  // from which library: the open one (by default), another one or all
      const cur = lib.qlib || vaults.current;
      const pick = (id) => { lib.qlib = id === vaults.current ? null : id; lib.qlimit = 100; $("#qlist").dataset.sig = ""; renderQueueScreen(); };
      nav.append(el("h4", { text: t("Libraries") }),
        ...vaults.list.map((v, i) => el("button", { type: "button", class: "item" + (cur === v.id ? " active" : ""), on: { click: () => pick(v.id) } },
          el("span", {}, vaultBadge(v, "xs"), v.name), el("span", { text: String(libCounts[i]) }))),
        el("button", { type: "button", class: "item" + (cur === "all" ? " active" : ""), on: { click: () => pick("all") } },
          el("span", { text: t("All@@feminine") }), el("span", { text: String(q.jobs.length) })));
    }
    if (lib.exports.length || lib.qsec === "export") {  // the open section doesn't disappear when it empties
      nav.append(el("h4", { text: t("Export") }), el("button", { type: "button", class: "item" + (lib.qsec === "export" ? " active" : ""),
        on: { click: () => { lib.qsec = "export"; renderQueueScreen(); } } },
        el("span", { text: t("Exports") }), el("span", { text: String(lib.exports.length) })));
    }
  }
  // header: status and general actions
  const blocked = q.blocked_until ? Math.max(1, Math.ceil((q.blocked_until * 1000 - Date.now()) / 60000)) : 0;
  const head = $("#qhead");
  const title = (QSECTIONS.find(([k]) => k === lib.qsec) || [, t("Exports")])[1];
  const headSig = JSON.stringify([title, q.paused, blocked, $("#queue-state").textContent, counts.error, lib.exports.length]);
  if (head.dataset.sig !== headSig) {
    head.dataset.sig = headSig;
    head.replaceChildren(
      el("h2", { text: title }),
      el("span", { class: "label", text: $("#queue-state").textContent }),
      el("div", { class: "acts owner-only" },
        btn(q.paused ? t("Resume all") : t("Stop all"), { icon: q.paused ? "resume" : "stop",
          title: q.paused ? t("Resume downloads and queue processing") : t("Stop downloads and queue processing"),
          onClick: () => send({ type: q.paused ? "queue_resume" : "queue_pause" }) }),
        blocked ? btn(t("Retry downloads"), { icon: "download", onClick: () => send({ type: "queue_unblock" }) }) : null,
        counts.error || lib.exports.some((x) => x.state === "done" || x.state === "error") ? btn(t("Clear finished"), { icon: "check", variant: "ghost",
          onClick: () => $("#queue-clear").click() }) : null));
  }
  // list
  const ul = $("#qlist");
  if (lib.qsec === "export") {
    ul.dataset.sig = "export";  // different from any queue list (also from the empty one)
    ul.replaceChildren(...lib.exports.map(exportItem));  // with its buttons (a copy wouldn't bring them)
    if (!lib.exports.length) ul.append(qEmpty("download", t("No exports in progress"),
      t("Export a video, a collection or a selection to see its progress here.")));
    return;
  }
  const jobs = orderedJobs(lib.qsec === "all" ? null : lib.qsec);
  const shown = jobs.slice(0, lib.qlimit);
  const sig = lib.qsec + ":" + shown.map((j) => j.id + jobKind(j) + (j.prio ? "p" : "") + (j.held ? "h" : "") + (j.watching ? "w" : "")).join("|");
  if (ul.dataset.sig === sig) {  // same list: only the progress and the text, in place
    for (const li of ul.querySelectorAll(".qitem[data-id]")) {
      const j = lib.queue.jobs.find((x) => x.id === li.dataset.id);
      if (!j) continue;
      const { pct, text } = jobLabel(j, lib.videos[j.id] || { id: j.id });
      li.querySelector(".meter > i").style.width = `${pct}%`;
      const small = li.querySelector("small");
      if (small.textContent !== text) small.textContent = text;
    }
    return;
  }
  ul.dataset.sig = sig;
  ul.replaceChildren(...shown.map(jobItem));
  if (!shown.length) ul.append(lib.qsec === "all"
    ? qEmpty("queue", t("Nothing in the queue"), t("Videos you import to translate or download will show up here with their progress."))
    : qEmpty("queue", t("No items"), t("Videos in this state will show up here.")));
  if (jobs.length > shown.length) {
    ul.append(el("li", { class: "empty-row" }, btn(t("Show more ({n})", { n: jobs.length - shown.length }), {
      icon: "plus", onClick: () => { lib.qlimit += 100; renderQueueScreen(); } })));
  }
}

// empty list on the Queue screen: the empty state as a list item
const qEmpty = (ic, title, text) => emptyState(ic, title, text, "li");

function openQueue() { renderQueuePanel(); $("#queue-pop").hidden = false; }
function closeQueue() { $("#queue-pop").hidden = true; }
$("#queue-btn").addEventListener("click", (e) => { e.stopPropagation(); $("#queue-pop").hidden ? openQueue() : closeQueue(); });
$("#queue-pop").addEventListener("click", (e) => e.stopPropagation());
// closes on touching anything outside (also «Add» and whatever stops the click); a menu opened from
// the panel doesn't count
document.addEventListener("pointerdown", (e) => {
  if (!e.target.closest(".queue-wrap, .menu, dialog")) closeQueue();
}, true);
$("#queue-full").addEventListener("click", () => { closeQueue(); setView("queue"); });
$("#queue-toggle").addEventListener("click", () => send({ type: lib.queue.paused ? "queue_resume" : "queue_pause" }));
$("#queue-clear").addEventListener("click", () => {
  send({ type: "queue_clear" });
  for (const x of lib.exports) if (x.state === "done" || x.state === "error") send({ type: "export_remove", job: x.id });
});

/* ------------------------------------------------------------ export */
const TEXT_KINDS = ["srt_es", "srt_orig", "txt", "txt_es", "txt_orig", "summary"];  // vt/exporter.py
let exportVideos = [];
let exportFolder = "";  // exported from a channel, collection or playlist: everything in a folder with its name
function openExport(ids, name = "", coll = null) {
  exportVideos = ids.filter((id) => lib.videos[id]);
  exportFolder = coll && coll.kind !== "auto" ? coll.name : "";
  // only the groups there are in the aside: with no collections or no playlists, that option doesn't appear
  for (const b of $("#export-layout").querySelectorAll(".seg")) {
    const kind = { collection: "own", playlist: "playlist" }[b.dataset.layout];
    b.hidden = !!kind && !lib.collections.some((c) => c.kind === kind && c.items.some((i) => exportVideos.includes(i)));
  }
  setExportLayout(exportPref);
  if (!exportVideos.length) return;
  const one = exportVideos.length === 1;
  const first = lib.videos[exportVideos[0]];
  $("#export-title").textContent = one ? first.title || first.id : name || t("{n} videos", { n: exportVideos.length });
  $("#export-sub").textContent = one ? "" : exportToFolder() ? t("{n} videos · in a folder", { n: exportVideos.length }) : t("{n} videos · one .zip file", { n: exportVideos.length });
  $("#export-form").dataset.name = one ? "" : name || "videos";
  // the thumbnail of what is exported (the first one's; with several, how many there are in a corner)
  const thumb = $("#export-thumb");
  thumb.replaceChildren(first.thumb ? el("img", { src: first.thumb, alt: "" }) : patternEl(first.id, "fill", 8, 4.5));
  thumb.classList.toggle("many", !one);
  thumb.dataset.n = one ? "" : String(exportVideos.length);
  updateExportNote();
  $("#export-dlg").showModal();
}
function updateExportNote() {
  const kinds = [...$("#export-form").querySelectorAll("input[name=kind]:checked")].map((x) => x.value);
  $("#export-go").disabled = !kinds.length;
  // the button says how many files come out (with several videos, they go in a folder or a .zip)
  const files = kinds.length * Math.max(1, exportVideos.length);
  setBtn($("#export-go"), files === 1 ? t("Export 1 file") : t("Export {n} files", { n: files }), "download");
  $("#export-audio").hidden = !kinds.some((k) => k.endsWith("_audio"));
  $("#export-video").hidden = !kinds.some((k) => k.endsWith("_video"));
  $("#export-dest").hidden = !(state.access?.local && state.access?.owner);  // a folder on this computer
  $("#export-layout").hidden = exportVideos.length < 2 || !!exportFolder;  // a single one takes no folders
  const vs = exportVideos.map((id) => lib.videos[id]);
  const needDub = kinds.some((k) => k.startsWith("es_"))
    ? vs.filter((v) => translatesV(v) && !(v.progress && v.progress.dub >= 0.99)).length : 0;
  const onlyText = kinds.every((k) => TEXT_KINDS.includes(k));
  const needDl = onlyText ? 0 : vs.filter((v) => !v.media).length;
  const needText = !needDub && kinds.some((k) => TEXT_KINDS.includes(k))
    ? vs.filter((v) => !(v.progress && v.progress.asr >= 0.99)).length : 0;
  const parts = [];
  if (needDl) parts.push(exportVideos.length === 1 ? t("it downloads first") : t("{n} download first", { n: needDl }));
  const audioOnly = kinds.some((k) => k.endsWith("_video")) ? vs.filter((v) => v.audio_only).length : 0;
  if (audioOnly) parts.push(exportVideos.length === 1 ? t("the full video downloads first")
    : t("{n} without the full video download first", { n: audioOnly }));
  if (needText) parts.push(exportVideos.length === 1 ? t("it exports when the transcript is done")
    : t("{n} export when the transcript is done", { n: needText }));
  if (needDub) parts.push(exportVideos.length === 1 ? t("it exports when the dubbing is done")
    : t("{n} export when the dubbing is done", { n: needDub }));
  const needSum = kinds.includes("summary") ? vs.filter((v) => !v.summarized).length : 0;
  if (needSum) parts.push(exportVideos.length === 1 ? t("the summary is generated before exporting")
    : t("{n} without a summary are summarized before exporting", { n: needSum }));
  // what shrinks most with quality: the standalone audio (≈ kbps × 0.45 MB per hour)
  const nAudio = kinds.filter((k) => k.endsWith("_audio")).length;
  const secs = vs.reduce((n, v) => n + (v.duration || 0), 0);
  if (nAudio && secs) parts.push(t("audio ≈ {size}", { size: fmtBytes(nAudio * secs * AUDIO_KBPS[exportAudio][exportQuality] * 125) }));
  $("#export-note").textContent = parts.join(" · ");
  $("#export-note").textContent = $("#export-note").textContent.replace(/^./, (c) => c.toUpperCase());
}
$("#export-form").addEventListener("change", updateExportNote);
// format and quality of the standalone audio (translated and original), video quality and folder where
// it is saved; remembered in this browser (vt/exporter.py: AUDIO_CODEC, VIDEO_HEIGHT)
const AUDIO_KBPS = { m4a: { high: 160, medium: 96, low: 64 }, mp3: { high: 192, medium: 128, low: 64 },
  opus: { high: 128, medium: 64, low: 32 } };
let exportAudio = "m4a", exportQuality = "high", exportVideoQ = "original";
const rememberExport = (k, v) => { try { localStorage.setItem(k, v); } catch {} };
const recallExport = (k) => { try { return localStorage.getItem(k) || ""; } catch { return ""; } };
function syncExportOpts() {
  const seg = (row, key, value) => { for (const b of $(row).querySelectorAll(".seg")) b.classList.toggle("on", b.dataset[key] === value); };
  seg("#export-fmt", "fmt", exportAudio);
  seg("#export-quality", "q", exportQuality);
  seg("#export-video", "v", exportVideoQ);
  for (const s of $("#export-form").querySelectorAll(".audio-fmt")) s.textContent = exportAudio === "opus" ? "Opus" : exportAudio.toUpperCase();
  const folder = $("#export-dest-folder");
  // the fixed folder (Settings › Export): its last two parts (the whole path on mouse hover)
  const dir = prefs.export_dir || "";
  setBtn(folder, dir ? shortPath(dir) : t("Choose folder"), "folder");
  folder.title = dir;
  seg("#export-dest", "dest", prefs.export_ask === "folder" && dir ? "folder" : "ask");
  // to a folder, several files go loose (no .zip), in a folder named after what was exported
  if (exportVideos.length > 1) $("#export-sub").textContent = exportToFolder() ? t("{n} videos · in a folder", { n: exportVideos.length }) : t("{n} videos · one .zip file", { n: exportVideos.length });
  updateExportNote();
}
// where to save (owner only, on this computer): ask with the Windows dialog when exporting, or the fixed
// folder. It is the Export preference: changing it here changes it there. From another computer, it is downloaded
const exportToFolder = () => !!(state.access?.local && state.access?.owner);
const shortPath = (p) => p.split(/[\\/]/).filter(Boolean).slice(-2).join("\\");
exportAudio = AUDIO_KBPS[recallExport("vt-export-audio")] ? recallExport("vt-export-audio") : "m4a";
exportQuality = AUDIO_KBPS.m4a[recallExport("vt-export-quality")] ? recallExport("vt-export-quality") : "high";
exportVideoQ = ["480p", "360p"].includes(recallExport("vt-export-video")) ? recallExport("vt-export-video") : "original";
syncExportOpts();
$("#export-fmt").addEventListener("click", (e) => {
  const b = e.target.closest(".seg");
  if (b) { exportAudio = b.dataset.fmt; rememberExport("vt-export-audio", exportAudio); syncExportOpts(); }
});
$("#export-quality").addEventListener("click", (e) => {
  const b = e.target.closest(".seg");
  if (b) { exportQuality = b.dataset.q; rememberExport("vt-export-quality", exportQuality); syncExportOpts(); }
});
$("#export-video").addEventListener("click", (e) => {
  const b = e.target.closest(".seg");
  if (b) { exportVideoQ = b.dataset.v; rememberExport("vt-export-video", exportVideoQ); syncExportOpts(); }
});
$("#export-dest").addEventListener("click", (e) => {
  const b = e.target.closest(".seg");
  if (!b) return;
  // «Choose folder» (or the one already chosen, again): the Windows dialog; the server saves it in Settings
  if (b.dataset.dest === "folder" && (!prefs.export_dir || prefs.export_ask === "folder")) return send({ type: "export_pick_folder" });
  setPref("export_ask", b.dataset.dest === "folder" ? "folder" : "ask");
  syncExportOpts();
});
function exportFolderPicked() { syncExportOpts(); }
// .zip folders (from All, Recent or a search), like the aside's groups; remembered in this browser
let exportLayout = "channel", exportPref = "channel";  // the one in use · the chosen one (if that group isn't there, Channels)
function setExportLayout(v) {
  exportLayout = ["flat", "collection", "playlist"].includes(v) ? v : "channel";
  if ($(`#export-layout .seg[data-layout="${exportLayout}"]`)?.hidden) exportLayout = "channel";
  for (const b of $("#export-layout").querySelectorAll(".seg")) b.classList.toggle("on", b.dataset.layout === exportLayout);
}
try { exportPref = localStorage.getItem("vt-export-layout") || "channel"; } catch {}
setExportLayout(exportPref);
$("#export-layout").addEventListener("click", (e) => {
  const b = e.target.closest(".seg");
  if (!b) return;
  setExportLayout(exportPref = b.dataset.layout);
  try { localStorage.setItem("vt-export-layout", exportPref); } catch {}
});
$("#export-dlg").addEventListener("close", () => {
  if ($("#export-dlg").returnValue !== "ok") return;
  const kinds = [...$("#export-form").querySelectorAll("input[name=kind]:checked")].map((x) => x.value);
  if (kinds.length) send({ type: "export", videos: exportVideos, kinds, name: $("#export-form").dataset.name, audio: exportAudio,
    quality: exportQuality, video: exportVideoQ,
    layout: exportVideos.length < 2 ? "flat" : exportFolder ? "folder" : exportLayout, folder: exportFolder });
});
$("#export-btn").addEventListener("click", () => { if (state.videoId) openExport([state.videoId]); });
// the dialog with a single type checked (e.g. «Export the summary» from its menu)
function checkOnlyKind(kind) {
  for (const x of $("#export-form").querySelectorAll("input[name=kind]")) x.checked = x.value === kind;
  updateExportNote();
}

function exportStarted(id) {
  lib.mine.add(id);
  openQueue();
}
function exportsUpdate(m) {
  lib.exports = m.jobs;
  syncExportBtn();
  for (const x of m.jobs) {
    // what this tab asked for is downloaded on its own when done
    if (x.state === "done" && lib.mine.has(x.id) && !lib.delivered.has(x.id)) {
      lib.delivered.add(x.id);
      if (!x.path) download(x);
      toast(x.skipped ? (x.skipped === 1 ? t("Export ready: {name} · 1 couldn't be exported (see skipped.txt)", { name: x.name })
          : t("Export ready: {name} · {n} couldn't be exported (see skipped.txt)", { name: x.name, n: x.skipped }))
        : t("Export ready: {name}", { name: x.name }), "ok", x.path ? { label: t("Show in Explorer"), onClick: () => revealExport(x) } : undefined);
      notifyUser(t("Export ready"), x.name);
    }
    if (x.state === "error" && lib.mine.has(x.id) && !lib.delivered.has(x.id)) {
      lib.delivered.add(x.id);
      toast(t("Couldn't export “{name}”: {error}", { name: x.name, error: x.error }));
      notifyUser(t("Couldn't export"), x.name);
    }
  }
  renderQueuePanel();
}
function revealExport(x) {
  send({ type: "export_reveal", job: x.id });
}
function download(x) {
  const a = el("a", { href: x.url, download: "" });
  document.body.append(a);
  a.click();
  a.remove();
}

/* ------------------------------------------------------------ save to collection */
function renderSaveList() {
  const ul = $("#save-list");
  ul.replaceChildren();
  const own = lib.collections.filter((c) => c.kind === "own");
  for (const c of own) {
    const box = el("input", { type: "checkbox", checked: c.items.includes(state.videoId),
      on: { change: (e) => send({ type: "coll_toggle", coll: c.id, video: state.videoId, on: e.target.checked }) } });
    ul.append(el("li", {}, el("label", {}, box, el("span", { text: c.name }))));
  }
  if (!own.length) ul.append(emptyState("bookmark", t("You have no collections yet"), t("Type a name below to create the first one."), "li"));
}
function openSave() { renderSaveList(); $("#save-pop").hidden = false; }
function closeSave() { $("#save-pop").hidden = true; }
$("#save").addEventListener("click", (e) => { e.stopPropagation(); $("#save-pop").hidden ? openSave() : closeSave(); });
$("#save-pop").addEventListener("click", (e) => e.stopPropagation());
document.addEventListener("click", closeSave);
$("#save-new").addEventListener("submit", (e) => {
  e.preventDefault();
  const name = $("#save-name").value.trim();
  if (name && state.videoId) send({ type: "coll_create", name, video: state.videoId });
  $("#save-name").value = "";
});

/* ------------------------------------------------------------ record on opening */
// Called by loadVideo: records the video and, if it's a local file, uploads a copy
// and its thumbnail so it can be watched again from the library.
function libOnOpen({ id, name, file, fromLibrary, position, keepContext }) {
  const known = !!lib.videos[id];
  const pl = playlistOf(id);
  if (!fromLibrary && !known && !pl) lib.promptSave = true;
  // "Next": the collection it was opened from; if none, its playlist
  if (!keepContext && lib.keepCtxFor !== id) {
    lib.ctx = pl ? { name: pl.name, coll: pl.id, auto: true } : null;
  }
  lib.keepCtxFor = null;
  lib.resynced = null;
  renderUpNext(true);
  // the previous video's pending notice (if it never loaded) doesn't apply to this one
  if (lib.onMeta) vEn.removeEventListener("loadedmetadata", lib.onMeta);
  vEn.addEventListener("loadedmetadata", lib.onMeta = function once() {
    vEn.removeEventListener("loadedmetadata", once);
    lib.onMeta = null;
    if (state.videoId !== id) return;
    if (position) vEn.currentTime = position;
    // noting it in the library (duration, source) is for whoever can import; a guest who only watches just watches
    if (canImport()) send({ type: "lib_register", id, title: name, duration: vEn.duration,
      source: file ? "file" : id.startsWith("yt_") ? "youtube" : id.startsWith("lk_") ? "link" : "file" });
    if (file) {
      if (!lib.videos[id]?.media) {
        fetch(`/api/upload/${id}?name=${encodeURIComponent(file.name)}&lib=${vaults.current || ""}`, { method: "PUT", body: file })
          .then(() => send({ type: "library" })).catch(() => {});
      }
      if (!lib.videos[id]?.thumb) makeThumb(URL.createObjectURL(file), id);
    }
  });
}

function makeThumb(src, id) {
  // frame at 10% of the video (30 s max), in a separate <video>
  const v = document.createElement("video");
  v.muted = true;
  v.preload = "auto";
  v.src = src;
  v.addEventListener("loadedmetadata", () => { v.currentTime = Math.min(30, (v.duration || 10) * 0.1); });
  v.addEventListener("seeked", () => {
    const c = document.createElement("canvas");
    c.width = 480;
    c.height = Math.round(480 * (v.videoHeight / v.videoWidth || 9 / 16));
    c.getContext("2d").drawImage(v, 0, 0, c.width, c.height);
    c.toBlob((b) => b && fetch(`/api/thumb/${id}?lib=${vaults.current || ""}`, { method: "PUT", body: b }).then(() => send({ type: "library" })),
      "image/jpeg", 0.82);
  }, { once: true });
}

setView("library");
renderUpNext();

/* ------------------------------------------------------------ thumbnail */
$("#mini-back").addEventListener("click", (e) => { e.stopPropagation(); setView("player"); });
$("#mini-close").addEventListener("click", (e) => {
  e.stopPropagation();
  vEn.pause();
  send({ type: "unwatch" });
  lib.mini = false;
  document.body.classList.remove("mini");
});


/* ------------------------------------------------------------ search: videos, what is said and collections */
let searchTimer = null;
$("#lib-q").addEventListener("input", () => {
  clearTimeout(searchTimer);
  const q = $("#lib-q").value.trim();
  if (q.length < 2) { if (!q) closeSearch(true); return; }
  searchTimer = setTimeout(() => send({ type: "search", q }), 350);
});
$("#lib-search").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("#lib-q").value.trim();
  if (q.length >= 2) send({ type: "search", q });
});
$("#lib-q").addEventListener("keydown", (e) => { if (e.key === "Escape") closeSearch(true); });
document.addEventListener("keydown", (e) => {
  if (e.key === "/" && currentView() === "library" && !e.target.closest("input, textarea, dialog")) {
    e.preventDefault();
    $("#lib-q").focus();
  }
});

function searchResults(m) {
  if (m.q.trim() !== $("#lib-q").value.trim()) return;  // arrived late: something else has been typed
  lib.search = m;
  lib.sel = lib.sel || "recent";
  renderLibrary();
}
function closeSearch(render = false) {
  if (!lib.search && !render) return;
  lib.search = null;
  if (render) { $("#lib-q").value = ""; lib.shelfSig = ""; renderLibrary(); }
}

// text with the match marked (underlined, without marker-style highlighting)
function markMatch(text, q) {
  const norm = (t) => t.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
  const i = norm(text).indexOf(norm(q));
  if (i < 0) return document.createTextNode(text);
  return el("span", {}, text.slice(0, i), el("b", { class: "match", text: text.slice(i, i + q.length) }), text.slice(i + q.length));
}

function openAt(v, t) {
  if (!v?.media) return playItem(v.id);
  setContext(null);
  loadVideo(v.media, v.id, v.title, v.audio, { fromLibrary: true, position: Math.max(0, t - 1), keepContext: true });
  setView("player");
}

// what matches in the open library (without going to the server): video titles and channels, and
// collections (own, playlists, categories and channels)
function searchLibrary(q) {
  const norm = (t) => (t || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
  const n = norm(q);
  const videos = Object.values(lib.videos).filter((v) => norm(v.title).includes(n) || norm(v.channel).includes(n))
    .sort((a, b) => (b.opened || b.added || 0) - (a.opened || a.added || 0));
  const colls = lib.collections.filter((c) => c.items?.length && norm(c.name).includes(n));
  return { videos, colls };
}

function renderSearch() {
  const m = lib.search;
  const found = searchLibrary(m.q);
  const lines = m.total;
  const head = $("#shelf-head");
  head.classList.remove("has-banner");
  const count = [found.videos.length && (found.videos.length === 1 ? t("1 video") : t("{n} videos", { n: found.videos.length })),
    lines && (lines === 1 ? t("1 phrase") : t("{n} phrases", { n: lines })),
    found.colls.length && (found.colls.length === 1 ? t("1 collection") : t("{n} collections", { n: found.colls.length }))].filter(Boolean).join(" · ");
  head.replaceChildren(
    el("div", { class: "sh-title" }, el("h2", { text: t("Results for “{q}”", { q: m.q }) }),
      el("small", { text: count || t("no matches") })),
    el("div", { class: "acts" }, btn(t("Close search"), { icon: "x", variant: "ghost", onClick: () => closeSearch(true) })));
  const grid = $("#grid");
  grid.classList.add("results");
  grid.replaceChildren();
  if (!m.results.length && !found.videos.length && !found.colls.length) {
    grid.append(emptyState("search", t("No matches"), t("No videos, collections, channels, transcripts or comments match. Try another word.")));
    return;
  }
  const group = (title, ...content) => el("section", { class: "res-group" }, el("h3", { text: title }), ...content);
  if (found.videos.length) {
    grid.append(group(t("Videos"), el("div", { class: "res-cards" }, ...found.videos.slice(0, 12).map((v, i, all) =>
      card(v, { id: "", name: t("Search “{q}”", { q: m.q }), kind: "search", items: all.map((x) => x.id) }, i)))));
  }
  if (found.colls.length) {
    grid.append(group(t("Collections and channels"), el("div", { class: "res-colls" }, ...found.colls.slice(0, 24).map((c) =>
      el("button", { type: "button", class: "res-coll", on: { click: () => goColl(c.id) } },
        collBadge(c), el("span", { class: "res-coll-name" }, markMatch(c.name, m.q)),
        el("small", { text: `${KIND_NAME[c.kind] || t("Collection")} · ${c.items.length === 1 ? t("1 video") : t("{n} videos", { n: c.items.length })}` }))))));
  }
  if (!m.results.length) return;
  const hits = el("div", { class: "res-hits" });
  grid.append(group(t("In transcripts"), hits));
  for (const r of m.results) {
    const v = lib.videos[r.video];
    if (!v) continue;
    hits.append(el("article", { class: "hitcard" },
      el("div", { class: "qthumb", on: { click: () => openAt(v, r.hits[0].t) } }, v.thumb ? el("img", { src: v.thumb, alt: "", loading: "lazy" }) : null),
      el("div", { class: "hitbody" },
        el("h3", { text: v.title || v.id }),
        el("ul", {}, ...r.hits.map((h) => el("li", { on: { click: () => openAt(v, h.t) }, title: t("Watch from here") },
          el("span", { class: "chip", text: fmtDur(h.t) }),
          el("div", {},
            el("p", {}, h.field === "en" ? markMatch(h.text, m.q) : document.createTextNode(h.text)),
            h.translation ? el("p", { class: "es" }, h.field === "es" ? markMatch(h.translation, m.q) : document.createTextNode(h.translation)) : null,
            h.note ? el("p", { class: "note" }, icon("comment"), " ", markMatch(h.note, m.q)) : null)))))));
  }
}

/* An export in the queue (panel and Queue → Exports screen) */
const EXPORT_STATE = { exporting: () => t("exporting"), queued: () => t("queued"), done: () => t("ready"), error: () => t("error") };
function exportItem(x) {
  // saved to a folder: where it ended up (the whole path on mouse hover; right click, show it in Explorer)
  const where = x.path ? ` · ${t("in {ruta}", { ruta: shortPath(x.path.replace(/[\\/][^\\/]*$/, "")) || x.path })}` : "";
  const label = cap(x.state === "done" ? (x.skipped ? (x.skipped === 1 ? t("ready · 1 skipped (see skipped.txt)") : t("ready · {n} skipped (see skipped.txt)", { n: x.skipped })) : t("ready")) + where
    : x.state === "error" ? (x.error || t("error"))
    // the percentage first: a long title would cut it off in the panel
    : x.detail ? `${x.state === "exporting" ? `${x.pct} % · ` : ""}${x.detail}` : (EXPORT_STATE[x.state]?.() || x.state));
  const done = x.state === "done" || x.state === "error";
  return el("li", { class: "qitem" + (x.state === "exporting" ? " run" : ""), "data-export": x.id, title: x.path || undefined },
    el("div", { class: "qthumb exp" }, icon(x.count > 1 ? "zip" : "film")),
    el("div", { class: "qbody" },
      el("strong", { text: x.name }),
      meter(x.pct),
      el("small", { text: label })),
    el("div", { class: "qactions" },
      x.state === "done" && !x.path ? btn(t("Download"), { icon: "download", size: "xs", onClick: () => download(x) }) : null,
      btn(done ? t("Remove") : t("Cancel"), { icon: "x", variant: "ghost", size: "xs", title: done ? t("Remove") : t("Cancel"),
        onClick: () => send({ type: "export_remove", job: x.id }) })));
}
