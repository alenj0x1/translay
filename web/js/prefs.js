"use strict";
// Settings: the home with its blocks, each page with its options (vt/prefs.py) and the search.
// Shares the global scope with app.js (loaded right after it).

/* ------------------------------------------------------------ preferences */
// what was changed here that the server hasn't confirmed yet: a «prefs» notice from an earlier change carries the old
// value and must not overwrite it (on saving two things in a row, the previous one showed for an instant)
const prefsPending = {};
function setPref(key, value) {
  prefs[key] = value;
  prefsPending[key] = { value, until: Date.now() + 3000 };
  send({ type: "prefs_set", key, value });
  if (key === "app_mode") applyAppMode();
  if (key === "gpu_level") send({ type: "perf_get" });  // «Live», the timings and each profile's warnings depend on it
  if (key.startsWith("accent_") && typeof syncAccent === "function") syncAccent();
  if (key.startsWith("agent_") && typeof refreshAgentPreviews === "function") { refreshAgentPreviews(); renderAgent(); }
  if (key === "agent_device") { state.agentModels = null; }  // changes which one fits and which is recommended
  if (key.startsWith("home_bg") && typeof syncSceneBg === "function") syncSceneBg();
  if (key.startsWith("home_bg") && currentView() === "library" && typeof renderHome === "function" && lib.sel === "home") renderHome();
}

function applyPrefs(m) {
  if (typeof syncExportOpts === "function") setTimeout(syncExportOpts);  // the Export folder, in the dialog
  prefsSchema = m.schema;
  prefsSections = m.sections || [];
  prefsAltSections = m.alt_sections || {};
  prefsGroups = m.groups || [];
  if (DESKTOP) prefsSections = [...prefsSections, DESKTOP_SECTION];  // web/js/desktop.js
  // where to save exports is chosen only on this computer (from another one, the browser downloads it)
  if (!(state.access?.local && state.access?.owner)) prefsSections = prefsSections.filter(([k]) => k !== "export");
  prefsVaultKeys = m.vault_keys || [];
  const before = JSON.stringify(prefs);
  prefs = { ...prefs, ...m.values };
  for (const [k, p] of Object.entries(prefsPending)) {
    if (m.values[k] === p.value || Date.now() > p.until) delete prefsPending[k];  // confirmed (or it didn't arrive)
    else prefs[k] = p.value;
  }
  TARGET = prefs.target_lang || m.lang || I18N.lang;  // i18n.js
  // another app language: without reloading (i18n.js › switchLang); then everything that has text is redrawn
  if (m.lang && m.lang !== I18N.lang && !langSwitching) {
    langSwitching = true;
    switchLang(m.lang).catch((e) => console.warn("language:", e)).finally(() => {
      langSwitching = false;
      prefsSigSeen = "";  // Settings is redrawn entirely, with its schema in the new language
      applyPrefs(m);
      rerenderForLang();
    });
    return;
  }
  applyTheme();
  if (typeof syncSceneBg === "function") syncSceneBg();
  applyAppMode();
  if (typeof syncAccent === "function") syncAccent();
  setLayout(!state.translates || prefs.layout !== "split", false);
  applySubs();
  if (typeof applyCodeTheme === "function") applyCodeTheme();
  if (typeof renderAgent === "function") renderAgent();
  if (state.audio) state.audio.orig.gain.value = origLevel();
  if (typeof bgSync === "function") bgSync();
  // the confirmation of a change made here brings nothing new: Settings isn't redrawn (with «Random» several
  // arrived in a row and the page flickered)
  const same = JSON.stringify(prefs) === before && prefsSigSeen === JSON.stringify([m.schema?.length, m.sections, m.lang]);
  prefsSigSeen = JSON.stringify([m.schema?.length, m.sections, m.lang]);
  if (!same) renderPrefs();
  if (typeof renderLibrary === "function") renderLibrary();
  if (typeof maybeWelcome === "function") maybeWelcome();  // the first time: the welcome (web/js/welcome.js)
}
let prefsSigSeen = "";
let langSwitching = false;
// after changing language: each view is drawn again with t() in the new language (the fixed text was already
// changed by switchLang); what is open stays open
function rerenderForLang() {
  const call = (name, ...a) => { try { if (typeof window[name] === "function") window[name](...a); } catch (e) { console.warn(name, e); } };
  for (const f of ["renderVaultBtn", "renderSideVault", "renderLibrary", "renderTranscript", "renderSummary", "renderAgent",
    "renderQueuePanel", "renderPower", "applySubs", "renderPeople", "renderUpNext", "agentTabLabel"]) call(f);
  if ($("#welcome-dlg")?.open) call("renderWelcome");
  if (typeof renderActive === "function") renderActive(true);
  document.title = state.videoName ? `${state.videoName} · Translay` : "Translay";
}

const YT_IMPORT = $("#yt-import");
const YT_ACCOUNT = $("#yt-account");
// Settings as in an app: the sections on the left (one page each) and,
// on the page, the options grouped with their description. The custom blocks
// (libraries, glossary, YouTube session, access) go as one more group.
// Settings › Performance › Diagnostics: a file with the version, the system and the latest errors (vt/diag.py) to
// send it if something fails. On this computer it goes to Downloads and is shown in Explorer; from another, it downloads.
const DIAG_STATUS = el("p", { class: "set-desc diag-status", hidden: true });
const DIAG_BTN = btn(t("Save report"), { icon: "download", variant: "ghost", onClick: () => {
  DIAG_BTN.disabled = true;
  setBtn(DIAG_BTN, t("Saving…"));
  send({ type: "diag_report" });
  // no response (offline): the button becomes available again
  setTimeout(() => { if (DIAG_BTN.disabled) { DIAG_BTN.disabled = false; setBtn(DIAG_BTN, t("Save report")); } }, 20000);
} });
const DIAG_BLOCK = el("div", { class: "set-rows" }, el("div", { class: "set-row" },
  el("div", { class: "set-text" }, el("strong", { text: t("Diagnostics report") }),
    el("p", { text: t("The version, the system and the latest errors in a text file. Nothing is sent by itself: you attach it if something fails.") }),
    DIAG_STATUS),
  el("div", { class: "set-ctl" }, DIAG_BTN)));
i18nTrack(DIAG_BLOCK);  // when the language changes, its texts change too (i18n.js)
function diagReportDone(m) {
  DIAG_BTN.disabled = false;
  setBtn(DIAG_BTN, t("Save report"));
  DIAG_STATUS.hidden = false;
  if (m.path) {
    DIAG_STATUS.textContent = t("Saved to Downloads: {name}", { name: m.name });
    return;
  }
  const a = el("a", { href: URL.createObjectURL(new Blob([m.text || ""], { type: "text/plain" })), download: m.name });
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  DIAG_STATUS.textContent = t("Downloaded: {name}", { name: m.name });
}

const PREF_BLOCKS = {
  desktop: () => desktopPrefsBlocks(),
  libraries: () => [[VAULTS_BLOCK, t("Your libraries"), t("Open, edit, change access to or delete a library. They can be in another folder or drive.")]],
  glossary: () => [[GLOSSARY_BLOCK, t("Terms"), t("If the translation is left empty, the term stays as in the original (names, brands, acronyms). When you save, the phrases that use it are translated again.")]],
  library: () => [[YT_ACCOUNT, t("YouTube account"), t("Sign in once in a browser window. Translay saves only the YouTube cookies, encrypted, and renews them automatically. A secondary account is recommended.")],
    [YT_IMPORT, t("Import session"), t("Import the session from a browser on this computer or upload a cookies.txt file. Only YouTube cookies are saved.")]],
  performance: () => {
    perfStart();
    renderPerf();
    return [[PERF_HW, t("Your computer"), ""], [PERF_PROFILE, t("Profile"), t("Models Translay uses. Times and status are based on real measurements on computers similar to yours.")],
      [PERF_LIMITS, t("Limits"), t("Computer resources Translay can use. RAM and CPU limits apply immediately.")],
      [PERF_ALERTS, t("Alerts"), ""], [DIAG_BLOCK, t("Diagnostics"), ""]];
  },
  storage: () => {
    storageScan();
    renderStorage();
    return [[STORAGE_SUMMARY, t("Space used"), ""],
      [STORAGE_LIBS, t("Libraries"), t("Freed videos stay in the library and download again when you open them.")],
      [STORAGE_LARGEST, t("Largest space use"), ""],
      [STORAGE_MODELS, t("Models"), t("The ones in the profile you use can't be deleted. The rest download again if you need them.")],
      [STORAGE_APP, "Translay", ""]];
  },
  trash: () => { if (can("owner")) send({ type: "trash_list" }); return [[TRASH_BLOCK, t("In the trash"), t("Items are deleted automatically after 30 days.")]]; },
  access: () => [
    [ACC.owner, t("Owner password"), t("Lets you sign in as the owner from other computers. It isn't asked for on this computer.")],
    [ACC.net, t("Access from other computers"), t("Lets other computers and phones on your local network open Translay.")],
    [ACC.libs, t("Access to each library"), t("Private, password-protected or public, and whether guests can only view or also import.")],
    [ACC.keys, t("API keys"), t("So other apps and scripts can use Translay. Each key works for all libraries or one, read-only or read-write.")],
    [ACC.hooks, "Webhooks", t("Notifications to other apps when an event happens: a video ready, queue changes, downloads, exports…")],
  ],
};
i18nTrack(PREF_BLOCKS);  // when the language changes, its texts change too (i18n.js)

function prefControl(p) {
  if (p.key === "theme_mode") return appearanceRow(p);
  let opts = p.type === "bool" ? [[true, t("Yes")], [false, t("No")]] : p.options;
  if (p.key === "summary_model" && state.summaryRec) {  // «Automatic» says which one it uses on this computer
    const rec = p.options.find(([k]) => k === state.summaryRec);
    opts = opts.map(([k, lbl]) => [k, k === "auto" && rec ? t("Automatic ({name})", { name: rec[1] }) : lbl]);
  }
  if (p.key === "export_ask") return exportAskRow(p);
  if (p.key === "accent_color") return accentRow(p);
  if (p.key === "code_theme") return codeThemeRow(p);
  if (p.key === "agent_color") return swatchRow(p);
  if (p.key === "agent_avatar") return avatarRow(p);
  if (p.key === "agent_model") return agentModelRow(p);
  if (p.key === "home_bg") return homeBgRow(p);
  if (p.type === "text") return textRow(p);
  if (p.type === "range") return rangeRow(p);
  if (p.type === "bool") {  // switch
    const on = prefs[p.key] === true;
    return el("button", { type: "button", class: "switch" + (on ? " on" : ""), role: "switch", "aria-checked": String(on), "aria-label": p.label,
      on: { click: () => { setPref(p.key, !on); if (p.key === "notify" && !on) requestNotify(); renderPrefs(); } } }, el("i"));
  }
  if (opts.length > 4) {  // many options: dropdown list (as a group they don't fit in one row)
    // the <option> holds the position: the value comes back with its type (number, text…)
    const sel = el("select", { class: "select", "aria-label": p.label,
      on: { change: (e) => { setPref(p.key, opts[+e.target.value][0]); renderPrefs(); } } },
      ...opts.map(([value, text], i) => el("option", { value: String(i), text, selected: prefs[p.key] === value })));
    return el("div", { class: "pref-dd" }, sel);
  }
  return el("div", { class: "segs" }, ...opts.map(([value, text]) => el("button", { type: "button", class: "seg" + (prefs[p.key] === value ? " on" : ""),
    on: { click: () => { setPref(p.key, value); renderPrefs(); } } }, text)));
}

// a quantity: custom slider with the value in numbers. You drag it wherever you want and it pauses for an
// instant at the usual levels (soft stops); double click returns to the default value; wheel and arrows
// adjust one step at a time. Saved on release. With `names`, the value reads in words and `onShow(x)` follows each move.
function rangeRow(p) {
  let v = prefs[p.key] ?? p.default;
  const pct = (x) => ((x - p.min) / (p.max - p.min)) * 100;
  const fill = el("i", { class: "rg-fill" });
  const thumb = el("b", { class: "rg-thumb" });
  const track = el("div", { class: "rg-track" }, fill, thumb);
  const out = el("output", { class: "rg-val" });
  const box = el("div", { class: "rg", role: "slider", tabindex: "0", "aria-label": p.label,
    "aria-valuemin": p.min, "aria-valuemax": p.max }, track, out);
  const show = (x) => {
    v = x;
    fill.style.width = thumb.style.left = `${pct(x)}%`;
    out.textContent = p.names?.[x] ?? `${x} ${p.unit || ""}`.trim();
    box.setAttribute("aria-valuenow", x);
    if (p.names) box.setAttribute("aria-valuetext", p.names[x]);
    p.onShow?.(x);
  };
  const clamp = (x) => Math.min(p.max, Math.max(p.min, Math.round(x / p.step) * p.step));
  const save = () => { if (v !== prefs[p.key]) setPref(p.key, v); };
  const at = (e) => {
    const r = track.getBoundingClientRect();
    let x = p.min + ((e.clientX - r.left) / r.width) * (p.max - p.min);
    const stop = (p.stops || []).find((s) => Math.abs(s - x) <= (p.max - p.min) * 0.03);  // soft stop
    return clamp(stop ?? x);
  };
  box.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    box.setPointerCapture(e.pointerId);
    box.classList.add("drag");
    show(at(e));
    const move = (ev) => show(at(ev));
    const up = () => { box.classList.remove("drag"); box.removeEventListener("pointermove", move); save(); };
    box.addEventListener("pointermove", move);
    box.addEventListener("pointerup", up, { once: true });
    box.addEventListener("pointercancel", up, { once: true });
  });
  box.addEventListener("dblclick", () => { show(p.default); save(); });
  box.addEventListener("keydown", (e) => {
    const to = { ArrowRight: v + p.step, ArrowUp: v + p.step, ArrowLeft: v - p.step, ArrowDown: v - p.step, Home: p.min, End: p.max }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    show(clamp(to));
    save();
  });
  box.addEventListener("wheel", (e) => {
    e.preventDefault();
    show(clamp(v + (e.deltaY < 0 ? 1 : -1) * p.step));
    clearTimeout(box._t);
    box._t = setTimeout(save, 400);
  }, { passive: false });
  show(v);
  return box;
}

// accent color: swatches (the first, the theme's); with «Color of each library» the library's wins
function accentRow(p) {
  const cur = prefs.accent_color || "";
  return el("div", { class: "vcolors accent-colors" + (prefs.accent_lib ? " off" : "") }, ...p.options.map(([value, name]) =>
    el("button", { type: "button", class: "vcolor" + (value ? " split" : " theme") + (cur === value ? " on" : ""), title: name,
      "aria-label": name, "aria-pressed": String(cur === value), style: value ? `--vc: ${value}` : null,
      on: { click: () => { setPref(p.key, value); renderPrefs(); } } }, value ? splitSwatch() : icon("theme"))));
}

// free text (the agent's name and tone): saved when you stop typing
function textRow(p) {
  const multi = !!p.multiline;
  const f = el(multi ? "textarea" : "input", { class: multi ? "area pref-text" : "field pref-text", maxlength: p.max || 200,
    "aria-label": p.label, rows: multi ? 3 : null, placeholder: p.key === "agent_tone"
      ? t("Example: explain it to me like I'm just starting out, with examples and bullet points") : p.label });
  f.value = prefs[p.key] ?? "";
  let timer;
  const save = () => { clearTimeout(timer); const v = f.value.trim(); if (v !== (prefs[p.key] ?? "")) setPref(p.key, v); };
  f.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(save, 700); });
  f.addEventListener("blur", save);
  return el("div", { class: "pref-textwrap" + (multi ? " multi" : "") }, f);
}

const HOME_PREVIEW_W = 1120;
// home background: the options on the left and, beside them, the real home
// (the same light and the same hero as web/js/home.js, with what you're still watching)
function homeBgRow(p) {
  const cur = homeBgMode();
  const ICON = { translay: "mic", journey: "arrow", moon: "moon", earth: "globe", clouds: "sun", seabed: "globe", reef: "flask", whale: "music", sunset: "theme", jellyfish: "spark", abyss: "eye", shipwreck: "drive", "spiders": "atom", "spiders and dog": "paw", image: "upload" };
  const list = el("div", { class: "opt-list" }, ...p.options.map(([value, text]) => el("button", { type: "button",
    class: "code-theme" + (cur === value ? " on" : ""), "aria-pressed": String(cur === value), on: { click: () => {
      if (value === "image" && !prefs.home_bg_rev) { pickHomeBg(); return; }  // no image yet: choose it first
      setPref(p.key, value); renderPrefs();
    } } }, icon(ICON[value] || "film"), text)),
    cur === "image" ? btn(t("Change image"), { icon: "upload", size: "sm", variant: "ghost", onClick: pickHomeBg }) : null);
  const lead = typeof heroVideo === "function" ? heroVideo() : null;
  // the home is built at desktop size (HOME_PREVIEW_W) and scaled down whole: a faithful miniature, nothing squeezed
  const first = typeof homeRows === "function" ? homeRows(lead?.v.id)[0] : null;  // and the first row, as in the home
  const stage = el("div", { class: "hp-stage" }, homeLight(lead?.v, cur, true),
    lead ? hero(lead) : el("p", { class: "home-preview-empty", text: t("What you're still watching will show up here") }),
    first ? row(first) : null);
  const preview = el("div", { class: "home-preview", "aria-label": t("Home preview") }, stage);
  const fit = () => {
    const k = preview.clientWidth / HOME_PREVIEW_W;
    stage.style.transform = `scale(${k})`;
    preview.style.height = `${Math.round(stage.offsetHeight * k)}px`;
  };
  new ResizeObserver(fit).observe(preview);
  new ResizeObserver(fit).observe(stage);
  return el("div", { class: "opt-split" }, list, preview);
}

// the custom image: scaled down in the browser (up to 1920 px, JPEG) and saved in data/ui/home-bg.jpg
function pickHomeBg() {
  const f = el("input", { type: "file", accept: "image/*" });
  f.addEventListener("change", async () => {
    const file = f.files[0];
    if (!file) return;
    try {
      const bmp = await createImageBitmap(file);
      const k = Math.min(1, 1920 / bmp.width);
      const c = el("canvas", { width: Math.round(bmp.width * k), height: Math.round(bmp.height * k) });
      c.getContext("2d").drawImage(bmp, 0, 0, c.width, c.height);
      const blob = await new Promise((ok) => c.toBlob(ok, "image/jpeg", 0.85));
      const r = await fetch("/api/home-bg", { method: "PUT", body: blob });
      if (!r.ok) throw new Error(await r.text());
      setPref("home_bg_rev", String(Date.now()));
      setPref("home_bg", "image");
      renderPrefs();
    } catch {
      toast(t("That image couldn't be used. Try another one."));
    }
  });
  f.click();
}

// custom color (the agent's): swatches like the accent color ones
function swatchRow(p) {
  const cur = prefs[p.key] || "";
  return el("div", { class: "vcolors", "data-pref": p.key }, ...p.options.map(([value, name]) =>
    el("button", { type: "button", class: "vcolor" + (value ? "" : " theme") + (cur === value ? " on" : ""), title: name, "data-v": value,
      "aria-label": name, "aria-pressed": String(cur === value), style: value ? `--vc: ${value}` : null,
      on: { click: () => { setPref(p.key, value); renderPrefs(); if (typeof renderAgent === "function") renderAgent(); } } },
    value ? null : icon("theme"))));
}

// agent model: grouped by whether they are compatible with this computer, with their lab quality and their size
// (vt/agentsvc.py › catalog); «Automatic» says which one it would use
// lab quality: word and color (green to amber; «Unreliable», the one that makes up answers, in a muted red)
const QUALITY_LEVEL = (q) => (q == null ? null : q >= 0.97 ? [t("Excellent"), "exc"] : q >= 0.9 ? [t("Very good"), "good"]
  : q >= 0.8 ? [t("Good"), "ok"] : [t("Basic"), "low"]);
function agentModelRow(p) {
  const cat = state.agentModels;
  if (!cat) send({ type: "agent_models" });  // arrives in a moment and the page is redrawn
  const info = new Map((cat?.models || []).map((m) => [m.key, m]));
  const name = (k) => info.get(k)?.name || (p.options.find(([v]) => v === k) || [k, k])[1];
  const gb = (m) => `${m.gb.toLocaleString(LOCALE, { maximumFractionDigits: 1 })} GB`;
  const opt = (k, text, hint) => { const o = new Option(text, k, false, (prefs[p.key] || "auto") === k); if (hint) o._hint = hint; return o; };
  const sel = el("select", { class: "select", "aria-label": p.label, on: { change: (e) => { setPref(p.key, e.target.value); renderPrefs(); } } });
  sel.append(opt("auto", cat?.recommended ? t("Automatic ({name})", { name: name(cat.recommended) }) : t("Automatic")));
  if (cat) {
    const ms = [...info.values()].sort((a, b) => (b.quality ?? 0) - (a.quality ?? 0));
    const hint = (m) => () => {
      const [word, tone] = m.honest ? QUALITY_LEVEL(m.quality) || ["", ""] : [t("Unreliable"), "bad"];
      return el("kbd", { class: "model-hint" }, word ? el("b", { class: "q-" + tone, text: word }) : null,
        word ? " · " : "", m.downloaded ? t("downloaded") : gb(m));
    };
    const groups = [
      [t("Recommended"), ms.filter((m) => m.key === cat.recommended)],
      [t("Compatible"), ms.filter((m) => m.key !== cat.recommended && m.fits && !m.slow)],
      [t("Slow on this computer"), ms.filter((m) => m.key !== cat.recommended && m.fits && m.slow)],
      [t("Need more memory"), ms.filter((m) => m.key !== cat.recommended && !m.fits)],
    ];
    for (const [label, list] of groups) {
      if (!list.length) continue;
      const g = el("optgroup", { label });
      for (const m of list) g.append(opt(m.key, m.name, hint(m)));
      sel.append(g);
    }
  } else {
    for (const [k, t] of p.options) if (k !== "auto") sel.append(opt(k, t));
  }
  return el("div", { class: "pref-model" }, el("div", { class: "pref-dd" }, sel), agentModelFile(cat));
}

// the file of the model that will be used: downloaded, downloading (progress on the button) or «Download» in advance
function agentModelFile(cat) {
  const key = prefs.agent_model && prefs.agent_model !== "auto" ? prefs.agent_model : cat?.recommended;
  const m = cat?.models.find((x) => x.key === key);
  if (!m) return null;
  const size = `${m.gb.toLocaleString(LOCALE, { maximumFractionDigits: 1 })} GB`;
  if (m.downloaded) return el("p", { class: "pref-model-file" }, icon("check"), t("Downloaded · {size}", { size }));
  if (!canImport()) return el("p", { class: "pref-model-file", text: t("Downloads with the first question · {size}", { size }) });
  const busy = m.downloading != null;
  return btn(busy ? t("Downloading {pct} %", { pct: m.downloading }) : t("Download · {size}", { size }), { icon: "download", size: "sm", variant: "ghost",
    disabled: busy, onClick: () => { m.downloading = 0; send({ type: "agent_model_download", key: m.key }); renderPrefs(); } });
}

// agent avatar: line icons, the chosen one with its color
// the agent creator (web/js/star.js): the big star with its states and, beside it, each part with its swatch
// the creator's big star is always the same element: Settings is redrawn on saving (and again when the
// server confirms), and this way the transition from one star to another goes on without being cut
// (the states, the change from one star to another and each part's swatches are in web/js/star.js)
const starStage = { el: null, key: null, state: "", timer: null };
function avatarRow(p) {
  const look = agentLook();
  const key = () => JSON.stringify(agentLook()) + (prefs.agent_color || themeStarColor());
  const current = () => starSvg(agentLook(), null, starStage.state);
  if (!starStage.el) {
    starStage.el = el("div", { class: "star-big" }, current());
    starStage.el.addEventListener("click", agentBoop);  // touching it: it gets happy (web/js/agentview.js)
    starStage.key = key();
    // the preview cycles through its gestures on its own: idle, thinking and answering (no selector: chosen 2026-11-14)
    starStage.timer = setInterval(() => {
      if (!starStage.el.isConnected) return;
      starStage.state = STAR_STATES[(STAR_STATES.indexOf(starStage.state) + 1) % STAR_STATES.length];
      starStage.el.querySelector(".agent-star:not(.leaving)")?.setAttribute("class", ("agent-star " + starStage.state).trim());
    }, 2600);
  }
  const stage = starStage.el;
  const sync = () => {  // if something changed (here, another color, the server), the new one comes in over the previous one
    if (starStage.key !== key()) { starStage.key = key(); starSwap(stage, current()); }
  };
  sync();
  const opts = {};  // part → its buttons (to mark the chosen one and redraw their swatches)
  const refresh = () => {
    const now = agentLook();
    for (const [k, buttons] of Object.entries(opts)) {
      for (const b of buttons) {
        const on = now[k] === b.dataset.v;
        b.classList.toggle("on", on);
        b.setAttribute("aria-pressed", String(on));
        b.replaceChildren(starThumb({ ...now, [k]: b.dataset.v }, k));
      }
    }
    sync();
  };
  const save = (patch) => {
    setPref(p.key, JSON.stringify({ ...agentLook(), ...patch }));
    if (typeof renderAgent === "function") renderAgent();
    if (typeof refreshAgentPreviews === "function") refreshAgentPreviews();
  };
  const part = (k, label) => {
    opts[k] = STAR_PARTS[k].map(([value, name]) => {
      const b = el("button", { type: "button", class: "star-opt" + (look[k] === value ? " on" : ""), title: name, "aria-label": name,
        "aria-pressed": String(look[k] === value), "data-v": value }, starThumb({ ...look, [k]: value }, k));
      b.addEventListener("click", () => { if (agentLook()[k] !== value) { save({ [k]: value }); refresh(); } });
      return b;
    });
    // 4 at a time, large, with arrows to see the previous and next ones (web/js/ui.js › carousel)
    return el("div", { class: "star-part" }, el("span", { text: label }),
      carousel(opts[k], { per: 4, start: opts[k].find((b) => b.classList.contains("on")), label }));
  };
  // random: all the parts and the color, without redrawing the page (the color, in its row, is marked separately)
  const random = btn(t("Random"), { icon: "dice", size: "sm", variant: "ghost", onClick: () => {
    const pick = (a) => a[Math.floor(Math.random() * a.length)];
    const now = agentLook();
    const patch = Object.fromEntries(Object.keys(STAR_PARTS).map((k) => [k, pick(STAR_PARTS[k].filter(([v]) => v !== now[k]))[0]]));
    const colors = (prefsSchema.find((x) => x.key === "agent_color")?.options || []).map((o) => o[0]).filter((c) => c && c !== prefs.agent_color);
    if (colors.length) {
      setPref("agent_color", pick(colors));
      document.querySelectorAll('[data-pref="agent_color"] [data-v]').forEach((x) => x.classList.toggle("on", x.dataset.v === prefs.agent_color));
    }
    save(patch);
    refresh();
  } });
  return el("div", { class: "star-maker" }, el("div", { class: "star-stage" }, stage, random),
    el("div", { class: "star-parts" }, part("shape", t("Shape")), part("eyes", t("Eyes")), part("mouth", t("Mouth")),
      part("cheeks", t("Cheeks")), part("acc", t("Accessory"))));
}

// code colors (web/js/codetheme.js): the themes on the left and, beside them, how an example looks
function codeThemeRow(p) {
  const cur = CODE_THEMES[prefs.code_theme] ? prefs.code_theme : CODE_THEME_DEFAULT;
  const pre = el("pre", { class: "code-sample" });
  pre.append(highlight(CODE_SAMPLE));
  const list = el("div", { class: "code-themes opt-list" }, ...p.options.map(([value, name]) => {
    const t = codeThemeFor(value);  // its swatch in the version for the current mode (light or dark)
    return el("button", { type: "button", class: "code-theme" + (cur === value ? " on" : ""), "aria-pressed": String(cur === value),
      style: `--b: ${t.bg}; --c1: ${t.kw}; --c2: ${t.str}; --c3: ${t.fn}; --c4: ${t.com}`,
      on: { click: () => { setPref(p.key, value); applyCodeTheme(value); renderPrefs(); } } },
    el("i", { class: "code-swatch" }, el("b"), el("b"), el("b"), el("b")), name);
  }));
  return el("div", { class: "opt-split" }, list, pre);
}

// where to save exports: ask or a fixed folder (chosen with the Windows dialog)
function exportAskRow(p) {
  const dir = prefs.export_dir || "";
  const fixed = prefs.export_ask === "folder" && dir;
  return el("div", { class: "segs" },
    el("button", { type: "button", class: "seg" + (fixed ? "" : " on"), on: { click: () => { setPref("export_ask", "ask"); renderPrefs(); } } }, t("Ask")),
    el("button", { type: "button", class: "seg" + (fixed ? " on" : ""), title: dir,
      on: { click: () => { if (!dir || fixed) send({ type: "export_pick_folder" }); else { setPref("export_ask", "folder"); renderPrefs(); } } } },
    icon("folder"), dir ? shortPath(dir) : t("Choose folder")));
}

function renderPrefs() {
  const nav = $("#prefs-nav");
  const body = $("#prefs-body");
  // typing on this same page (a password, a URL): redraw on leaving the box,
  // not halfway through (a notice from another tab would wipe what was typed)
  const f = document.activeElement;
  if (f && body.contains(f) && f.matches("input:not([type=checkbox]):not([type=radio]):not([type=range]), textarea")
      && body.dataset.sec === lib.prefSec) {
    if (!renderPrefs.pending) {
      renderPrefs.pending = true;
      f.addEventListener("blur", () => setTimeout(() => { renderPrefs.pending = false; renderPrefs(); }, 400), { once: true });
    }
    return;
  }
  $("#stash").append(YT_ACCOUNT, YT_IMPORT, GLOSSARY_BLOCK, VAULTS_BLOCK, TRASH_BLOCK,
    STORAGE_SUMMARY, STORAGE_LIBS, STORAGE_LARGEST, STORAGE_MODELS, STORAGE_APP, PERF_HW, PERF_PROFILE, PERF_LIMITS, PERF_ALERTS,
    ...Object.values(ACC));  // put back on their page
  if (!prefsSections.length) return;
  if (lib.prefSec === "youtube") lib.prefSec = "library";  // YouTube is now under Add and download
  if (!lib.prefSec || !prefsSections.some(([k]) => k === lib.prefSec)) lib.prefSec = "home";
  if (typeof syncRoute === "function" && currentView() === "prefs") syncRoute();
  const vaultKeys = new Set(prefsVaultKeys);
  const vaultName = typeof currentVault === "function" && vaults.list.length > 1 ? currentVault().name : "";
  // pages and options of a single mode (Settings › Usage): when only transcribing, the translation ones don't appear
  const mode = transcribeMode() ? "transcribe" : "translate";
  const sections = prefsSections.filter((s) => !s[4] || s[4] === mode).map((s) =>
    mode === "transcribe" && prefsAltSections[s[0]] ? [s[0], ...prefsAltSections[s[0]], s[3]] : s);
  if (lib.prefSec !== "home" && !sections.some(([k]) => k === lib.prefSec)) lib.prefSec = "home";
  // the sidebar: the home and, below, the sections by block (as in the home)
  const navItem = (k, title, ic) => el("button", { type: "button", class: "item" + (k === lib.prefSec ? " active" : ""),
    on: { click: () => { lib.prefSec = k; renderPrefs(); body.scrollTop = 0; } } }, el("span", {}, icon(ic || "sliders"), title));
  nav.replaceChildren(...prefsBlocks(sections).flatMap(([g, list]) => [el("h4", { text: g }), ...list.map(([k, title, , ic]) => navItem(k, title, ic))]));
  if (lib.prefSec === "home") {
    body.replaceChildren(renderPrefsHome(sections));
    body.dataset.sec = lib.prefSec;
    return;
  }
  const [sec, title, desc] = sections.find(([k]) => k === lib.prefSec);
  // back to the Settings home (also with the header's Settings button)
  const back = el("button", { type: "button", class: "pref-back", on: { click: () => { lib.prefSec = "home"; renderPrefs(); body.scrollTop = 0; } } },
    icon("chevron"), t("Settings"));
  const page = el("div", { class: "pref-page" },
    el("header", { class: "pref-head" }, back, el("h2", { text: title }), desc ? el("p", { text: desc }) : null,
      vaultName && prefsSchema.some((p) => p.section === sec && vaultKeys.has(p.key)) || sec === "glossary" && vaultName
        ? el("span", { class: "pref-scope" }, vaultBadge(currentVault(), "xs"), t("Saved in “{name}”@@future", { name: vaultName })) : null));
  // options, by group
  const groups = new Map();
  for (const base of prefsSchema.filter((x) => x.section === sec && (!x.only || x.only === mode))) {
    const p = mode === "transcribe" && base.alt ? { ...base, ...base.alt } : base;
    if (!groups.has(p.group)) groups.set(p.group, []);
    groups.get(p.group).push(p);
  }
  for (const [g, items] of groups) {
    const rows = items.map((p) => {
      const ctl = prefControl(p);
      if (!ctl) return null;
      // a long text (the agent's tone) or the code themes grid: full width, below the title
      const wide = (p.type === "text" && p.multiline) || p.key === "code_theme" || p.key === "home_bg";
      return el("div", { class: "set-row" + (wide ? " wide" : ""), id: `pref-${p.key}` },
        el("div", { class: "set-text" }, el("strong", { text: p.label }), p.desc ? el("p", { text: p.desc }) : null),
        el("div", { class: "set-ctl" }, ctl));
    }).filter(Boolean);
    // a group with a single option doesn't repeat its title (the option already has it)
    if (rows.length) page.append(el("section", { class: "set-group" }, g && rows.length > 1 ? el("h3", { text: g }) : null, el("div", { class: "set-rows" }, ...rows)));
  }
  // the page's own blocks
  if (sec === "libraries") renderVaultsPref();
  if (sec === "access") renderAdmin();
  for (const [block, t, d] of (PREF_BLOCKS[sec] ? PREF_BLOCKS[sec]() : [])) {
    page.append(el("section", { class: "set-group block" }, el("h3", { text: t }), d ? el("p", { class: "set-desc", text: d }) : null, block));
  }
  // Settings › Agent: the preview is the same when the page is redrawn (it doesn't go back up on changing something)
  let keep = null;
  if (sec === "agent" && typeof agentPreview === "function") {
    const old = body.querySelector(".pref-split-side .ag-preview");
    keep = old ? [old, old.querySelector(".ag-scroll").scrollTop] : null;
    if (old) refreshAgentPreviews();
    const [head, ...rest] = page.children;
    page.replaceChildren(head, el("div", { class: "pref-split" }, el("div", { class: "pref-split-main" }, ...rest),
      el("aside", { class: "pref-split-side" }, old || agentPreview())));
  }
  body.replaceChildren(page);
  if (keep) keep[0].querySelector(".ag-scroll").scrollTop = keep[1];
  body.dataset.sec = lib.prefSec;
}
// the sections spread across their blocks; those in none, in an untitled one at the end
function prefsBlocks(sections) {
  const byKey = new Map(sections.map((s) => [s[0], s]));
  const used = new Set();
  const out = prefsGroups.map(([g, keys]) => [g, keys.filter((k) => byKey.has(k)).map((k) => { used.add(k); return byKey.get(k); })])
    .filter(([, list]) => list.length);
  const rest = sections.filter((s) => !used.has(s[0]));
  if (rest.length) out.push([t("More"), rest]);
  return out;
}

// the Settings home: one card per section (icon, title and what's inside), by block, and a search that
// also finds each section's options («subtitles» leads to Audio and subtitles)
function renderPrefsHome(sections) {
  const grid = el("div", { class: "set-home-grid" });
  const draw = (q) => {
    q = (q || "").trim().toLowerCase();
    const hit = (s) => !q || [s[1], s[2], ...prefsSchema.filter((p) => p.section === s[0]).flatMap((p) => [p.label, p.desc])]
      .some((t) => (t || "").toLowerCase().includes(q));
    const blocks = prefsBlocks(sections).map(([g, list]) => [g, list.filter(hit)]).filter(([, list]) => list.length);
    grid.replaceChildren(...(blocks.length ? blocks.map(([g, list]) => el("section", { class: "set-home-block" },
      el("h3", { text: g }),
      el("div", { class: "set-cards" }, ...list.map(([k, title, desc, ic]) => el("button", { type: "button", class: "set-card",
        on: { click: () => { lib.prefSec = k; renderPrefs(); $("#prefs-body").scrollTop = 0; } } },
        el("span", { class: "set-card-ic" }, icon(ic || "sliders")), el("strong", { text: title }), desc ? el("p", { text: desc }) : null)))))
      : [emptyState("search", t("No results"), t("Try another word, like “subtitles” or “model”."))]));
  };
  const input = el("input", { type: "search", placeholder: t("Search settings"), "aria-label": t("Search settings"),
    on: { input: (e) => draw(e.target.value) } });
  draw("");
  return el("div", { class: "pref-page set-home" },
    el("header", { class: "pref-head set-home-head" }, el("h2", { text: t("Settings") }),
      el("label", { class: "field set-search" }, icon("search"), input)),
    grid);
}
function markPrefsNav() {}  // (before: an index that followed the scroll; now each section is its own page)
function openPrefs(sec) {
  lib.prefSec = sec;
  setView("prefs");
  renderPrefs();
}

// Appearance: the mode, with icons.
function appearanceRow(p) {
  const choose = (value) => {
    setPref(p.key, value);
    applyTheme();
    renderPrefs();
  };
  const seg = (value, on, ...kids) => el("button", { type: "button", class: "seg" + (on ? " on" : ""), on: { click: () => choose(value) } }, ...kids);
  if (p.key === "theme_mode") {
    const icons = { system: "monitor", light: "sun", dark: "moon" };
    return el("div", { class: "segs" }, ...p.options.map(([v, t]) => seg(v, prefs.theme_mode === v, icon(icons[v]), t)));
  }
  return null;
}

$("#prefs-btn").addEventListener("click", () => togglePrefs());
