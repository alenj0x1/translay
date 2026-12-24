// Interface languages (vt/i18n.py): texts are written in English and t() looks them up in the catalogue of the app's
// language, which the server delivers before this file in /i18n.js (window.I18N). What it lacks shows in English.
//   t("Add")                              → "Agregar"
//   t("{n} videos left", { n: 3 })        → "Quedan 3 videos"
//   t("All@@feminine")                    → "Todas" (the context after @@ tells two translations apart; never shown)
//   translateDom(root)                    the fixed texts and attributes of index.html (and of fixed templates)
const I18N = window.I18N || { lang: "en", strings: {} };
document.documentElement.lang = I18N.lang;
const noContext = (s) => s.replace(/@@[\w ]+$/, "");

function t(text, vars) {
  let out = I18N.strings[text] || noContext(text);
  if (vars) out = out.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? vars[k] : m));
  return out;
}

// a language's name in the app's ("English", "inglés", "inglês")
const LANG_NAMES = {
  es: { en: "inglés", es: "español", pt: "portugués", it: "italiano", ja: "japonés", ko: "coreano" },  // language-guard: ok
  en: { en: "English", es: "Spanish", pt: "Portuguese", it: "Italian", ja: "Japanese", ko: "Korean" },
  pt: { en: "inglês", es: "espanhol", pt: "português", it: "italiano", ja: "japonês", ko: "coreano" },
};
function langName(code) {
  return (LANG_NAMES[I18N.lang] || LANG_NAMES.en)[code] || (code ? code.toUpperCase() : t("the original"));
}

// language videos are translated and dubbed into (Settings › Translate to; by default, the app's). applyPrefs updates it.
let TARGET = I18N.lang;
const targetLang = () => TARGET;
// date and number format of the app's language
const LOCALES = { es: "es-419", en: "en-US", pt: "pt-BR" };
let LOCALE = LOCALES[I18N.lang] || I18N.lang;

/* ------------------------------------------------------------ changing the language without reloading
   What was translated on load (tables of texts, nodes built once) is registered with i18nTrack. When the language
   changes: the new catalogue is downloaded, each translated text is recognized by its English original (the old
   catalogue backwards) and written in the new language, in the page and in what is registered; then the app redraws
   its views (texts with variables come out of t() again). */
const I18N_TRACKED = [];
function i18nTrack(x) { I18N_TRACKED.push(x); return x; }
const I18N_ATTRS_ALL = ["placeholder", "title", "aria-label", "data-tip", "alt", "data-label", "data-short"];
const I18N_CONTENT = "#transcript, #ag-msgs, .vtitle, .vdesc";  // content, not interface
const I18N_SKIP = I18N_CONTENT + ", textarea, [contenteditable]";  // what someone is writing (their labels do change)

async function switchLang(lang) {
  if (lang === I18N.lang) return false;
  const res = await fetch("i18n.js", { cache: "no-store" });
  const src = await res.text();
  const next = JSON.parse(src.slice(src.indexOf("{"), src.lastIndexOf("}") + 1));
  if (next.lang !== lang) return false;
  const oldLang = I18N.lang;
  // text in the previous language → original (in English, only those with a context need it)
  const back = new Map(Object.entries(I18N.strings).map(([k, v]) => [v, k]));
  const keys = new Set(Object.keys(oldLang === "en" ? next.strings : I18N.strings));
  if (oldLang === "en") for (const k of keys) if (noContext(k) !== k && !keys.has(noContext(k))) back.set(noContext(k), k);
  // the texts with variables («Connect with {name}»), as patterns that take the values out; only those with words of
  // their own, the longest first
  const words = (s) => s.replace(/\{\w+\}/g, "").replace(/[^\p{L}]/gu, "").length;
  const known = oldLang === "en" ? [...keys].map((k) => [k, noContext(k)]) : Object.entries(I18N.strings);
  const patterns = known.filter(([, s]) => /\{\w+\}/.test(s) && words(s) >= 5).sort((a, b) => words(b[1]) - words(a[1])).map(([k, s]) => {
    const names = [];
    const re = s.split(/(\{\w+\})/).map((x) => (/^\{\w+\}$/.test(x) ? (names.push(x.slice(1, -1)), "(.+?)") : x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))).join("");
    return { k, names, re: new RegExp(`^${re}$`, "su") };
  });
  // a language's name («Spanish»): alone on a control it goes capitalized, inside a text as langName writes it
  const langIn = (s, alone) => {
    const code = Object.keys(LANG_NAMES[oldLang]).find((c) => LANG_NAMES[oldLang][c].toLowerCase() === s.toLowerCase());
    const name = code && LANG_NAMES[next.lang][code];
    return name && alone ? name.charAt(0).toUpperCase() + name.slice(1) : name;
  };
  const fill = (s) => {
    for (const p of patterns) {
      const m = p.re.exec(s);
      if (m) return (next.strings[p.k] || noContext(p.k)).replace(/\{(\w+)\}/g, (x, n) => {
        const v = p.names.includes(n) ? m[p.names.indexOf(n) + 1] : x;
        return langIn(v) || v;
      });
    }
    return null;
  };
  const swap = (s) => {
    if (typeof s !== "string" || !s.trim()) return s;
    const lead = s.match(/^\s*/)[0], tail = s.match(/\s*$/)[0], core = s.trim();
    const orig = back.get(core) ?? (keys.has(core) ? core : null);
    const text = orig == null ? langIn(core, true) || fill(core) : next.strings[orig] || noContext(orig);
    return text == null ? s : lead + text + tail;
  };
  const walkDom = (root) => {
    if (!root) return;
    const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: (n) => (n.parentElement?.closest(I18N_SKIP) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT) });
    for (let n = w.nextNode(); n; n = w.nextNode()) { const v = swap(n.nodeValue); if (v !== n.nodeValue) n.nodeValue = v; }
    const all = root.nodeType === 1 ? [root, ...root.querySelectorAll("*")] : [...root.querySelectorAll("*")];
    for (const el of all) {
      if (el.closest(I18N_CONTENT)) continue;
      for (const a of I18N_ATTRS_ALL) { const v = el.getAttribute(a); if (v) { const nv = swap(v); if (nv !== v) el.setAttribute(a, nv); } }
    }
  };
  const walkData = (x, seen = new Set()) => {
    if (!x || typeof x !== "object" || seen.has(x)) return;
    seen.add(x);
    if (x instanceof Node) { walkDom(x); return; }
    for (const k of Object.keys(x)) {
      // ["all", "All"], {id: "all"}: the identifier isn't text, even if a text reads the same
      if (typeof x[k] === "string" && /^[a-z][\w-]*$/.test(x[k]) && (Array.isArray(x) ? k === "0" && x.length > 1 : /^(id|key|value|icon|kind|type)$/.test(k))) continue;
      if (typeof x[k] === "string") x[k] = swap(x[k]);
      else if (typeof x[k] === "object") walkData(x[k], seen);
    }
  };
  walkDom(document.body);
  for (const x of I18N_TRACKED) walkData(x);
  I18N.lang = next.lang;
  I18N.strings = next.strings;
  LOCALE = LOCALES[I18N.lang] || I18N.lang;
  document.documentElement.lang = I18N.lang;
  return true;
}

const I18N_ATTRS = ["placeholder", "title", "aria-label", "data-tip", "alt", "data-label"];
function translateDom(root = document.body) {
  if (!root) return;
  const own = (s) => (s && (I18N.strings[s] || noContext(s))) || s;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const s = n.nodeValue.trim();
    if (own(s) !== s) n.nodeValue = n.nodeValue.replace(s, () => own(s));
  }
  root.querySelectorAll("*").forEach((el) => {
    for (const a of I18N_ATTRS) {
      const v = el.getAttribute(a)?.trim();
      if (own(v) !== v) el.setAttribute(a, own(v));
    }
  });
}
