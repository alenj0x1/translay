"use strict";
// First-use welcome: a step-by-step dialog that appears the first time Translay is opened (without videos and without
// having seen it, preference "welcomed"), with “Skip” always at hand. Only in the browser (Docker, run.py): the desktop
// app asks the same and more in its own wizard while it installs (desktop/ui/wizard.js).
//   1 Language     that of the interface, the agent and the summaries (Settings › Usage › Language); starts with the system's
//   2 Library      name, color and avatar of the main library, with its banner preview
//   3 Appearance   mode, background and accent color; the app's real background changes behind the dialog
//   4 Agent        name, shape and color of the star (the same creator as in Settings › Agent)
// Each option is saved when chosen, as in Settings: closing halfway doesn't lose what was chosen.

const WELCOME_STEPS = i18nTrack([
  ["language", t("Language"), "globe"],
  ["library", t("Library"), "library"],
  ["appearance", t("Appearance"), "sun"],
  ["agent", t("Agent"), "agent"],
]);
const welcome = { step: 0, shown: false, lib: null, scene: "" };

// it opens by itself once: with the settings and the library loaded, on the computer of whoever installed Translay
function maybeWelcome() {
  if (welcome.shown || !prefsSchema.length || !lib.loaded) return;
  if (!(state.access?.local && state.access?.owner)) return;
  // in the desktop app, its first-use wizard already asked: what was chosen is applied (web/js/desktop.js)
  if (DESKTOP) { if (vaults.list.length) desktopWelcome(); return; }
  if (prefs.welcomed || Object.keys(lib.videos || {}).length) return;
  if (document.querySelector("dialog[open]")) return;  // another dialog open: next time
  openWelcome();
}

function openWelcome() {
  welcome.shown = true;
  welcome.step = 0;
  const main = vaults.list.find((v) => v.main) || vaults.list[0] || {};
  welcome.lib = { id: main.id, name: main.name || "", color: main.color || VAULT_COLORS[0], icon: main.icon || "library",
    pattern: main.pattern || "" };
  // the system language the first time: Settings saves it empty (“System”) and the server already uses it
  renderWelcome();
  const dlg = $("#welcome-dlg");
  dlg.showModal();
  dlg.addEventListener("close", finishWelcome, { once: true });
}

function finishWelcome() {
  document.activeElement?.blur?.();  // saves the text that was being typed
  saveWelcomeLib();
  setPref("welcomed", true);
}

function welcomeGo(step) {
  if (welcome.step === 1) saveWelcomeLib();
  welcome.step = Math.max(0, Math.min(WELCOME_STEPS.length - 1, step));
  renderWelcome();
}

function saveWelcomeLib() {
  const d = welcome.lib;
  if (!d?.id) return;
  const name = d.name.trim();
  const v = vaultById(d.id);
  if (v && (v.name !== name || v.color !== d.color || v.icon !== d.icon || (v.pattern || "") !== d.pattern) && name) {
    send({ type: "vault_update", id: d.id, name, color: d.color, icon: d.icon, pattern: d.pattern });
  }
}

const prefSpec = (key) => prefsSchema.find((p) => p.key === key);
function welcomeRow(key, label) {
  const p = prefSpec(key);
  if (!p) return null;
  return el("div", { class: "wl-row" }, el("span", { class: "label", text: label || p.label }), prefControl(p));
}

// ------------------------------------------------------------ steps
function welcomeLang() {
  const p = prefSpec("language");
  const cur = I18N.lang;
  const list = el("div", { class: "opt-list wl-langs" }, ...p.options.filter(([v]) => v).map(([value, name]) =>
    el("button", { type: "button", class: "code-theme" + (cur === value ? " on" : ""), "aria-pressed": String(cur === value),
      on: { click: () => { if (value !== cur) setPref("language", value); } } }, icon("globe"), name)));
  const stage = el("div", { class: "wl-stage wl-hello" }, el("span", { class: "wordmark", "data-size": "44" }));
  wordmark(stage.firstChild, 44);
  return [el("div", { class: "wl-opts" }, list), stage];
}

function welcomeLibrary() {
  const d = welcome.lib;
  const banner = el("div", { class: "vpreview wl-banner" });
  const paint = () => {
    const pv = { id: d.id || "new", color: d.color, icon: d.icon, pattern: d.pattern };
    banner.replaceChildren(vaultAscii(pv, 90, 14, "fill"), vaultBadge(pv, "xl"), el("strong", { text: d.name.trim() || t("Library") }));
  };
  const name = el("input", { class: "input", type: "text", maxlength: 60, autocomplete: "off", placeholder: t("Science, Comedy…"),
    "aria-label": t("Name") });
  name.value = d.name;
  name.addEventListener("input", () => { d.name = name.value; paint(); });
  const colors = el("div", { class: "vcolors wl-colors" }, ...VAULT_COLORS.map((c) => {
    const b = el("button", { type: "button", class: "vcolor" + (d.color === c ? " on" : ""), "aria-label": t("Color {color}", { color: c }),
      on: { click: () => { d.color = c; renderWelcome(); } } });
    b.style.setProperty("--vc", c);
    return b;
  }));
  const icons = el("div", { class: "vicons wl-icons" }, ...VAULT_ICONS.map(([ic, lbl]) =>
    el("button", { type: "button", class: "btn vicon" + (d.icon === ic ? " on" : ""), title: lbl, "aria-label": lbl,
      on: { click: () => { d.icon = ic; renderWelcome(); } } }, icon(ic))));
  const reshuffle = btn(t("Another pattern"), { icon: "shuffle", size: "sm", variant: "ghost",
    onClick: () => { d.pattern = newPattern(); renderWelcome(); } });
  paint();
  return [el("div", { class: "wl-opts" },
    el("label", { class: "wl-row" }, el("span", { class: "label", text: t("Name") }), name),
    el("div", { class: "wl-row" }, el("span", { class: "label", text: t("Color") }), colors),
    el("div", { class: "wl-row" }, el("span", { class: "label", text: t("Avatar") }), icons)),
  el("div", { class: "wl-stage" }, banner, el("div", { class: "vpreview-acts" }, reshuffle))];
}

function welcomeLook() {
  const p = prefSpec("home_bg");
  const cur = homeBgMode();
  const ICON = { translay: "mic", journey: "arrow", moon: "moon", earth: "globe", clouds: "sun", seabed: "globe", reef: "flask", whale: "music", sunset: "theme", jellyfish: "spark", abyss: "eye", shipwreck: "drive", "spiders": "atom", "spiders and dog": "paw" };
  // your own image is chosen in Settings: here, only the scenes
  const scenes = el("div", { class: "opt-list wl-scenes" }, ...p.options.filter(([v]) => SCENES[v]).map(([value, text]) =>
    el("button", { type: "button", class: "code-theme" + (cur === value ? " on" : ""), "aria-pressed": String(cur === value),
      on: { click: () => { setPref("home_bg", value); renderWelcome(); } } }, icon(ICON[value] || "film"), text)));
  // the preview is the real scene, with the chosen accent color and mode
  let stage = $("#welcome-dlg .wl-scene");
  if (!stage || welcome.scene !== cur) {
    stage = el("div", { class: "wl-stage wl-scene", "aria-hidden": "true" });
    welcome.scene = cur;
    requestAnimationFrame(() => mountScene(stage, cur));
  }
  return [el("div", { class: "wl-opts" },
    welcomeRow("theme_mode", t("Mode")),
    el("div", { class: "wl-row" }, el("span", { class: "label", text: t("Background") }), scenes),
    welcomeRow("accent_color")), stage];
}

// the creator already brings its big star going through its gestures: it takes the full width, with no other preview beside it
function welcomeAgent() {
  return [el("div", { class: "wl-opts" }, welcomeRow("agent_name"), welcomeRow("agent_color"), welcomeRow("agent_avatar"))];
}

const WELCOME_BODY = [welcomeLang, welcomeLibrary, welcomeLook, welcomeAgent];

function renderWelcome() {
  const dlg = $("#welcome-dlg");
  const last = welcome.step === WELCOME_STEPS.length - 1;
  $("#wl-tabs").replaceChildren(...WELCOME_STEPS.map(([, label, ic], i) =>
    el("button", { type: "button", class: "seg" + (i === welcome.step ? " on" : ""), "aria-current": i === welcome.step ? "step" : null,
      on: { click: () => welcomeGo(i) } }, icon(ic), label)));
  const [opts, stage = null] = WELCOME_BODY[welcome.step]();
  const body = $("#wl-body");
  const focused = document.activeElement;
  // the agent panel and the scene are moved, not rebuilt: that way they don't flicker when choosing something
  body.dataset.step = WELCOME_STEPS[welcome.step][0];
  body.replaceChildren(...[opts, stage].filter(Boolean));
  if (focused?.isConnected) focused.focus();
  $("#wl-back").hidden = welcome.step === 0;
  $("#wl-back").textContent = t("Back@@step");  // when the language changes, its own (not that of another text with the same translation)
  $("#wl-skip").textContent = t("Skip");
  setBtn($("#wl-next"), last ? t("Get started") : t("Next@@singular"), last ? "check" : "arrow");
  dlg.querySelector(".dlg-actions").classList.toggle("first", welcome.step === 0);
}

$("#wl-back").addEventListener("click", () => welcomeGo(welcome.step - 1));
$("#wl-next").addEventListener("click", () => {
  if (welcome.step < WELCOME_STEPS.length - 1) welcomeGo(welcome.step + 1);
  else $("#welcome-dlg").close();
});
$("#wl-skip").addEventListener("click", () => $("#welcome-dlg").close());
// what is chosen with the Settings controls (mode, color, avatar, name) redraws the step
$("#wl-body").addEventListener("click", (e) => {
  if (e.target.closest(".wl-row button")) setTimeout(renderWelcome);
});
