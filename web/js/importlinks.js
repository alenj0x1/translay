"use strict";
// Add several links at once and a .csv list with thousands of links.
// Shares the global scope with app.js (loaded right after it).

/* ------------------------------------------------------------ several links */
// YouTube and Dropbox links (vt/links.py)
function ytLinks(text) {
  const found = text.match(/(?:https?:\/\/)?(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)\/[^\s,;"'<>]+/gi) || [];
  const dbx = text.match(/(?:https?:\/\/)?(?:www\.)?dropbox\.com\/[^\s,;"'<>]+/gi) || [];
  return [...new Set([...found, ...dbx])];
}
// Dropbox: only links to a video or audio file (not to a folder)
const MEDIA_EXT = /\.(mp4|m4v|webm|mkv|mov|avi|ts|flv|wmv|3gp|mpg|mpeg|mp3|m4a|wav|ogg|opus|flac|aac)$/i;
function classify(url) {
  const dbx = url.match(/dropbox\.com(\/[^?#\s]+)/i);
  if (dbx) return MEDIA_EXT.test(dbx[1]) && dbx[1].split("/").filter(Boolean).length >= 3
    ? { kind: "video", key: "dbx:" + dbx[1], link: true } : null;
  const v = (url.match(/(?:v=|youtu\.be\/|shorts\/|live\/)([\w-]{11})/) || [])[1];
  const list = (url.match(/[?&]list=([\w-]{10,})/) || [])[1];
  if (v) return { kind: "video", key: v };
  if (list && !/^(RD|UL)/.test(list)) return { kind: "playlist", key: list };
  return null;
}
/* ------------------------------------------------------------ import from .csv */
const isCsv = (f) => /\.csv$/i.test(f.name) || f.type === "text/csv";

// CSV with quotes and separator , ; or tab (whichever appears most in the first line)
function parseCsv(text) {
  const first = text.split(/\r?\n/, 1)[0] || "";
  const sep = [",", ";", "\t"].sort((a, b) => first.split(b).length - first.split(a).length)[0];
  const rows = [];
  let row = [], cell = "", quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; }
      else if (c === '"') quoted = false;
      else cell += c;
    } else if (c === '"') quoted = true;
    else if (c === sep) { row.push(cell); cell = ""; }
    else if (c === "\n" || c === "\r") {
      if (c === "\r" && text[i + 1] === "\n") i++;
      row.push(cell); rows.push(row); row = []; cell = "";
    } else cell += c;
  }
  if (cell || row.length) { row.push(cell); rows.push(row); }
  return rows;
}

// links from any cell; bare IDs only if a column is named id / video_id / youtube_id
function linksFromCsv(text) {
  const rows = parseCsv(text.replace(/^﻿/, ""));
  const links = new Set(ytLinks(text));
  const header = (rows[0] || []).map((h) => h.trim().toLowerCase().replace(/[\s-]+/g, "_"));
  const idCols = header.map((h, i) => (/^(id|video_?id|youtube_?id|yt_?id)$/.test(h) ? i : -1)).filter((i) => i >= 0);
  for (const r of rows.slice(1)) {
    for (const i of idCols) {
      const v = (r[i] || "").trim();
      // a real id mixes letters, digits or hyphens; a common word ("Engineering") doesn't count
      if (/^[\w-]{11}$/.test(v) && !/^[A-Za-z][a-z]+$/.test(v)) links.add(`https://youtu.be/${v}`);
    }
  }
  return [...links];
}

async function importCsvFile(file, append = false) {
  const links = linksFromCsv(await file.text());
  if (!links.length) { toast(t("“{name}” has no YouTube or Dropbox links.", { name: file.name }), "warn"); return; }
  if (append && $("#multi-dlg").open) {
    const prev = $("#multi-text").value.trim();
    $("#multi-text").value = (prev ? prev + "\n" : "") + links.join("\n");
    updateMulti();
  } else {
    openMulti(links.join("\n"));
  }
}

function multiParsed() {
  const seen = new Set();
  const out = [];
  for (const u of ytLinks($("#multi-text").value)) {
    const c = classify(u);
    if (c && !seen.has(c.kind + c.key)) { seen.add(c.kind + c.key); out.push({ url: u, ...c }); }
  }
  return out;
}
function updateMulti() {
  const items = multiParsed();
  const nv = items.filter((x) => x.kind === "video").length;
  const np = items.length - nv;
  const known = items.filter((x) => x.kind === "video" && !x.link && lib.videos["yt_" + x.key]).length;
  const parts = [];
  if (nv) parts.push(nv === 1 ? t("1 video") : t("{n} videos", { n: nv }));
  if (np) parts.push(np === 1 ? t("1 playlist") : t("{n} playlists", { n: np }));
  if (known) parts.push(known === 1 ? t("1 is already in the library") : t("{n} are already in the library", { n: known }));
  $("#multi-sum").textContent = cap(parts.join(" · ")) || t("No YouTube or Dropbox links");
  $("#multi-go").disabled = !items.length;
}
// target: id of the collection or category where what is imported is saved (from its header)
function openMulti(text = "", target = "") {
  $("#multi-text").value = text;
  const sel = $("#multi-coll");
  sel.replaceChildren(new Option(t("No collection"), ""));
  const own = lib.collections.filter((x) => x.kind === "own");
  if (own.length) {
    const g = el("optgroup", { label: t("Collections") });
    for (const c of own) g.append(new Option(c.name, c.id));
    sel.append(g);
  }
  // the YouTube categories (web/js/patterns.js) and the existing ones
  const cats = Object.entries({ ...Object.fromEntries(Object.entries(CATEGORIES).map(([id, [name]]) => [id, name])),
    ...Object.fromEntries(lib.collections.filter((x) => x.kind === "category").map((c) => [c.id, c.name])) })
    .sort((a, b) => a[1].localeCompare(b[1], LOCALE));
  const g = el("optgroup", { label: t("Categories") });
  for (const [id, name] of cats) g.append(new Option(name, id));
  sel.append(g);
  sel.value = target;
  dropdown(sel, (o) => {
    if (!o.value) return icon("x");
    const c = lib.collections.find((x) => x.id === o.value) || { id: o.value, name: o.textContent, kind: o.value.startsWith("cat-") ? "category" : "own" };
    return collBadge(c);
  });
  updateMulti();
  $("#yt-url").value = ""; updateImportBtn();
  $("#multi-dlg").showModal();
  $("#multi-text").focus();
}
$("#multi-text").addEventListener("input", updateMulti);
$("#multi-csv").addEventListener("change", (e) => {
  for (const f of e.target.files) importCsvFile(f, true);
  e.target.value = "";
});
$("#multi-dlg").addEventListener("close", () => {
  if ($("#multi-dlg").returnValue !== "ok") {
    importTask = "";
    $("#multi-coll").value = "";  // canceled: the chosen collection doesn't stick for the next import
    return;
  }
  const items = multiParsed();
  if (!items.length) return;
  importVideos(items.map((x) => x.url));
  $("#multi-coll").value = "";
});

window.addEventListener("DOMContentLoaded", async () => {
  const params = new URLSearchParams(location.search);
  if (params.get("yt")) {
    const go = () => (state.ready ? openYouTube(params.get("yt")) : setTimeout(go, 300));
    go();
  }
  const src = params.get("src");
  if (src) {
    const abs = new URL(src, location.href).href;
    loadVideo(abs, await sha256(abs), decodeURIComponent(abs.split("/").pop()));
  }
});
