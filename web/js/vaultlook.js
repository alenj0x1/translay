"use strict";
// How each library looks, without depending on the rest of the app: also used by the desktop app's first-run
// wizard (desktop/ui/wizard.js, copied by desktop/scripts/prepare.mjs).
//   VAULT_COLORS, VAULT_ICONS     the colors and avatars that can be chosen
//   newPattern()                  another seed for its pattern («Another pattern»)
//   vaultBadge(v, cls)            its avatar: the icon in white over its color (solid, chosen 2026-11-14)
//   vaultAscii(v, cols, rows)     its character field, in its color (banners and cards)
// Uses el(), icon() (web/js/ui.js), t() and i18nTrack() (web/js/i18n.js).

const VAULT_COLORS = ["#e4572e", "#f3a712", "#29bf12", "#00a5cf", "#7d5ba6", "#e84f9b", "#2b2d42", "#8d6e63"];
const newPattern = () => Math.random().toString(36).slice(2, 8);
const VAULT_ICONS = [["library", t("Library")], ["flask", t("Science")], ["smile", t("Humor")], ["music", t("Music")],
  ["book", t("Learning")], ["globe", t("World")], ["star", t("Favorites")], ["film", t("Movies")], ["heart", t("Likes")], ["atom", t("Technology")],
  ["cap", t("Education")], ["gamepad", t("Video games")], ["ball", t("Sports")], ["plane", t("Travel")], ["chat", t("Talks")],
  ["brush", t("Art and style")], ["news", t("News")], ["paw", t("Animals")]];
i18nTrack(VAULT_ICONS);  // when the language changes, its texts change too (i18n.js)

// badge: the library's icon over its color, solid (the pattern goes only on banners; chosen 2026-11-14)
function vaultBadge(v, cls = "") {
  const b = el("span", { class: ("vbadge " + cls).trim(), "aria-hidden": "true" }, icon(v.icon || "library"));
  b.style.setProperty("--vc", v.color || "var(--primary)");
  return b;
}

// character field by density (the style of the scenes, web/js/scenes.js), static: each library its own
const ASCII_RAMP = " .·:-=+*#%@";
function asciiField(seed, cols, rows) {
  let h = 2166136261;
  for (const ch of String(seed)) h = Math.imul(h ^ ch.charCodeAt(0), 16777619);
  const s = ((h >>> 0) % 1000) / 97;
  const out = [];
  for (let y = 0; y < rows; y++) {
    let line = "";
    for (let x = 0; x < cols; x++) {
      const v = (Math.sin(x * 0.16 + s * 1.7 + Math.sin(y * 0.45 + s) * 1.4) + Math.sin(y * 0.38 - x * 0.06 + s) + 1.4) / 3.6;
      line += ASCII_RAMP[Math.max(0, Math.min(10, Math.floor(v * v * 11)))];
    }
    out.push(line);
  }
  return out.join("\n");
}
function vaultAscii(v, cols, rows, cls) {
  const pre = el("pre", { class: "vascii " + cls, "aria-hidden": "true", text: asciiField(`${v.id}:${v.pattern || ""}`, cols, rows) });
  pre.style.setProperty("--vc", v.color || "var(--primary)");
  return pre;
}
