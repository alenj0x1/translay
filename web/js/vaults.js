"use strict";
// Libraries (vt/vaults.py): several libraries, each in its folder, with its videos,
// collections, glossary, saved people, theme and import mode.
//   · selector in the header (switch, create)
//   · Settings → Libraries (edit, location, remove or delete)
//   · “Move to…” in the video selection
// Uses the globals of app.js and library.js (state, send, lib, toast, confirmDlg…).

const vaults = { list: [], current: null, dlg: { mode: "new", id: null, folder: "", color: "", icon: "library" } };
// (the colors, icons, pattern and badge of each library are in web/js/vaultlook.js)
const VAULT_NAMES = [t("Documentaries"), t("To learn"), t("Laughs"), t("Live music"), t("Talks"), t("Technology"), t("Travel"),
  t("Cooking"), t("History"), t("Podcasts"), t("To watch"), t("Favorites"), t("Classics"), t("Interviews"), t("Science"), t("Sports"),
  t("Video games"), t("Tutorials"), t("News"), t("For the night")];
i18nTrack(VAULT_NAMES);  // when the language changes, its texts change too (i18n.js)
const currentVault = () => vaults.list.find((v) => v.id === vaults.current) || vaults.list[0] || { name: t("Main"), id: "principal" };
const vaultById = (id) => vaults.list.find((v) => v.id === id);
// "3 videos · 2 on this computer"
function vaultCounts(v) {
  const n = v.count ?? 0;
  return (n === 1 ? t("1 video") : t("{n} videos", { n })) + (v.downloaded != null ? ` · ${t("{n} on this computer", { n: v.downloaded })}` : "");
}
// badge of each library in the dropdown lists (web/js/menu.js)
DD_DECO.vault = (o) => (o.value === "all" ? icon("library") : vaultById(o.value) ? vaultBadge(vaultById(o.value)) : null);

function vaultsUpdate(m) {
  const changed = vaults.current && vaults.current !== m.current;
  // the open library was deleted: its video (files already in the trash) is closed
  if (changed && state.videoId && !m.items.some((v) => v.id === vaults.current) && typeof closeVideo === "function") closeVideo();
  vaults.list = m.items;
  vaults.current = m.current;
  if (changed) {  // another library: the view starts from the top
    lib.sel = "home";
    lib.picked.clear();
    lib.meta = {};
    lib.qlib = null;  // the Queue shows the open library again
    if (typeof closeSearch === "function") closeSearch();
  }
  renderVaultBtn();
  renderVaultPop();
  if (typeof syncAccent === "function") syncAccent();  // Settings → Appearance
  if (typeof applyCan === "function") applyCan();  // permissions are per library
  if (typeof renderQueuePanel === "function") {  // the queue shows what belongs to the open library
    for (const n of ["#qnav", "#qhead", "#qlist"]) $(n).dataset.sig = "";
    renderQueuePanel();
  }
  if (typeof renderPrefs === "function" && prefsSections.length) renderPrefs();
  if ($("#vault-screen").open) renderVaultScreen();
  if (typeof maybeWelcome === "function") maybeWelcome();  // the first time (in the desktop app, with the library)
}

/* ------------------------------------------------------------ header selector */
function renderSideVault() {
  const v = currentVault();
  const box = $("#side-vault");
  if (!box) return;
  box.replaceChildren(
    vaultBadge(v, "lg"),
    el("div", { class: "sv-info" }, el("strong", { text: v.name }),
      el("small", { text: vaultCounts(v) })),
    el("button", { type: "button", class: "ic sm owner-only", title: t("Edit the library"), "aria-label": t("Edit the library"),
      on: { click: () => editVault(v.id) } }, icon("pencil")));
}
// edit a library: the dialog opens right there (without switching library or screen)
function editVault(id) {
  if (vaultById(id)) openVaultDlg("edit", id);
}

// another pattern for a library's banner: it shows instantly and is saved on the server
function reshuffleVault(id) {
  if (vaultById(id)) send({ type: "vault_update", id, pattern: newPattern() });
}
// name, color, icon or pattern: they show everywhere instantly (header, menu, cards, accent)
OPTIMISTIC.vault_update = (m) => {
  const v = vaultById(m.id);
  if (!v) return;
  for (const k of ["name", "color", "icon", "pattern"]) if (m[k] != null && (k === "pattern" || m[k])) v[k] = m[k];
  refreshVaultViews();
};
function refreshVaultViews() {
  renderVaultBtn();
  renderVaultPop();
  if (typeof syncAccent === "function") syncAccent();
  renderVaultViews();
}

function renderVaultBtn() {
  renderSideVault();
  const v = currentVault();
  const b = $("#vault-btn");
  b.replaceChildren(vaultBadge(v), el("span", { class: "btn-text", text: v.name }), icon("chevron", "chev"));
  b.title = t("Library: {name}", { name: v.name });
}
function renderVaultPop() {
  const ul = $("#vault-list");
  ul.replaceChildren(...vaults.list.map((v) => el("li", { class: v.id === vaults.current ? "on" : "" },
    vaultAscii(v, 34, 5, "corner"),
    el("button", { type: "button", class: "vitem" + (v.id === vaults.current ? " on" : ""),
      on: { click: () => { closeVaultPop(); openVault(v.id); } } },
      vaultBadge(v),
      el("span", { class: "vname", text: v.name }),
      el("span", { class: "vcount", text: String(v.count) })),
    el("button", { type: "button", class: "ic sm vedit owner-only", title: t("Edit “{name}”", { name: v.name }), "aria-label": t("Edit “{name}”", { name: v.name }),
      on: { click: (e) => { e.stopPropagation(); closeVaultPop(); editVault(v.id); } } }, icon("pencil")))));
}
function openVault(id) {
  // another library: you enter through its home
  if (id !== vaults.current) send({ type: "vault_open", id });
  lib.sel = "home";
  if (currentView() !== "library") setView("library");
  else renderLibrary();
}
const openVaultPop = () => { renderVaultPop(); $("#vault-pop").hidden = false; };
const closeVaultPop = () => { $("#vault-pop").hidden = true; };
$("#vault-btn").addEventListener("click", (e) => {
  e.stopPropagation();
  $("#vault-pop").hidden ? openVaultPop() : closeVaultPop();
});
document.addEventListener("click", (e) => { if (!e.target.closest(".vault-wrap")) closeVaultPop(); });
$("#vault-new").addEventListener("click", () => { closeVaultPop(); openVaultDlg("new"); });
$("#vault-manage").addEventListener("click", openVaultScreen);

/* ------------------------------------------------------------ create / edit */
function openVaultDlg(mode, id = null) {
  const v = id ? vaultById(id) : null;
  vaults.dlg = { mode, id, folder: "", color: v?.color || VAULT_COLORS[vaults.list.length % VAULT_COLORS.length],
    icon: v?.icon || "library", pattern: v ? v.pattern || "" : newPattern() };
  $("#vault-dlg-title").textContent = mode === "new" ? t("New library") : t("Edit “{name}”", { name: v.name });
  $("#vault-name").value = v ? v.name : "";
  $("#vault-go").textContent = mode === "new" ? t("Create") : t("Save");
  $("#vault-where").hidden = mode !== "new";
  $("#vault-path").hidden = mode === "new";
  $("#vault-path").textContent = v ? v.path : "";
  $("#vault-folder").value = "";
  setWhere("app");
  renderVaultLook();
  const dlg = $("#vault-dlg");
  dlg.returnValue = "";
  dlg.showModal();
  $("#vault-name").focus();
}
function renderVaultLook() {
  const d = vaults.dlg;
  // preview: the banner with the chosen color, its icon and its name
  const pv = { id: d.id || "new", color: d.color, icon: d.icon, pattern: d.pattern };
  $("#vault-preview").replaceChildren(vaultAscii(pv, 90, 14, "fill"), vaultBadge(pv, "xl"),
    el("strong", { text: $("#vault-name").value.trim() || $("#vault-name").placeholder.split(",")[0] }));
  $("#vault-colors").replaceChildren(...VAULT_COLORS.map((c) => {
    const b = el("button", { type: "button", class: "vcolor" + (d.color === c ? " on" : ""), "aria-label": t("Color {color}", { color: c }),
      on: { click: () => { d.color = c; renderVaultLook(); } } });
    b.style.setProperty("--vc", c);
    return b;
  }));
  $("#vault-icons").replaceChildren(...VAULT_ICONS.map(([ic, lbl]) => {
    const b = el("button", { type: "button", class: "btn vicon" + (d.icon === ic ? " on" : ""), title: lbl, "aria-label": lbl,
      on: { click: () => { d.icon = ic; renderVaultLook(); } } }, icon(ic));
    return b;
  }));
}
function setWhere(where) {
  for (const b of $("#vault-where-segs").querySelectorAll(".seg")) b.classList.toggle("on", b.dataset.where === where);
  $("#vault-folder-row").hidden = where !== "folder";
  vaults.dlg.where = where;
}
$("#vault-where-segs").addEventListener("click", (e) => {
  const b = e.target.closest(".seg");
  if (!b) return;
  setWhere(b.dataset.where);
  if (b.dataset.where === "folder" && !$("#vault-folder").value) send({ type: "vault_pick_folder", for: "new" });
});
$("#vault-pick").addEventListener("click", () => send({ type: "vault_pick_folder", for: "new" }));
$("#vault-name").addEventListener("input", () => {
  $("#vault-preview strong").textContent = $("#vault-name").value.trim() || $("#vault-name").placeholder.split(",")[0];
});
$("#vault-reshuffle").addEventListener("click", () => { vaults.dlg.pattern = newPattern(); renderVaultLook(); });
// all at random: name (if new), color, icon and banner
$("#vault-random").addEventListener("click", () => {
  const d = vaults.dlg;
  const pick = (a) => a[Math.floor(Math.random() * a.length)];
  if (d.mode === "new") {
    const used = new Set(vaults.list.map((v) => v.name));
    $("#vault-name").value = pick(VAULT_NAMES.filter((n) => !used.has(n)).length ? VAULT_NAMES.filter((n) => !used.has(n)) : VAULT_NAMES);
  }
  d.color = pick(VAULT_COLORS.filter((c) => c !== d.color));
  d.icon = pick(VAULT_ICONS.map(([ic]) => ic).filter((ic) => ic !== d.icon));
  d.pattern = newPattern();
  renderVaultLook();
});
$("#vault-form").addEventListener("submit", (e) => {
  const dlg = $("#vault-dlg");
  if (e.submitter?.value !== "ok") return;
  const d = vaults.dlg;
  const name = $("#vault-name").value.trim();
  if (!name) { e.preventDefault(); $("#vault-name").focus(); return; }
  const folder = d.where === "folder" ? $("#vault-folder").value.trim() : "";
  if (d.where === "folder" && !folder) { e.preventDefault(); send({ type: "vault_pick_folder", for: "new" }); return; }
  if (d.mode === "new") {
    send({ type: "vault_create", name, folder, color: d.color, icon: d.icon, pattern: d.pattern });
    closeVaultScreen();  // once created, you enter it (from Libraries too)
    if (currentView() !== "prefs") setView("library");
  } else {
    send({ type: "vault_update", id: d.id, name, color: d.color, icon: d.icon, pattern: d.pattern });
  }
  dlg.close("ok");
});

// folder chosen in the Windows dialog (opened by the server, which runs on this computer)
function vaultFolder(m) {
  if (!m.path) return;
  if (m.for === "open") return send({ type: "vault_open_folder", folder: m.path });
  $("#vault-folder").value = m.path;
}

/* ------------------------------------------------------------ Settings → Libraries */
const VAULTS_BLOCK = el("div", { class: "pref vaults-pref", id: "pref-vaults" },
  el("span", { class: "pref-label", text: t("Your libraries") }), el("div", { class: "pref-ctl" }));
i18nTrack(VAULTS_BLOCK);  // when the language changes, its texts change too (i18n.js)
function renderVaultsPref() {
  const ctl = VAULTS_BLOCK.querySelector(".pref-ctl");
  ctl.replaceChildren(el("div", { class: "vcards" }, ...vaults.list.map((v) => vaultCard(v, "pref")), newVaultCard()),
    el("div", { class: "acts" }, btn(t("Open folder"), { icon: "folder", size: "sm", title: t("Opens an existing library (from an external drive or another computer)"),
      onClick: () => send({ type: "vault_pick_folder", for: "open" }) })));
}

// how many videos it has: for the open one, what there is now (the library list is updated less often)
const vaultCount = (v) => (v.id === vaults.current && typeof lib !== "undefined" && lib.loaded ? Object.keys(lib.videos).length : (v.count || 0));
// menu of a library (“More” button and right click)
function vaultMenu(v, at) {
  const isCur = v.id === vaults.current;
  const owner = !document.body.classList.contains("guest");
  const count = vaultCount(v);
  openMenu([
      { head: v.name },
      !isCur && { label: t("Open"), icon: "arrow", onClick: () => { closeVaultScreen(); openVault(v.id); } },
      owner && { label: t("Edit…"), icon: "pencil", onClick: () => editVault(v.id) },  // on top of Libraries: on closing, you go back there
      "sep",
      owner && !v.main && { label: t("Remove from list"), icon: "x", onClick: async () => {
        if (await confirmDlg(t("Remove “{name}” from the list?", { name: v.name }),
          t("Its videos and files stay in its folder. You can open it again with “Open folder”."), t("Remove"))) {
          send({ type: "vault_remove", id: v.id, delete_files: false });
        }
      } },
      owner && count > 0 && { label: t("Empty…"), icon: "trash", danger: true, onClick: async () => {
        if (await confirmDlg(t("Empty “{name}”?", { name: v.name }),
          count === 1 ? t("Its video, with translations, voices, downloads and collections, will move to the trash. You can restore it for 30 days.")
            : t("Its {n} videos, with translations, voices, downloads and collections, will move to the trash. You can restore them for 30 days.", { n: count }),
          t("Empty"), v.name)) {
          send({ type: "lib_clear", vault: v.id });
        }
      } },
      owner && !v.main && { label: t("Delete"), icon: "trash", danger: true, onClick: async () => {
        if (await confirmDlg(t("Delete “{name}”?", { name: v.name }),
          t("The library, with its {n} videos and all its files, will move to the trash. You can restore it for 30 days.", { n: v.count }),
          t("Delete"), v.name)) {
          send({ type: "vault_remove", id: v.id, delete_files: true });
        }
      } },
    ], at);
}

// library card: banner with its color · icon · name · figures · actions (Settings › Libraries)
// mode "pref": with its folder and buttons · "pick": the whole card opens it
function vaultCard(v, mode) {
  const isCur = v.id === vaults.current;
  const owner = !document.body.classList.contains("guest");
  const counts = vaultCounts(v);
  const menu = (at) => vaultMenu(v, at);
  const card = el("article", { class: `vcard ${mode}` + (isCur ? " on" : ""), "data-vault": v.id },
    el("div", { class: "vcard-top" }, vaultAscii(v, 160, 14, "fill"), vaultBadge(v, "lg"),  // its character scene, as on the Libraries screen
      isCur ? el("span", { class: "chip vcur", text: t("Open@@state") }) : null),
    el("div", { class: "vcard-body" },
      el("div", { class: "vcard-name" }, el("strong", { text: v.name }), v.access && v.access.mode !== "private"
        ? el("span", { class: "chip", text: v.access.mode === "public" ? t("Public") : t("Password-protected") }) : null),
      el("small", { text: counts }),
      mode === "pref" ? el("code", { class: "vpath", text: v.path, title: v.path }) : null),
    el("div", { class: "vcard-acts" },
      mode === "pref" && !isCur ? btn(t("Open"), { size: "sm", icon: "arrow", onClick: () => openVault(v.id) }) : null,
      mode === "pref" && owner ? btn(t("Edit"), { size: "sm", icon: "pencil", variant: "ghost", onClick: () => editVault(v.id) }) : null,
      el("span", { class: "grow" }),
      btn(t("More"), { size: "sm", icon: "dots", variant: "ghost", cls: "icon", title: t("More options"), onClick: (e) => { e.stopPropagation(); menu(e.currentTarget.getBoundingClientRect()); } })));
  if (mode === "pick") {
    card.tabIndex = 0;
    card.addEventListener("click", () => { closeVaultScreen(); openVault(v.id); });
    card.addEventListener("keydown", (e) => { if (e.key === "Enter") card.click(); });
  }
  card.addEventListener("contextmenu", (e) => { e.preventDefault(); e.stopPropagation(); menu({ x: e.clientX, y: e.clientY }); });
  return card;
}
function newVaultCard() {
  return el("button", { type: "button", class: "vcard new owner-only", on: { click: () => openVaultDlg("new") } },
    el("span", { class: "vnew-ic" }, icon("plus")), el("strong", { text: t("New library") }),
    el("small", { text: t("With its own color, icon and folder") }));
}

/* ------------------------------------------------------------ libraries screen */
// the open one featured, with a character scene in its color, and the others beside it in compact cards with
// their pattern peeking out in the right corner (chosen 2026-11-14)

// (the character field of each library, vaultAscii, is in web/js/vaultlook.js)
function vaultStats(v) {
  const n = vaultCount(v);
  const parts = [n === 1 ? t("1 video") : t("{n} videos", { n })];
  if (v.downloaded != null) parts.push(t("{n} on this computer", { n: v.downloaded }));
  if (v.access && v.access.mode !== "private") parts.push(v.access.mode === "public" ? t("Public") : t("Password-protected"));
  return parts.join(" · ");
}
function vaultPickable(node, v) {
  node.tabIndex = 0;
  node.addEventListener("click", () => { closeVaultScreen(); if (v.id !== vaults.current) openVault(v.id); });
  node.addEventListener("keydown", (e) => { if (e.key === "Enter") node.click(); });
  node.addEventListener("contextmenu", (e) => { e.preventDefault(); e.stopPropagation(); vaultMenu(v, { x: e.clientX, y: e.clientY }); });
  return node;
}
function moreBtn(v) {
  return btn(t("More"), { size: "sm", icon: "dots", variant: "ghost", cls: "icon vmore", title: t("More options"),
    onClick: (e) => { e.stopPropagation(); vaultMenu(v, e.currentTarget.getBoundingClientRect()); } });
}
// the open one: big, with its background scene
function vaultHero(v) {
  return vaultPickable(el("article", { class: "vhero", "data-vault": v.id },
    vaultAscii(v, 150, 34, "fill"),
    moreBtn(v),
    el("div", { class: "vhero-info" }, vaultBadge(v, "xl"),
      el("div", { class: "vhero-text" }, el("strong", { text: v.name }), el("small", { text: vaultStats(v) })))), v);
}
// the others: compact, with the pattern only in the right corner
function vaultMini(v) {
  return vaultPickable(el("article", { class: "vmini", "data-vault": v.id },
    vaultAscii(v, 40, 9, "corner"),
    vaultBadge(v, "md"),
    el("div", { class: "vmini-text" }, el("strong", { text: v.name }), el("small", { text: vaultStats(v) })),
    moreBtn(v)), v);
}
function newVaultMini() {
  return el("button", { type: "button", class: "vmini new owner-only", on: { click: () => openVaultDlg("new") } },
    el("span", { class: "vnew-ic" }, icon("plus")), el("strong", { text: t("New library") }));
}
function renderVaultScreen() {
  const cur = currentVault();
  const others = vaults.list.filter((v) => v.id !== cur.id);
  $("#vault-grid").replaceChildren(vaultHero(cur), el("div", { class: "vside" }, ...others.map(vaultMini), newVaultMini()));
}
function openVaultScreen() {
  closeVaultPop();
  renderVaultScreen();
  $("#vault-screen").showModal();
}
function closeVaultScreen() { if ($("#vault-screen").open) $("#vault-screen").close(); }
function renderVaultViews() {
  if ($("#vault-screen").open) renderVaultScreen();
  if (currentView() === "prefs" && typeof renderPrefs === "function") renderPrefs();
}
$("#vault-screen-manage").addEventListener("click", () => { closeVaultScreen(); openPrefs("libraries"); });
$("#vault-screen-folder").addEventListener("click", () => send({ type: "vault_pick_folder", for: "open" }));

/* ------------------------------------------------------------ moving videos */
// button with a menu of the other libraries (in the shelf selection)
function moveMenu(ids, after) {
  const others = vaults.list.filter((v) => v.id !== vaults.current);
  if (!others.length) return null;
  const pop = el("div", { class: "popover move-pop", hidden: true },
    el("ul", {}, ...others.map((v) => el("li", {}, el("button", { type: "button", class: "vitem", on: { click: () => {
      pop.hidden = true;
      send({ type: "vault_move", videos: ids(), to: v.id });
      after?.();
    } } }, vaultBadge(v), el("span", { class: "vname", text: v.name }))))));
  const b = btn(t("Move to…"), { icon: "folder", onClick: (e) => { e.stopPropagation(); pop.hidden = !pop.hidden; } });
  return el("div", { class: "menu-wrap owner-only" }, b, pop);
}
document.addEventListener("click", (e) => {
  for (const p of document.querySelectorAll(".move-pop")) if (!p.parentElement.contains(e.target)) p.hidden = true;
});

/* ------------------------------------------------------------ videos from other libraries */
// there is a single queue: to show those of another library their title and thumbnail are requested
lib.meta = {};
const metaAsked = new Set();
let metaTimer = null;
function videoInfo(id) {
  const v = lib.videos[id] || lib.meta[id];
  if (!v && !metaAsked.has(id)) {
    metaAsked.add(id);
    clearTimeout(metaTimer);
    metaTimer = setTimeout(() => send({ type: "lib_meta", ids: [...metaAsked].filter((x) => !lib.meta[x]).slice(0, 300) }), 150);
  }
  return v;
}
function libMeta(m) {
  Object.assign(lib.meta, m.videos);
  if (typeof renderQueuePanel === "function") renderQueuePanel();
  if (currentView() === "queue") { $("#qlist").dataset.sig = ""; renderQueueScreen(); }
}
// open a video from another library: first switch to that library
function playAcross(id, vaultId) {
  if (!vaultId || vaultId === vaults.current) return playItem(id);
  lib.openAfterSwitch = id;
  send({ type: "vault_open", id: vaultId });
}
