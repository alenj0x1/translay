"use strict";
// Storage (vt/storage.py): how much space each thing of Translay takes and what can be freed.
// Settings → Storage. Nothing is deleted without confirming. Uses the globals of app.js and ui.js.

const storage = { data: null, more: false, busy: "" };

const STORAGE_SUMMARY = el("div", { class: "pref st-pref", id: "pref-storage" }, el("div", { class: "pref-ctl" }));
const STORAGE_LIBS = el("div", { class: "pref st-pref" }, el("div", { class: "pref-ctl" }));
const STORAGE_LARGEST = el("div", { class: "pref st-pref" }, el("div", { class: "pref-ctl" }));
const STORAGE_MODELS = el("div", { class: "pref st-pref" }, el("div", { class: "pref-ctl" }));
const STORAGE_APP = el("div", { class: "pref st-pref" }, el("div", { class: "pref-ctl" }));

const stBytes = (b) => fmtBytes(b) || "0 B";
const stSum = (libs, k) => libs.reduce((n, l) => n + (l[k]?.bytes || 0), 0);
const stCount = (libs, k) => libs.reduce((n, l) => n + (l[k]?.count || 0), 0);
const stN = (n) => n.toLocaleString(LOCALE);
// "today", "yesterday", "5 days ago", "2 months ago"
function stAgo(ts) {
  const days = Math.floor((Date.now() / 1000 - ts) / 86400);
  if (days < 1) return t("today");
  if (days < 2) return t("yesterday");
  if (days < 60) return t("{n} days ago", { n: days });
  return t("{n} months ago", { n: Math.round(days / 30) });
}
function stDur(s) {
  const m = Math.round((s || 0) / 60);
  return m >= 60 ? `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")} min` : m ? `${m} min` : t("less than 1 min");
}

function storageScan() {
  if (can("owner")) send({ type: "storage_scan" });
}

async function storageFree(msg, title, text, okLabel) {
  if (!(await confirmDlg(title, text, okLabel))) return;
  storage.busy = msg.what + (msg.repo || "") + (msg.videos || []).join();
  renderStorage();
  send({ type: "storage_free", ...msg });
}

// row: icon (with the color of its type in the bar) · name and detail · size and action
const ST_COLOR = { download: "media", film: "media", check: "media", spark: "models", speaker: "voice", book: "text",
  trash: "trash", x: "trash" };
function stRow(ic, title, detail, bytes, action) {
  return el("div", { class: "trow st-row" },
    el("span", { class: `trow-ic c-${ST_COLOR[ic] || "other"}` }, icon(ic)),
    el("div", { class: "vinfo" }, el("strong", { text: title }),
      ...[detail].flat().filter(Boolean).map((t) => el("small", { text: t }))),
    el("div", { class: "vacts" }, bytes != null ? el("span", { class: "st-size", text: bytes === "…" ? t("Measuring…") : stBytes(bytes) }) : null, action));
}

function freeBtn(label, key, onClick, ic = "trash") {
  const busy = storage.busy === key;
  return btn(busy ? t("Freeing up…") : label, { icon: ic, size: "sm", variant: "ghost", disabled: !!storage.busy, onClick });
}

function renderStorage() {
  const d = storage.data;
  const ctl = (b) => b.querySelector(".pref-ctl");
  if (!d) {
    ctl(STORAGE_SUMMARY).replaceChildren(el("div", { class: "st-skel" }, el("i"), el("i"), el("i")));
    for (const b of [STORAGE_LIBS, STORAGE_LARGEST, STORAGE_MODELS, STORAGE_APP]) ctl(b).replaceChildren();
    return;
  }
  const libs = d.libraries;
  const many = libs.length > 1;
  const by = (k) => many ? libs.filter((l) => l[k]?.bytes).map((l) => `${l.name} ${stBytes(l[k].bytes)}`).join(" · ") : "";
  const models = d.models.reduce((n, m) => n + m.bytes, 0);
  const other = (d.extra.exports || 0) + (d.extra.labs || 0) + (d.extra.session || 0) + (d.install || 0);
  const parts = [
    [t("Downloads"), stSum(libs, "media"), "media"], [t("Models"), models, "models"],
    [t("Voice in {lang}", { lang: langName(targetLang()) }), stSum(libs, "dubs"), "voice"],
    [t("Text and thumbnails"), stSum(libs, "text"), "text"], [t("Trash and loose files"), stSum(libs, "trash") + stSum(libs, "loose"), "trash"],
    [t("Other"), other, "other"],
  ].filter(([, b]) => b > 0);
  const total = parts.reduce((n, [, b]) => n + b, 0) || 1;

  // summary: bar by type and the free space of each disk
  ctl(STORAGE_SUMMARY).replaceChildren(
    el("div", { class: "st-total" }, el("strong", { text: stBytes(total) }),
      el("span", { text: d.disks.map((x) => t("{size} free on {path}", { size: stBytes(x.free), path: x.path.replace(/\\$/, "") })).join(" · ") })),
    el("div", { class: "st-bar" }, ...parts.map(([t, b, c]) => el("i", { class: `c-${c}`, style: `flex-grow:${b}`, title: `${t} ${stBytes(b)}` }))),
    el("div", { class: "st-legend" }, ...parts.map(([t, b, c]) => el("span", {}, el("i", { class: `c-${c}` }), `${t} `, el("b", { text: stBytes(b) })))));

  // libraries (added up; with several, the detail per library)
  const free = stSum(libs, "free"), nFree = stCount(libs, "free");
  const loose = stSum(libs, "loose"), trashB = stSum(libs, "trash");
  ctl(STORAGE_LIBS).replaceChildren(el("div", { class: "vrows" },
    stRow("download", t("Downloads"), [stCount(libs, "media") === 1 ? t("1 video or audio file") : t("{n} videos and audio files", { n: stN(stCount(libs, "media")) }), by("media")].filter(Boolean).join(" · "),
      stSum(libs, "media"), null),
    nFree ? stRow("film", t("Untranslated"), nFree === 1 ? t("1 download that was never translated") : t("{n} downloads that were never translated", { n: stN(nFree) }),
      free, freeBtn(t("Free up"), "untranslated", () => storageFree({ what: "untranslated" },
        nFree === 1 ? t("Free up 1 untranslated download?") : t("Free up {n} untranslated downloads?", { n: stN(nFree) }),
        t("The copy on this computer is deleted ({size}). The videos stay in the library and are downloaded again when you open or export them.", { size: stBytes(free) }),
        t("Free up")))) : null,
    stSum(libs, "dubs") ? stRow("speaker", t("Voice in {lang}", { lang: langName(targetLang()) }), by("dubs") || t("The dubbed sentences of each video"), stSum(libs, "dubs"), null) : null,
    stSum(libs, "text") ? stRow("book", t("Text and thumbnails"), by("text") || t("Transcripts, voices, people and thumbnails"), stSum(libs, "text"), null) : null,
    trashB ? stRow("trash", t("Trash"), t("Emptied automatically after 30 days"), trashB,
      freeBtn(t("Empty"), "trash", () => storageFree({ what: "trash" }, t("Empty the trash?"),
        t("Everything in it is deleted forever."), t("Empty the trash")))) : null,
    loose ? stRow("x", t("Loose files"), stCount(libs, "loose") === 1 ? t("1 file with no video or incomplete")
      : t("{n} files with no video or incomplete", { n: stN(stCount(libs, "loose")) }), loose,
      freeBtn(t("Delete@@erase"), "loose", () => storageFree({ what: "loose" }, t("Delete the loose files?"),
        t("They don't belong to any video in your libraries ({size}).", { size: stBytes(loose) }), t("Delete@@erase")))) : null));

  // what takes up the most: one at a time
  const items = d.largest;
  const shown = storage.more ? items : items.slice(0, 8);
  ctl(STORAGE_LARGEST).replaceChildren(items.length ? el("div", { class: "vrows" }, ...shown.map((x) =>
    stRow(x.translated ? "check" : "film", x.title, [stDur(x.duration), x.translated ? t("Translated") : t("Untranslated"),
      many ? libs.find((l) => l.id === x.vault)?.name : ""].filter(Boolean).join(" · "), x.bytes,
      freeBtn(t("Free up"), "videos" + x.video, () => storageFree({ what: "videos", vault: x.vault, videos: [x.video] },
        t("Free up “{title}”?", { title: x.title }),
        x.translated ? t("The copy on this computer is deleted ({size}). It stays in the library and is downloaded again when you open it. The translation and voice are kept.", { size: stBytes(x.bytes) })
          : t("The copy on this computer is deleted ({size}). It stays in the library and is downloaded again when you open it.", { size: stBytes(x.bytes) }),
        t("Free up")))))) : emptyState("download", t("No downloads"), t("Downloads from YouTube or links will appear here, sorted by size.")),
  ...(items.length > 8 ? [el("div", { class: "acts" }, btn(storage.more ? t("Show less") : t("Show {n} more", { n: items.length - 8 }), { icon: "chevron", size: "sm", variant: "ghost",
    onClick: () => { storage.more = !storage.more; renderStorage(); } }))] : []));

  // models: what they are for, which profiles use them and when they were last used
  const since = new Date((d.usage_since || Date.now() / 1000) * 1000).toLocaleDateString(LOCALE, { day: "numeric", month: "short" });
  const lastUse = (m) => m.in_use ? t("In use now") : m.used ? t("Last used {when}", { when: stAgo(m.used) }) : t("Unused since {date}", { date: since });
  // the agent's ones don't depend on the profile: the agent picks them (or you, in Settings › Agent) and they are deleted one by one
  const profilesOf = (m) => m.agent ? t("Agent model") : m.profiles.length ? t("Profiles {list}", { list: m.profiles.join(", ") }) : t("No profile uses it");
  ctl(STORAGE_MODELS).replaceChildren(d.models.length ? el("div", { class: "vrows" }, ...d.models.map((m) =>
    stRow("spark", m.label, [m.purpose, `${lastUse(m)} · ${profilesOf(m)}`], m.bytes, m.in_use ? el("span", { class: "chip ok", text: t("In use") })
      : freeBtn(t("Delete@@erase"), "model" + m.repo, () => storageFree({ what: "model", repo: m.repo }, t("Delete {name}?", { name: m.label }),
        t("{purpose}. {last}. {why} Frees {size}.", { purpose: m.purpose, last: lastUse(m), size: stBytes(m.bytes),
          why: m.agent ? t("If the agent needs it again, it is downloaded again ({size}).", { size: stBytes(m.bytes) })
            : m.profiles.length ? t("Used by the profiles {list}: if you switch to one, it is downloaded again ({size}).", { list: m.profiles.join(", "), size: stBytes(m.bytes) })
            : t("No profile uses it.") }), t("Delete the model")))))) :
    emptyState("spark", t("No models downloaded"), t("They are downloaded the first time they are used.")),
  ...(() => {  // all at once: everything the profile you use doesn't need
    const off = d.models.filter((m) => !m.in_use && !m.agent);
    const bytes = off.reduce((n, m) => n + m.bytes, 0);
    return off.length > 1 ? [el("div", { class: "acts" }, freeBtn(t("Delete those your profile doesn't use · {size}", { size: stBytes(bytes) }), "unused_models",
      () => storageFree({ what: "unused_models" }, t("Delete {n} models your profile doesn't use?", { n: off.length }),
        t("{list}. Frees {size}. If you switch to a profile that uses any of them, it is downloaded again.", { list: off.map((m) => m.label).join(", "), size: stBytes(bytes) }),
        t("Delete the models"))))] : [];
  })());

  // of the app
  const x = d.extra;
  const app = [
    x.exports ? stRow("zip", t("Exports to download"), t("Removed automatically after 24 h"), x.exports,
      freeBtn(t("Delete@@erase"), "exports", () => storageFree({ what: "exports" }, t("Delete the exports?"),
        t("Files you already downloaded stay in your downloads folder."), t("Delete@@erase")))) : null,
    d.has_install ? stRow("update", t("Install cache"), t("Packages that only speed up the next update"), d.install ?? "…",
      d.install ? freeBtn(t("Delete@@erase"), "install", () => storageFree({ what: "install" }, t("Delete the install cache?"),
        t("Frees {size}. The next update downloads the packages again.", { size: stBytes(d.install) }), t("Delete@@erase"))) : null) : null,
    x.labs ? stRow("flask", t("Performance measurements"), t("Development tests (data/labs)"), x.labs,
      freeBtn(t("Delete@@erase"), "labs", () => storageFree({ what: "labs" }, t("Delete the measurements?"),
        t("Frees {size}. Translay doesn't use them: they come from development tests.", { size: stBytes(x.labs) }), t("Delete@@erase")))) : null,
    x.session ? stRow("user", t("YouTube session"), t("Separate browser for the YouTube session"), x.session, null) : null,
  ].filter(Boolean);
  ctl(STORAGE_APP).replaceChildren(el("div", { class: "vrows" }, ...app));
  STORAGE_APP.closest(".set-group")?.toggleAttribute("hidden", !app.length);
}

// messages from the server (web/js/app.js · onMessage)
function storageUpdate(m) {
  storage.data = m;
  storage.busy = "";
  if (lib.prefSec === "storage") renderStorage();
}
function storageError() {  // "vault_error" while it was being freed: the button comes back
  if (storage.busy) { storage.busy = ""; renderStorage(); }
}
function storageFreed(m) {
  storage.busy = "";
  toast(m.bytes ? t("{size} freed.", { size: stBytes(m.bytes) }) : t("Nothing to free up"), "ok");
}
