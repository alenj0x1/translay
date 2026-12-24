"use strict";
// Desktop app (desktop/, Tauri): the same page, inside a window of its own.
// - The header works as the title bar: you can drag it, and on the right are Settings and light/dark
//   as icons, plus minimize, maximize and close (the Windows bar takes the system's accent color,
//   not the theme's).
// - Settings adds the «Desktop app» page: what the window does when closed, where the
//   Main library is, the logs and the updates.
// - New versions (vt/updates.py): it checks by itself on opening and every 6 h (unless turned off), or with «Check
//   for updates». With a new version a button appears in the title bar and «Download» opens the
//   installer in the browser; the app doesn't download or run anything on its own.
// - In the tray (window closed with «Minimize to the tray»), when no work is left in the queue (or it is
//   stopped), Translay quits completely: it leaves no models or processes occupying the GPU or RAM.
// - Live subtitles over any window: a button in the title bar and a row in «Desktop app»
//   open or close the strip (setLiveSubs).
// None of this exists in the browser (DESKTOP is false).

const DESKTOP = !!(window.__TAURI__ && window.__TAURI__.core);
const DESKTOP_SECTION = ["desktop", t("Desktop app"), t("The Translay window on this computer."), "monitor"];
i18nTrack(DESKTOP_SECTION);  // when the language changes, its texts change too (i18n.js)

function desktopCall(cmd, args) {
  return window.__TAURI__.core.invoke(cmd, args);
}

const desktop = { info: null, maximized: false };

function desktopWindow() {
  return window.__TAURI__.window.getCurrentWindow();
}

function initDesktop() {
  document.documentElement.classList.add("desktop");
  const bar = $(".bar");
  bar.setAttribute("data-tauri-drag-region", "");
  // Settings: just the icon (the page already has its title)
  const prefsBtn = $("#prefs-btn");
  prefsBtn.classList.add("ghost", "icon");
  prefsBtn.title = t("Settings");
  prefsBtn.setAttribute("aria-label", t("Settings"));
  const themeBtn = el("button", { class: "btn ghost icon", id: "theme-btn", type: "button",
    on: { click: () => {
      const dark = document.documentElement.dataset.theme === "dark";
      setPref("theme_mode", dark ? "light" : "dark");
      applyTheme();
      renderPrefs();
    } } });
  const winBtn = (id, label, ic, fn) => el("button", { class: "btn ghost icon win-btn", id, type: "button", title: label,
    "aria-label": label, on: { click: fn } }, icon(ic));
  const maxBtn = winBtn("win-max", t("Maximize"), "maximize", () => desktopWindow().toggleMaximize());
  const updateBtn = el("button", { class: "btn ghost icon", id: "update-btn", type: "button", hidden: true,
    on: { click: () => openPrefs("desktop") } }, icon("update"));
  // live subtitles over any window (live.js): when on, the button stays marked
  const liveBtn = el("button", { class: "btn ghost icon", id: "live-btn", type: "button",
    on: { click: () => setLiveSubs(!desktop.live) } }, icon("captions"));
  bar.append(updateBtn, liveBtn, themeBtn, el("div", { class: "win-controls" },
    winBtn("win-min", t("Minimize"), "minimize", () => desktopWindow().minimize()),
    maxBtn,
    // a recording in progress is stopped and saved first (capture.js)
    winBtn("win-close", t("Close"), "x", async () => {
      if (typeof capSettle === "function") await capSettle();
      desktopCall("close_window");
    })));
  // update, live subtitles, prefs-btn and theme-btn go together, right before the window controls
  bar.insertBefore(prefsBtn, themeBtn);
  bar.insertBefore(liveBtn, prefsBtn);
  bar.insertBefore(updateBtn, liveBtn);
  renderLive();
  desktopCall("live_state").then((on) => { desktop.live = !!on; renderLive(); }).catch(() => {});
  // the strip also closes by itself (the server stopped): the button reflects it
  window.__TAURI__.event.listen("live", (e) => { desktop.live = !!e.payload?.on; renderLive(); });

  const syncTheme = () => {
    const dark = document.documentElement.dataset.theme === "dark";
    desktopCall("set_theme", { theme: dark ? "dark" : "light" });  // next time the window opens with this theme
    const label = dark ? t("Switch to light") : t("Switch to dark");
    themeBtn.replaceChildren(icon(dark ? "sun" : "moon"));
    themeBtn.title = label;
    themeBtn.setAttribute("aria-label", label);
  };
  syncTheme();
  new MutationObserver(syncTheme).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

  // the accent color, background and language: next time's startup screen is painted with them
  let lookSent = "", lookTimer = 0;
  const syncLook = () => {
    clearTimeout(lookTimer);
    lookTimer = setTimeout(() => {
      let accent = "none";
      try { accent = localStorage.getItem("vt-accent") || "#7d5ba6"; } catch (e) { /* no storage */ }
      const look = { accent: /^#[0-9a-f]{6}$/i.test(accent) ? accent.toLowerCase() : "none",
        scene: typeof homeBgMode === "function" ? homeBgMode() : "translay", lang: I18N.lang };
      const key = JSON.stringify(look);
      if (key !== lookSent) { lookSent = key; desktopCall("set_look", look); }
    }, 400);
  };
  syncLook();
  new MutationObserver(syncLook).observe(document.documentElement, { attributes: true, attributeFilter: ["style", "lang"] });
  new MutationObserver(syncLook).observe(document.body, { childList: true });

  const syncMax = async () => {
    desktop.maximized = await desktopWindow().isMaximized();
    document.documentElement.classList.toggle("maximized", desktop.maximized);
    const label = desktop.maximized ? t("Restore") : t("Maximize");
    maxBtn.replaceChildren(icon(desktop.maximized ? "unmaximize" : "maximize"));
    maxBtn.title = label;
    maxBtn.setAttribute("aria-label", label);
  };
  syncMax();
  window.addEventListener("resize", syncMax);
  snapLayouts(maxBtn);
  // double click on the header: maximize or restore, as in any window
  bar.addEventListener("dblclick", (e) => { if (e.target === bar) desktopWindow().toggleMaximize(); });

  desktopCall("desktop_info").then((info) => {
    desktop.info = info;
    setTimeout(() => checkUpdate(false), 20000);  // on opening, without competing with startup
  });
  setInterval(() => checkUpdate(false), 6 * 3600 * 1000);
}

// Windows 11 snap layouts (choosing where the window goes): Windows shows them only over its own
// maximize button; with the custom bar they are requested from the app when hovering over it or holding it down.
// Windows 10 doesn't have them: the app answers false and they aren't requested again.
function snapLayouts(maxBtn) {
  let timer = 0, held = false, supported = true;
  const show = () => {
    if (!supported) return;
    desktopCall("snap_layouts").then((ok) => { supported = !!ok; }).catch(() => { supported = false; });
  };
  const cancel = () => { clearTimeout(timer); timer = 0; };
  maxBtn.addEventListener("pointerenter", () => { cancel(); timer = setTimeout(show, 700); });
  maxBtn.addEventListener("pointerleave", cancel);
  maxBtn.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    cancel();
    held = false;
    timer = setTimeout(() => { held = true; show(); }, 450);
  });
  maxBtn.addEventListener("pointerup", cancel);
  // holding it down opened the layouts: that click doesn't maximize
  maxBtn.addEventListener("click", (e) => { if (held) { held = false; e.stopImmediatePropagation(); e.preventDefault(); } }, true);
}

/* ------------------------------------------------------------ live subtitles */
// A strip at the bottom of the screen, on top of any window (calls, games, streams), with the translation
// of what is playing on the computer (desktop/src-tauri/src/live.rs and web/live.html). It lets clicks through; it is
// moved with the handle that appears on mouse hover and remembers where it was left. It closes with Translay.
function setLiveSubs(on) {
  desktopCall("live_set", { on })
    .then((now) => { desktop.live = !!now; renderLive(); })
    .catch((e) => { toast(t("Couldn't open the live subtitles. {error}", { error: String(e) })); clientError("live", String(e)); });
}

function renderLive() {
  const b = $("#live-btn");
  if (b) {
    b.classList.toggle("on", !!desktop.live);
    const label = desktop.live ? t("Hide the live subtitles") : t("Live subtitles over any window");
    b.title = label;
    b.setAttribute("aria-label", label);
    b.setAttribute("aria-pressed", desktop.live ? "true" : "false");
  }
  desktop.renderLiveRow?.();
}

/* ------------------------------------------------------------ new versions */
// state: idle · checking · latest · available · opened · error
const upd = { state: "idle", info: null, error: "", notified: false, manual: false };

// the server queries GitHub (vt/updates.py) and replies with an «update» message (onUpdateInfo)
function checkUpdate(manual) {
  if (!manual && (!desktop.info?.auto_update || upd.state === "available" || upd.state === "opened")) return;
  if (upd.state === "checking") return;
  upd.state = "checking";
  upd.manual = manual;
  upd.error = "";
  renderUpdate();
  send({ type: "update_check", force: manual });
}

function onUpdateInfo(m) {
  if (m.error) {
    // offline, the automatic check doesn't bother anyone (or forget a version already found)
    upd.state = upd.manual ? "error" : upd.info?.available ? "available" : "idle";
    upd.error = m.error;
  } else {
    upd.info = m;
    upd.state = m.available ? "available" : "latest";
  }
  renderUpdate();
  if (upd.state === "available" && !upd.manual && !upd.notified) {
    upd.notified = true;
    toast(t("Translay {version} is available", { version: m.version }), "ok", { label: t("View@@action"), onClick: () => openPrefs("desktop") });
  }
}

// the installer is downloaded and run from the browser, like any download
function openDownload() {
  desktopCall("open_download", { url: upd.info.download })
    .then(() => { upd.state = "opened"; renderUpdate(); })
    .catch((e) => { upd.state = "error"; upd.error = String(e); renderUpdate(); });
}

function renderUpdate() {
  const b = $("#update-btn");
  if (b) {
    b.hidden = !(upd.state === "available" || upd.state === "opened");
    const label = upd.info?.version ? t("Translay {version} available", { version: upd.info.version }) : t("New version available");
    b.title = label;
    b.setAttribute("aria-label", label);
  }
  desktop.renderPrefs?.();
}

// release notes (Markdown from CHANGELOG.es.md, in the GitHub release): headings and bullets, as text
function updateNotes(md) {
  const box = el("div", { class: "upd-notes" });
  for (const raw of String(md || "").split("\n")) {
    const line = raw.trim();
    if (!line || line === "---") continue;
    const clean = line.replace(/^#+\s*/, "").replace(/^[-*]\s+/, "").replace(/\*\*|`/g, "");
    box.append(el(/^#/.test(line) ? "strong" : "p", { text: clean }));
  }
  return box.childElementCount ? box : null;
}

function updateRows(row) {
  const info = desktop.info || {};
  const v = upd.info?.version;
  const status = {
    idle: t("Translay looks for new versions on GitHub."),
    checking: t("Checking…"),
    latest: t("You have the latest version."),
    available: t("Translay {version} is available.", { version: v }),
    opened: t("The Translay {version} download opened in the browser. Run the installer. Your library and settings will be kept.", { version: v }),
    error: upd.error,
  }[upd.state] || "";
  const actions = upd.state === "available" || upd.state === "opened"
    ? [btn(t("Download {version}", { version: v }), { icon: "download", onClick: openDownload })]
    : [btn(upd.state === "checking" ? t("Checking…") : t("Check for updates"), { icon: "reload", disabled: upd.state === "checking",
      onClick: () => checkUpdate(true) })];
  const auto = (value, ic, text) => el("button", { type: "button", class: "seg" + (!!info.auto_update === value ? " on" : ""),
    on: { click: () => desktopCall("set_auto_update", { enabled: value }).then(() => { info.auto_update = value; renderUpdate(); }) } },
    icon(ic), text);
  return [
    row(t("Check for updates"), info.auto_update ? t("When Translay opens and every 6 hours.") : t("Manually only."),
      el("div", { class: "segs" }, auto(true, "reload", t("Automatically")), auto(false, "x", t("Manually")))),
    row(`Translay ${info.version || ""}`, status, ...actions),
    upd.state === "available" || upd.state === "opened" ? updateNotes(upd.info?.notes) : null,
  ];
}

// Is there anything left to do? Jobs queued or processing (from all libraries, without pause),
// open downloads, exports in progress or a screen recording (in progress or uploading).
function desktopBusy() {
  if (typeof capBusy === "function" && capBusy()) return true;
  if (desktop.live) return true;  // live subtitles are still on screen
  const q = lib.queue || { jobs: [] };
  // with the queue stopped, the video being watched is still processed; what was stopped by hand doesn't count
  const pending = q.jobs.some((j) => j.state === "processing" || j.dl)
    || (!q.paused && q.jobs.some((j) => j.state === "queued" && !j.held));
  const exporting = (lib.exports || []).some((x) => x.state !== "done" && x.state !== "error");
  return pending || exporting || Object.keys(state.downloads || {}).length > 0;
}

// Every 15 s: two consecutive checks with no work (30 s) notify the app, which quits Translay only
// if the window is in the tray (minimized or visible doesn't count; the page can't know that).
let desktopIdle = 0;
setInterval(() => {
  if (!DESKTOP || typeof lib === "undefined") return;
  desktopIdle = desktopBusy() ? 0 : desktopIdle + 1;
  if (desktopIdle >= 2) desktopCall("quit_if_in_tray");
}, 15000);

// Settings' «Desktop app» page (web/js/app.js, PREF_BLOCKS)
function desktopPrefsBlocks() {
  const box = el("div", { class: "set-rows desk-rows" });
  const render = () => {
    const info = desktop.info || {};
    const choose = (value) => {
      desktopCall("set_close_to_tray", { enabled: value }).then(() => { info.close_to_tray = value; render(); });
    };
    const seg = (value, ic, text) => el("button", { type: "button", class: "seg" + (!!info.close_to_tray === value ? " on" : ""),
      on: { click: () => choose(value) } }, icon(ic), text);
    const row = (title, desc, ...ctl) => el("div", { class: "set-row" },
      el("div", { class: "set-text" }, el("strong", { text: title }), desc ? el("p", { class: "desk-path", text: desc }) : null),
      el("div", { class: "set-ctl" }, ...ctl));
    const liveSeg = (value, ic, text) => el("button", { type: "button", class: "seg" + (!!desktop.live === value ? " on" : ""),
      on: { click: () => setLiveSubs(value) } }, icon(ic), text);
    box.replaceChildren(
      row(t("Live subtitles"), t("The translation of what's playing on this computer, at the bottom of the screen and over any window. Clicks go through to the window behind. To move it, drag the handle that appears when you hover over it."),
        el("div", { class: "segs" }, liveSeg(false, "x", t("Hidden")), liveSeg(true, "captions", t("Shown")))),
      row(t("When closing the window"), info.close_to_tray
        ? t("Translay stays in the tray while there are jobs in the queue and closes when they finish. If the queue is stopped or empty, it closes right away.")
        : t("Translay closes completely."),
        el("div", { class: "segs" }, seg(false, "x", t("Quit")), seg(true, "tray", t("Minimize to the tray")))),
      row(t("Main library"), info.data_dir || "",
        btn(t("Open folder"), { icon: "folder", onClick: () => desktopCall("open_folder", { which: "data" }) }),
        btn(t("Change…"), { icon: "pencil", onClick: () => desktopCall("change_data_dir") })),
      row(t("Welcome"), t("The first-run steps, to change everything at once."),
        btn(t("Show the welcome"), { icon: "spark", onClick: () => desktopCall("show_welcome").catch(() => {}) })),
      row(t("Logs"), t("Server log, useful for reporting problems."),
        btn(t("Open folder"), { icon: "folder", onClick: () => desktopCall("open_folder", { which: "logs" }) })),
    );
  };
  const updBox = el("div", { class: "set-rows desk-rows" });
  const updRow = (title, desc, ...ctl) => el("div", { class: "set-row" },
    el("div", { class: "set-text" }, el("strong", { text: title }), desc ? el("p", { text: desc }) : null),
    el("div", { class: "set-ctl" }, ...ctl.filter(Boolean)));
  const renderUpd = () => updBox.replaceChildren(...updateRows(updRow).filter(Boolean));
  // what changes (check, download) shows up instantly while the page is open
  desktop.renderPrefs = () => { if (updBox.isConnected) renderUpd(); };
  desktop.renderLiveRow = () => { if (box.isConnected) render(); };
  render();
  renderUpd();
  if (!desktop.info) desktopCall("desktop_info").then((info) => { desktop.info = info; render(); renderUpd(); });
  return [[box, t("Window and data"), desktopVersion()], [updBox, t("Updates"), ""]];
}

function desktopVersion() {
  return desktop.info ? t("Translay {version} for Windows.", { version: desktop.info.version }) : "";
}

// after the other scripts: uses $ and setPref from app.js
/* ------------------------------------------------------------ first run */
// The window's first-run wizard (desktop/ui/wizard.js) already asked everything while Translay was installing:
// the choices arrive only once (take_welcome) and are saved with the same Settings preferences; the Main
// library takes its name, color, avatar and pattern. YouTube and access from other computers need the server:
// they are done here. The page's welcome (web/js/welcome.js) is left for the browser (no installer).
// welcome.js › maybeWelcome calls this with the settings and the library loaded.
const WELCOME_PREFS = ["app_mode", "target_lang", "transcribe_lang", "theme_mode", "accent_color", "home_bg",
  "agent_name", "agent_color", "agent_avatar", "language"];  // the language last: it changes the whole page
let desktopWelcomed = false;
async function desktopWelcome() {
  if (desktopWelcomed) return;
  desktopWelcomed = true;
  let w = null;
  try { w = await desktopCall("take_welcome"); } catch (e) { /* from before the wizard */ }
  if (w && typeof w === "object") applyDesktopWelcome(w);
  if (!prefs.welcomed) setPref("welcomed", true);
}

function applyDesktopWelcome(w) {
  const chosen = w.prefs && typeof w.prefs === "object" ? w.prefs : {};
  for (const key of WELCOME_PREFS) {
    const spec = prefsSchema.find((p) => p.key === key);
    const value = chosen[key];
    if (!spec || value === undefined || value === prefs[key]) continue;
    if (spec.options ? !spec.options.some(([o]) => o === value) : typeof value !== "string") continue;  // the server validates it again
    setPref(key, value);
  }
  applyTheme();
  const d = w.library;
  const main = vaults.list.find((v) => v.main) || vaults.list[0];
  if (d && main) {
    const name = String(d.name || "").trim().slice(0, 60) || main.name;
    const color = VAULT_COLORS.includes(d.color) ? d.color : main.color;
    const ic = VAULT_ICONS.some(([k]) => k === d.icon) ? d.icon : main.icon;
    const pattern = /^[a-z0-9]{0,12}$/.test(d.pattern || "") ? d.pattern || "" : main.pattern || "";
    if (name !== main.name || color !== main.color || ic !== main.icon || pattern !== (main.pattern || "")) {
      send({ type: "vault_update", id: main.id, name, color, icon: ic, pattern });
    }
  }
  if (w.network === true) send({ type: "admin_network", on: true });
  // YouTube: Settings on its account and the browser window to sign in (once it's known which one there is)
  if (w.youtube === true) {
    openPrefs("library");
    let tries = 0;
    const go = () => {
      if (canConnectYouTube(ytAcc.status)) {
        if (!ytAcc.status.connected) connectYouTube();
        $("#yt-account")?.scrollIntoView({ block: "center" });
      } else if (++tries < 30) setTimeout(go, 500);
    };
    setTimeout(go, 600);
  }
}

if (DESKTOP) document.addEventListener("DOMContentLoaded", initDesktop);
