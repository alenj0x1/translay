"use strict";
// Appearance: mode system | light | dark → the color block "light" or "dark"
// from web/css/tokens.css.

const systemDark = window.matchMedia("(prefers-color-scheme: dark)");

function themeBase(mode) {
  return mode === "light" ? "light" : mode === "dark" ? "dark" : systemDark.matches ? "dark" : "light";
}

function applyTheme(p = prefs) {
  const block = themeBase(p.theme_mode);
  const root = document.documentElement;
  if (root.dataset.theme && root.dataset.theme !== block) {
    // no transitions during the change: each button animated its gray from one theme to the other (flicker)
    root.classList.add("theme-switch");
    requestAnimationFrame(() => requestAnimationFrame(() => root.classList.remove("theme-switch")));
  }
  root.dataset.theme = block;
  if (typeof applyCodeTheme === "function") applyCodeTheme();  // code blocks follow the mode
  try { localStorage.setItem("vt-theme-block", block); } catch (e) { /* no storage */ }
}

systemDark.addEventListener("change", () => {
  if (typeof prefs !== "undefined" && (prefs.theme_mode || "system") === "system") applyTheme();
});
