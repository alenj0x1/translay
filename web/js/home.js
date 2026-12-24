"use strict";
// Translay: the library's home page (stage + rows), each library's accent color
// and the cinema-style player (controls that hide, collapsible transcript).
// Uses the globals from app.js, library.js and vaults.js.

/* ------------------------------------------------------------ accent: the library's color */
// the chosen color goes in --accent-base; tokens.css turns it pastel in light (and its text, a deep tone of the same
// color) and leaves it as is in dark (white or almost black text depending on its lightness)
function applyAccent(color) {
  const root = document.documentElement.style;
  // remembered in this browser: on reload, index.html applies it before painting (otherwise, until the server's
  // settings arrived the accent was the theme's white: white buttons and logo)
  try { localStorage.setItem("vt-accent", /^#[0-9a-f]{6}$/i.test(color || "") ? color : "none"); } catch (e) { /* no storage */ }
  // data-lib-accent: with the library's color, switches use it too (controls.css)
  if (!/^#[0-9a-f]{6}$/i.test(color || "")) {
    for (const k of ["--accent-base", "--on-accent-dark"]) root.removeProperty(k);
    delete document.documentElement.dataset.libAccent;
    return;
  }
  document.documentElement.dataset.libAccent = "";
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(color.slice(i, i + 2), 16) / 255);
  const lum = 0.2126 * r + 0.7152 * g + 0.0722 * b;
  root.setProperty("--accent-base", color);
  root.setProperty("--on-accent-dark", lum > 0.55 ? "#111111" : "#ffffff");
}

// Settings › Appearance: the chosen accent color; with "Color of each library", that of the open one
function syncAccent() {
  applyAccent(prefs.accent_lib && typeof vaults !== "undefined" ? currentVault().color : prefs.accent_color || null);
}

/* ------------------------------------------------------------ home page */
const fmtLong = (s) => {
  s = Math.round(s || 0);
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
  return h ? `${h} h ${String(m).padStart(2, "0")}` : `${m} min`;
};
const ROW_MAX = 24;

function homeRows(skip) {
  const vs = lib.videos;
  const rows = [];
  const watching = Object.values(vs).filter((v) => v.media && v.duration && (v.position || 0) > 5 && v.position < v.duration - 10)
    .sort((a, b) => (b.opened || 0) - (a.opened || 0)).map((v) => v.id).filter((id) => id !== skip);  // the featured one isn't repeated
  if (watching.length) rows.push({ id: "recent", title: t("Continue watching"), items: watching, more: false });
  const byId = Object.fromEntries(lib.collections.map((c) => [c.id, c]));
  if (byId.recent?.items.length) rows.push({ id: "recent", title: t("Recent"), items: byId.recent.items });
  for (const c of lib.collections.filter((c) => (c.kind === "own" || c.kind === "playlist") && c.items.length).slice(0, 8)) {
    rows.push({ id: c.id, title: c.name, items: c.items, kind: c.kind === "playlist" ? t("Playlist") : "" });
  }
  const chans = lib.collections.filter((c) => c.kind === "channel" && c.items.length > 1).sort((a, b) => b.items.length - a.items.length);
  for (const c of chans.slice(0, 4)) rows.push({ id: c.id, title: c.name, items: c.items, kind: t("Channel") });
  const cats = lib.collections.filter((c) => c.kind === "category" && c.items.length > 1).sort((a, b) => b.items.length - a.items.length);
  for (const c of cats.slice(0, 2)) rows.push({ id: c.id, title: c.name, items: c.items, kind: t("Category") });
  return rows;
}

function heroVideo() {
  const h = lib.hero && lib.videos[lib.hero.video];
  if (h) return { v: h, en: lib.hero.en, es: lib.hero.es, ideas: lib.hero.ideas, chapters: lib.hero.chapters,
    label: (h.position || 0) > 5 ? t("Continue watching") : t("Just added") };
  const recent = lib.collections.find((c) => c.id === "recent")?.items || [];
  const v = recent.map((id) => lib.videos[id]).find((x) => x && x.media) || lib.videos[recent[0]];
  return v ? { v, label: (v.position || 0) > 5 ? t("Continue watching") : t("Just added") } : null;
}

function renderHome() {
  const head = $("#shelf-head");
  // with videos selected in the rows: the actions at the top, outside the scroll (before they didn't show)
  head.hidden = !lib.picked.size;
  if (lib.picked.size) renderShelfHead({ id: "home", name: t("Home"), kind: "auto", items: [...lib.picked] });
  const grid = $("#grid");
  grid.className = "grid home";
  grid.replaceChildren();
  if (!Object.keys(lib.videos).length) { grid.append(emptyLibrary()); return; }
  // what you keep watching, large and with its light behind; add and record are in the top bar
  const lead = heroVideo();
  const light = homeLight(lead?.v);
  if (light) grid.append(light);
  if (lead) grid.append(hero(lead));
  for (const r of homeRows(lead?.v.id)) grid.append(row(r));
}

// empty library: what can be done and the Add button (the same as in the bar)
function emptyLibrary() {
  return emptyState("film", t("Your library is empty"),
    t("Add a YouTube or Dropbox link, upload a file or record your screen. Videos show up here while they are translated."),
    "div", btn(t("Add video"), { icon: "plus", variant: "dark", onClick: () => $("#import-btn").click() }));
}

/* ------------------------------------------------------------ home background (Settings › Appearance)
   an ASCII scene with the theme's colors (web/js/scenes.js) or an image of your own, darkened
   (uploaded to data/ui/home-bg.jpg). */
function homeBgMode() {
  const m = prefs.home_bg;
  return m === "image" ? (prefs.home_bg_rev ? m : "translay") : SCENES[m] ? m : "translay";  // the backgrounds from before: the default scene
}

function homeLight(v, mode = homeBgMode(), preview = false) {
  const box = el("div", { class: "home-light " + (mode === "image" ? "image" : "scene-bg"), "aria-hidden": "true" });
  if (mode === "image") {
    const img = el("img", { src: `/ui/home-bg.jpg?v=${prefs.home_bg_rev}`, alt: "" });
    img.addEventListener("load", () => lightTone(box, img), { once: true });
    box.append(img);
    return box;
  }
  // the scene goes in the app-wide layer (web/js/scenes.js › syncSceneBg); here only in the Settings preview
  if (preview) mountScene(box, mode);
  requestAnimationFrame(() => lightTone(box, null));
  return box;
}

/* text over the light always readable: the color left behind the text is measured (the right half of the
   image, already blended with the background according to its opacity) and the featured text goes light or dark (--hl-fg) */
function lightTone(box, img) {
  const host = box.parentElement;
  if (!host) return;
  const rgb = (c) => (c.match(/[\d.]+/g) || [0, 0, 0]).slice(0, 3).map(Number);
  const bg = rgb(getComputedStyle(document.documentElement).backgroundColor);
  let src = [0, 0, 0];
  let alpha = 0.3;
  if (img) {
    try {
      const c = document.createElement("canvas");
      c.width = 16; c.height = 9;
      const g = c.getContext("2d", { willReadFrequently: true });
      g.drawImage(img, 0, 0, 16, 9);
      const d = g.getImageData(8, 0, 8, 9).data;  // the right half: where the text goes
      const sum = [0, 0, 0];
      for (let i = 0; i < d.length; i += 4) { sum[0] += d[i]; sum[1] += d[i + 1]; sum[2] += d[i + 2]; }
      src = sum.map((x) => x / (d.length / 4));
      alpha = parseFloat(getComputedStyle(img).opacity) || 0.5;
    } catch { return; }  // image from another origin: the theme's color stays
  } else {
    const probe = el("i", { style: "color: var(--accent)" });
    box.append(probe);
    src = rgb(getComputedStyle(probe).color);
    probe.remove();
  }
  const mix = src.map((x, i) => x * alpha + bg[i] * (1 - alpha));
  const lin = mix.map((x) => { x /= 255; return x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4; });
  const lum = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
  host.classList.toggle("on-bright", lum > 0.36);
  host.classList.toggle("on-dark", lum <= 0.36);
}

function hero({ v, en, es, label, ideas, chapters }) {
  const pct = v.duration ? Math.min(100, (v.position || 0) / v.duration * 100) : 0;
  const play = () => { setContext({ name: label, items: [v.id], auto: false }); playItem(v.id); };
  const canOpen = !!v.media || isRemote(v);
  return el("section", { class: "hero lite", style: v.thumb ? `--img: url("${v.thumb}")` : null },
    el("div", { class: "hero-media" + (canOpen ? " open" : ""), on: { click: () => canOpen && play() } },
      // no play button on top: it opens by tapping the thumbnail or with "View"/"Continue"
      v.thumb ? el("img", { src: v.thumb.startsWith("/thumb/yt/") ? v.thumb.replace(/\.jpg$/, "_hd.jpg") : v.thumb, alt: "" }) : null),
    el("div", { class: "hero-copy" },
      el("span", { class: "label", text: [label, v.channel].filter(Boolean).join(" · ") }),
      el("h2", { text: v.title || v.id }),
      // Translay's signature: the sentence in both languages
      en || es ? el("blockquote", { class: "hero-line" },
        es && !(transcribeMode() && en) ? el("p", { class: "es", text: es }) : null,
        en && !(es && sameText(en, es) && !transcribeMode()) ? el("p", { class: "en", text: en }) : null) : null,
      el("div", { class: "hero-acts" },
        btn(pct > 1 ? t("Continue") : t("View@@action"), { icon: "play", variant: "dark", disabled: !canOpen, onClick: play }),
        pct > 1 ? btn(t("From the start"), { variant: "ghost", onClick: () => { v.position = 0; play(); } }) : null,
        btn(t("Export"), { icon: "download", variant: "ghost", onClick: () => openExport([v.id]) })),
      pct > 1 ? el("div", { class: "hero-prog" }, meter(pct), el("small", { text: v.duration >= 3600 ? t("{a} of {b}", { a: fmtLong(v.position), b: fmtLong(v.duration) }) : t("{a} of {b}", { a: fmtDur(v.position), b: fmtDur(v.duration) }) })) : null,
      heroSummary(ideas, chapters, (sec) => { v.position = sec; play(); })));
}

// the part of the summary that helps pick up again: key ideas and the first chapters (each one leads to its moment);
// on a narrow screen it is hidden (CSS)
function heroSummary(ideas, chapters, seek) {
  if (!ideas?.length && !chapters?.length) return null;
  return el("div", { class: "hero-sum" },
    ideas?.length ? el("h4", { text: t("Key ideas") }) : null,
    ideas?.length ? el("ul", {}, ...ideas.map((x) => el("li", { text: x }))) : null,
    chapters?.length ? el("div", { class: "hero-chs" }, ...chapters.map((c) => el("button", { type: "button", class: "hero-ch",
      title: t("Watch from here"), on: { click: () => seek(c.t) } }, el("b", { text: fmtDur(c.t) }), c.title))) : null);
}

function row(r) {
  const coll = lib.collections.find((c) => c.id === r.id) || { id: r.id, name: r.title, kind: "auto", items: r.items };
  const strip = el("div", { class: "strip" });
  r.items.slice(0, ROW_MAX).forEach((id, i) => {
    const v = lib.videos[id];
    if (v) strip.append(card(v, coll, i));
  });
  const scrollBy = (dir) => strip.scrollBy({ left: dir * strip.clientWidth * 0.9, behavior: "smooth" });
  const prev = el("button", { type: "button", class: "strip-nav prev", "aria-label": t("Previous"), hidden: true, on: { click: () => scrollBy(-1) } }, icon("chevron"));
  const next = el("button", { type: "button", class: "strip-nav next", "aria-label": t("Next"), hidden: true, on: { click: () => scrollBy(1) } }, icon("chevron"));
  // each arrow only if there are more videos on that side; centered on the thumbnail
  const sync = () => {
    const max = strip.scrollWidth - strip.clientWidth;
    prev.hidden = strip.scrollLeft <= 2;
    next.hidden = strip.scrollLeft >= max - 2;
    const th = strip.querySelector(".thumb")?.offsetHeight;
    if (th) wrap.style.setProperty("--nav-y", `${th / 2}px`);
  };
  strip.addEventListener("scroll", sync, { passive: true });
  new ResizeObserver(sync).observe(strip);
  const wrap = el("div", { class: "strip-wrap" }, prev, strip, next);
  return el("section", { class: "row", "data-coll": r.id },
    el("header", {},
      coll.kind !== "auto" ? collBadge(coll, "md") : null,
      el("h3", {}, el("button", { type: "button", on: { click: () => openColl(r.id) } }, r.title)),
      r.more !== false && r.items.length > 4 ? btn(t("See all@@everything"), { size: "xs", variant: "ghost", onClick: () => openColl(r.id) }) : null),
    wrap);
}
function openColl(id) {
  lib.sel = id;
  lib.picked.clear();
  renderLibrary();
}

// progress ring: translated (soft) and dubbed (full), in the library's color
function progressRing(p) {
  if (!p || (!p.asr && !p.dub)) return null;
  if (p.dub >= 0.995) return null;  // ready: the card says so ("Ready in Spanish")
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 36 36");
  s.innerHTML = `<circle cx="18" cy="18" r="14" class="r0"/><circle cx="18" cy="18" r="14" class="r1" pathLength="100" stroke-dasharray="${Math.round(p.asr * 100)} 100"/>`
    + `<circle cx="18" cy="18" r="14" class="r2" pathLength="100" stroke-dasharray="${Math.round(p.dub * 100)} 100"/>`;
  return el("span", { class: "ring", title: transcribeMode() ? t("Transcribed {n} %", { n: Math.round(p.asr * 100) })
    : t("Translated {a} % · dubbed {d} %", { a: Math.round(p.asr * 100), d: Math.round(p.dub * 100) }) }, s);
}

/* ------------------------------------------------------------ player: controls that hide */
let idleTimer = null;
function wake() {
  document.body.classList.remove("idle");
  clearTimeout(idleTimer);
  idleTimer = setTimeout(() => {
    const overCtl = document.querySelector("#ctrl:hover, .vbar:hover, .popover:not([hidden])");
    if (!vEn.paused && !overCtl && currentView() === "player") document.body.classList.add("idle");
  }, 2600);
}
for (const ev of ["mousemove", "pointerdown", "keydown", "touchstart"]) document.addEventListener(ev, wake, { passive: true });
vEn.addEventListener("pause", wake);
vEn.addEventListener("play", wake);

// the video panel (transcript, agent, people): hidden by dragging its edge (web/js/panels.js)
// or from the right click; it is remembered
function setSide(open) {
  document.body.classList.toggle("side-off", !open);
  try { localStorage.setItem("vt-side", open ? "1" : "0"); } catch (e) {}
}
try { setSide(localStorage.getItem("vt-side") !== "0"); } catch (e) { setSide(true); }

/* ------------------------------------------------------------ scroll without bars: edges that fade */
const FADE_Y = "#grid, #collections, #transcript, #upnext, #people, #prefs-body, #prefs-nav, #qlist, #qnav, .popover ul, .acc-evs";
const FADE_X = ".strip, .libside .collections";
const FADE = 36;
function updateFade(box) {
  const x = box.classList.contains("fades-x");
  const pos = x ? box.scrollLeft : box.scrollTop;
  const max = x ? box.scrollWidth - box.clientWidth : box.scrollHeight - box.clientHeight;
  const a = Math.min(FADE, Math.max(0, pos)), b = Math.min(FADE, Math.max(0, max - pos - 1));
  box.style.setProperty(x ? "--fl" : "--ft", `${a}px`);
  box.style.setProperty(x ? "--fr" : "--fb", `${b}px`);
}
function scanFades() {
  const horiz = new Set(document.querySelectorAll(FADE_X));
  for (const box of document.querySelectorAll(`${FADE_Y}, ${FADE_X}`)) {
    const x = horiz.has(box) && getComputedStyle(box).overflowX !== "visible" && box.scrollWidth > box.clientWidth + 1;
    box.classList.toggle("fades-x", x);
    box.classList.toggle("fades-y", !x);
    updateFade(box);
  }
}
document.addEventListener("scroll", (e) => {
  const t = e.target;
  if (t.classList && (t.classList.contains("fades-x") || t.classList.contains("fades-y"))) updateFade(t);
}, { capture: true, passive: true });
let fadeRaf = 0;
const queueFades = () => { if (!fadeRaf) fadeRaf = requestAnimationFrame(() => { fadeRaf = 0; scanFades(); }); };
new MutationObserver(queueFades).observe(document.body, { childList: true, subtree: true });
addEventListener("resize", queueFades);
queueFades();


/* ------------------------------------------------------------ collapsible sidebar (remembered) */
// The button next to the logo only folds the sidebar (library, player, Queue and Settings).
function syncSideBtn() {
  const b = $("#side-btn");
  const label = document.body.classList.contains("side-mini") ? t("Expand the sidebar") : t("Collapse the sidebar");
  b.title = label;
  b.setAttribute("aria-label", label);
}
function setSideMini(on) {
  document.body.classList.toggle("side-mini", on);
  try { localStorage.setItem("vt-side-mini", on ? "1" : ""); } catch (e) { /* no storage */ }
  syncSideBtn();
}
try { setSideMini(localStorage.getItem("vt-side-mini") === "1"); } catch (e) { /* no storage */ }
$("#side-btn").addEventListener("click", () => setSideMini(!document.body.classList.contains("side-mini")));

/* ------------------------------------------------------------ brand and import */
function goHome() {
  lib.sel = "home";
  lib.picked.clear();
  if (typeof closeSearch === "function") closeSearch();
  if (currentView() !== "library") setView("library");
  else renderLibrary();
  $("#grid")?.scrollTo({ top: 0, behavior: "smooth" });
}
for (const b of document.querySelectorAll(".bar .brand")) {
  b.setAttribute("role", "link");
  b.tabIndex = 0;
  b.title = t("Go to home");
  b.addEventListener("click", goHome);
  b.addEventListener("keydown", (e) => { if (e.key === "Enter") goHome(); });
}
const importPop = $("#import-pop");
function toggleImportPop(open = importPop.hidden) {
  importPop.hidden = !open;
  if (open) $("#yt-url").focus();
}
// "Add" opens the panel (link, files, record, several links); "Record" goes straight to recording
$("#import-btn").addEventListener("click", (e) => { e.stopPropagation(); toggleImportPop(); });
$("#rec-btn").addEventListener("click", () => { importPop.hidden = true; openCapture(); });
importPop.addEventListener("click", (e) => e.stopPropagation());
document.addEventListener("pointerdown", (e) => {
  if (!e.target.closest(".import-wrap, .menu, dialog")) importPop.hidden = true;
}, true);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") importPop.hidden = true; });
// after importing, the panel closes by itself
$("#file").addEventListener("change", () => { importPop.hidden = true; });
$("#multi-btn").addEventListener("click", () => { importPop.hidden = true; openMulti(""); });
// searching from any view goes to the library
$("#lib-q").addEventListener("focus", () => { if (currentView() !== "library") setView("library"); });
// header height (on the phone it is fixed at the top and changes height): a selection's actions
// sit right below (layout.css)
const topBar = document.querySelector(".bar");
const syncBarH = () => document.documentElement.style.setProperty("--bar-h", `${Math.ceil(topBar.getBoundingClientRect().height)}px`);
new ResizeObserver(syncBarH).observe(topBar);
addEventListener("resize", syncBarH);
syncBarH();
