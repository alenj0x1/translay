"use strict";
// Each collection's color: a solid, muted tone, derived from its name (always the same). The field of
// dots it had on top was removed (2026-11-14): headers use their banner's light (collLight).
// Icons by YouTube category; channels use their real avatar and banner (/chan/…).

// [primary (badge), background, dots]: dark and muted, always with color (none of the surfaces' gray)
const DOT_PALETTES = [
  ["#5b7db1", "#1f2a3a", "#3f5a80"],
  ["#3f9a8c", "#17302d", "#2f6e65"],
  ["#c0714f", "#33221c", "#7c4a35"],
  ["#9aa04f", "#262a18", "#5e6232"],
  ["#9a6aa8", "#2a1f2e", "#5f4469"],
  ["#c06a85", "#301e25", "#7a4455"],
  ["#b89a5e", "#2c2619", "#73603b"],
];

// seeded generator (FNV-1a + mixing): the same text always gives the same sequence
function seeded(text) {
  let h = 2166136261;
  for (const ch of String(text)) h = Math.imul(h ^ ch.codePointAt(0), 16777619);
  return () => {
    h = Math.imul(h ^ (h >>> 15), 2246822507);
    h = Math.imul(h ^ (h >>> 13), 3266489909);
    return ((h ^= h >>> 16) >>> 0) / 4294967296;
  };
}

const patternSeed = (key) => {
  try { return key + (localStorage.getItem("vt-pattern:" + key) || ""); } catch (e) { return key; }
};
function reshufflePattern(key) {
  try { localStorage.setItem("vt-pattern:" + key, String(Math.random()).slice(2, 8)); } catch (e) { /* no storage */ }
}

// mix of two #rrggbb colors (t: how much of b)
function mixHex(a, b, t) {
  const pa = [1, 3, 5].map((i) => parseInt(a.slice(i, i + 2), 16)), pb = [1, 3, 5].map((i) => parseInt(b.slice(i, i + 2), 16));
  return "#" + pa.map((x, i) => Math.round(x + (pb[i] - x) * t).toString(16).padStart(2, "0")).join("");
}

// fixed colors by key (libraries use their own color as the primary one)
const PALETTE_OVERRIDE = {};
function patternPalette(key) {
  const main = PALETTE_OVERRIDE[key];
  if (main) return [main, mixHex(main, "#141518", 0.7), mixHex(main, "#141518", 0.32)];
  const r = seeded(patternSeed(key));
  return DOT_PALETTES[Math.floor(r() * DOT_PALETTES.length)];
}

// the background of an element without an image (card with no thumbnail, library): its color, plain
function patternStyle(key) {
  return `background-color: ${patternPalette(key)[1]}`;
}

// an element with the background pattern (cols and rows remain for compatibility: the dots don't stretch)
function patternEl(key, cls) {
  return el("span", { class: "bau " + (cls || ""), "aria-hidden": "true", style: patternStyle(key) });
}

/* ------------------------------------------------------------ libraries */
// a library's banner: its pattern, with its color as the primary one
function vaultBanner(v, cls = "", cols = 16, rows = 3) {
  const key = `vault:${v.id}:${v.pattern || ""}`;
  if (/^#[0-9a-f]{6}$/i.test(v.color || "")) PALETTE_OVERRIDE[key] = v.color;
  return patternEl(key, "vbanner " + cls, cols, rows);
}

/* ------------------------------------------------------------ icons */
// YouTube's categories by their collection id (CATEGORIES in vt/library.py): name and icon
const CATEGORIES = i18nTrack({
  "cat-film-animation": [t("Film & animation"), "film"], "cat-autos-vehicles": [t("Autos & vehicles"), "car"],
  "cat-music": [t("Music"), "music"], "cat-pets-animals": [t("Pets & animals"), "paw"],
  "cat-sports": [t("Sports"), "ball"], "cat-travel-events": [t("Travel & events"), "plane"],
  "cat-gaming": [t("Video games"), "gamepad"], "cat-people-blogs": [t("People & blogs"), "chat"],
  "cat-comedy": [t("Comedy"), "smile"], "cat-entertainment": [t("Entertainment"), "star"],
  "cat-news-politics": [t("News & politics"), "news"], "cat-howto-style": [t("How-to & style"), "brush"],
  "cat-education": [t("Education"), "cap"], "cat-science-technology": [t("Science & technology"), "atom"],
  "cat-nonprofits-activism": [t("Nonprofits & activism"), "heart"],
});
const COLL_ICONS = ["bookmark", "star", "folder", "book", "globe", "music", "film", "flask", "heart", "atom", "cap", "plane"];
const AUTO_ICON = { home: "home", recent: "clock", all: "grid" };

function collIcon(c) {
  if (AUTO_ICON[c.id]) return AUTO_ICON[c.id];
  if (c.kind === "category") return CATEGORIES[c.id]?.[1] || "tag";
  if (c.kind === "channel") return "user";
  if (c.kind === "playlist") return "queue";
  const r = seeded(c.id + "·icon");
  return COLL_ICONS[Math.floor(r() * COLL_ICONS.length)];
}

const chanArt = (kind, name) => `/chan/${kind}/${encodeURIComponent(name)}`;

// collection badge: channel avatar or icon over its color
function collBadge(c, cls = "") {
  const color = patternPalette(c.id)[0];
  const b = el("span", { class: "cbadge " + cls, style: `--c: ${color}`, "aria-hidden": "true" }, icon(collIcon(c)));
  if (c.kind === "channel") {
    const img = el("img", { src: chanArt("avatar", c.name), alt: "", loading: "lazy" });
    img.addEventListener("load", () => b.classList.add("has-img"));
    img.addEventListener("error", () => img.remove());
    b.append(img);
  }
  return b;
}

// light behind a collection's header (like YouTube's ambient mode): the channel banner,
// or its videos' thumbnails, blurred and faint; with no image, the light of its color
function collLight(c) {
  const box = el("div", { class: "coll-light", "aria-hidden": "true" });
  const tint = () => box.replaceChildren(el("i", { class: "tint", style: `--c: ${patternPalette(c.id)[0]}` }));
  const thumbs = () => {
    const srcs = c.items.map((id) => lib.videos[id]?.thumb).filter(Boolean).slice(0, 4);
    if (srcs.length) box.replaceChildren(...srcs.map((src) => el("img", { src, alt: "", loading: "lazy" })));
    else tint();
  };
  if (c.kind === "channel") {
    const img = el("img", { src: chanArt("banner", c.name), alt: "" });
    img.addEventListener("error", thumbs);  // the channel has no banner: its videos
    box.append(img);
  } else thumbs();
  return box;
}

// collection banner: the channel's or its color (no longer used in headers: collLight)
function collBanner(c, onShuffle) {
  const b = el("div", { class: "cbanner" }, patternEl(c.id, "fill", 16, 3));
  if (c.kind === "channel") {
    const img = el("img", { src: chanArt("banner", c.name), alt: "", loading: "lazy" });
    img.addEventListener("load", () => b.classList.add("has-img"));
    img.addEventListener("error", () => img.remove());
    b.append(img);
  }
  if (onShuffle && c.kind !== "channel") {
    b.append(btn(t("Another pattern"), { icon: "shuffle", size: "xs", cls: "cb-shuffle", onClick: () => { reshufflePattern(c.id); onShuffle(); } }));
  }
  return b;
}
