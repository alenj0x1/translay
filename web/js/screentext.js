/* =====================================================================
   On-screen text (vt/screentext.py): what is written in the video (titles, signs, slides,
   code comments), translated and placed on top in the same spot, with the original background and
   text colors. Code, commands and links arrive without a translation: they aren't covered.

   One layer on each screen (the original's in the expanded view, the Spanish one in the split view),
   placed over the actual image of the video (without the black bars of object-fit: contain).
   ===================================================================== */

const screenText = { items: [], shown: new Map() };  // id → drawn elements (one per layer)
const stLayers = () => document.querySelectorAll(".st-layer");

function screenTextLoad(data) {
  // everything read (also code, commands and links, which aren't translated): to tap it on the video
  screenText.all = (data?.items || []).filter((it) => it.box && it.kind !== "noise" && it.kind !== "ui");
  screenText.items = (data?.items || []).filter((it) => it.translation);
  screenText.items.sort((a, b) => a.start - b.start);
  for (const layer of stLayers()) layer.replaceChildren();
  screenText.shown.clear();
  setElements(data?.elements || []);
  renderScreenText();
}

function screenTextAdd(m) {
  if (m.elements) setElements(m.elements);
  screenText.all = (screenText.all || []).concat((m.items || []).filter((it) => it.box && it.kind !== "noise" && it.kind !== "ui"));
  const add = (m.items || []).filter((it) => it.translation);
  if (!add.length) { renderHits(); return; }
  screenText.items.push(...add);
  screenText.items.sort((a, b) => a.start - b.start);
  renderScreenText();
}

/* ------------------------------------------------------------ elements of the video in the transcript
   What is handy to have from what is written on screen (vt/videocontext.py): code, commands,
   links, emails, accounts and code comments, in their place among the sentences. */
const ELEMENT_LABEL = { code: t("Code"), command: t("Command"), link: t("Link"), email: t("Email"), handle: t("Account"),
  comment: t("Code comment") };
i18nTrack(ELEMENT_LABEL);  // when the language changes, its texts change too (i18n.js)
const ELEMENT_ICON = { code: "code", command: "terminal", link: "link", email: "link", handle: "user", comment: "comment" };

function setElements(list) {
  const sig = list.map((e) => `${e.id}:${e.text.length}`).join(",");
  if (sig === state.elementsSig) return;
  state.elements = list;
  state.elementsSig = sig;
  if (typeof renderTranscript === "function" && state.videoId) renderTranscript();
}

function elementItem(e) {
  const li = el("li", { class: `el-row k-${e.kind}`, "data-start": e.start, "data-end": e.end ?? e.start + 4, "data-el": e.id });
  const block = e.kind === "code" || e.kind === "command";
  // code, commands and comments with the colors of the Settings theme (web/js/codetheme.js)
  const colored = block || e.kind === "comment";
  const body = colored ? el("pre", { class: "codeblk" }) : el("p", {}, e.text);
  // a comment carries its translation in the same block, below: it reads like the video's code
  if (colored) body.append(highlight(e.kind === "comment" && e.translation ? `${e.text}\n${e.translation}` : e.text));
  const copy = el("button", { type: "button", class: "ic sm el-copy", title: t("Copy"), "aria-label": t("Copy") }, icon("copy"));
  li.append(el("div", { class: "el-head" },
    el("time", {}, fmt(e.start)), el("span", { class: "el-kind" }, icon(ELEMENT_ICON[e.kind] || "code"), ELEMENT_LABEL[e.kind] || ""), copy),
  body);
  return li;
}

function elementsText() {
  return (state.elements || []).map((e) => `[${fmt(e.start)}] ${ELEMENT_LABEL[e.kind]}:\n${e.text}`).join("\n\n");
}

document.addEventListener("click", (ev) => {
  const b = ev.target.closest("#transcript .el-copy");
  if (!b) return;
  ev.stopPropagation();
  const e = (state.elements || []).find((x) => String(x.id) === b.closest("li").dataset.el);
  if (e) copyText(e.text, ELEMENT_LABEL[e.kind] || t("Text"));
}, true);

// the image inside the <video> element (object-fit: contain leaves bars at the sides or on top)
function videoRect(v) {
  const W = v.clientWidth, H = v.clientHeight;
  const vw = v.videoWidth, vh = v.videoHeight;
  if (!W || !H || !vw || !vh) return null;
  const s = Math.min(W / vw, H / vh);
  const w = vw * s, h = vh * s;
  return { left: (W - w) / 2, top: (H - h) / 2, width: w, height: h };
}

// the text fits its box: it shrinks until it fits (it doesn't overflow or get cut)
function fitText(el) {
  let size = parseFloat(el.style.fontSize);
  for (let i = 0; i < 12 && size > 7 && (el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1); i++) {
    size *= 0.9;
    el.style.fontSize = size + "px";
  }
}

function placeItem(el, it, rect) {
  const [x, y, w, h] = it.box;
  // a bit bigger than the original: it also covers the antialiased edge of the letters
  const pad = Math.max(2, rect.height * 0.004);
  let left = rect.left + x * rect.width - pad, width = w * rect.width + 2 * pad;
  el.style.top = rect.top + y * rect.height - pad + "px";
  el.style.height = h * rect.height + 2 * pad + "px";
  el.style.fontSize = (h * rect.height / (it.lines || 1)) * 0.74 + "px";
  if ((it.lines || 1) === 1) {
    // Spanish tends to be longer: the box grows (up to 1.6 times, without leaving the video) before shrinking the text
    el.style.left = left + "px";
    el.style.width = width + "px";
    el.style.whiteSpace = "nowrap";
    const need = el.scrollWidth + 1;
    el.style.whiteSpace = "";
    if (need > width) {
      let nw = Math.min(need, width * 1.6);
      if (it.align === "left") nw = Math.min(nw, rect.left + rect.width - left - 2);
      else {
        const cx = left + width / 2;
        nw = Math.min(nw, 2 * (cx - rect.left - 2), 2 * (rect.left + rect.width - 2 - cx));
        left = cx - Math.max(width, nw) / 2;
      }
      width = Math.max(width, nw);
    }
  }
  el.style.left = left + "px";
  el.style.width = width + "px";
  fitText(el);
}

function renderScreenText() {
  renderHits();
  const on = prefs.screen_text !== false && state.translates && screenText.items.length;
  document.body.classList.toggle("has-screen-text", !!on);
  if (!on) {
    for (const layer of stLayers()) layer.replaceChildren();
    screenText.shown.clear();
    return;
  }
  const t = vEn.currentTime;
  const now = new Set(screenText.items.filter((it) => it.start <= t && t < it.end).map((it) => it.id));
  for (const [id, els] of screenText.shown) {
    if (!now.has(id)) { els.forEach((e) => e.remove()); screenText.shown.delete(id); }
  }
  for (const layer of stLayers()) {
    const v = layer.parentElement.querySelector("video");
    const rect = videoRect(v);
    layer.dataset.ok = rect ? "1" : "";
    if (!rect) continue;
    for (const it of screenText.items) {
      if (!now.has(it.id)) continue;
      let els = screenText.shown.get(it.id);
      if (!els) screenText.shown.set(it.id, els = []);
      let el = els.find((e) => e.parentElement === layer);
      const key = `${rect.width}x${rect.height}`;
      if (!el) {
        el = document.createElement("div");
        el.className = "st-item" + (it.kind === "comment" ? " st-code" : "") + (it.align === "left" ? " st-left" : "");
        el.textContent = it.translation;
        el.title = it.text;  // on mouse hover: what it said in the original
        el.style.background = it.bg;
        el.style.color = it.fg;
        el._item = it;
        layer.append(el);
        els.push(el);
      }
      if (el.dataset.at !== key) {  // recomputed only if the video size changed
        el.dataset.at = key;
        el.querySelector(".sh-bar")?.remove();
        placeItem(el, it, rect);
        el.append(hitBar(it));  // after measuring: the little bar goes outside, above
      }
    }
  }
}

vEn.addEventListener("timeupdate", renderScreenText);
vEn.addEventListener("seeked", renderScreenText);
vEn.addEventListener("loadedmetadata", renderScreenText);
// the video size changes (window, expanded/split view, full screen, thumbnail)
new ResizeObserver(() => renderScreenText()).observe($("#v-en"));
new ResizeObserver(() => renderScreenText()).observe($("#v-es"));

/* ------------------------------------------------------------ tapping what is written on the video
   Over each visible text (code, command, link, comment or translated text) there is a zone: on mouse
   hover or click a little bar appears with “Copy” and “Ask Lumi”; the right click has the
   same (web/js/contextmenu.js › screenHitMenu). Clicking the zone doesn't pause the video. */
const HIT_LABEL = { ...ELEMENT_LABEL, text: t("Text") };
i18nTrack(HIT_LABEL);  // when the language changes, its texts change too (i18n.js)

function hitText(it) {
  // what gets copied: code as is; a translated text, in Spanish
  return it.kind === "text" && it.translation ? it.translation : it.text;
}

function askAgentAbout(it) {
  if (typeof setSide === "function") setSide(true);
  $('#side-tabs [data-tab="summary"]')?.click();
  const what = (HIT_LABEL[it.kind] || t("Text")).toLowerCase();
  const f = $("#ag-input");
  f.value = `${t("About this {what} shown at {time}:", { what, time: fmt(it.start) })}\n${it.text}\n\n`;
  if (typeof fitAgentInput === "function") fitAgentInput();
  f.focus();
  f.setSelectionRange(f.value.length, f.value.length);
}

// the actions: a pill stuck below the text with Copy and Ask (the agent's star as the person
// built it), separated by a thin line and with no button highlighted (chosen 2026-11-14); above if it doesn't fit below
function hitBar(it) {
  const label = HIT_LABEL[it.kind] || t("Text");
  const act = (title, kid, text, onClick) => el("button", { type: "button", title,
    on: { click: (e) => { e.stopPropagation(); onClick(); } } }, kid, text);
  const sep = () => el("i", { class: "sh-sep", "aria-hidden": "true" });
  const star = typeof starSvg === "function" ? starSvg(agentLook()) : icon("agent");
  return el("div", { class: "sh-bar" },
    act(t("Copy {what}", { what: label.toLowerCase() }), icon("copy"), t("Copy"), () => copyText(hitText(it), label)),
    ...(it.kind === "link" ? [sep(), act(t("Open the link"), icon("external"), t("Open"),
      () => window.open(/^https?:/i.test(it.text) ? it.text : `https://${it.text}`, "_blank", "noopener"))] : []),
    ...(canImport() ? [sep(), act(t("Ask the agent about this"), star, t("Ask"), () => askAgentAbout(it))] : []));
}

function renderHits() {
  const all = screenText.all || [];
  const t = vEn.currentTime;
  for (const layer of stLayers()) {
    const v = layer.parentElement.querySelector("video");
    const rect = v && videoRect(v);
    let box = layer.parentElement.querySelector(":scope > .st-hits");
    if (!box) {
      box = el("div", { class: "st-hits" });
      layer.after(box);
    }
    if (!rect || prefs.screen_text === false) { box.replaceChildren(); continue; }
    const on = prefs.screen_text !== false && state.translates;
    const now = all.filter((it) => it.start <= t && t < it.end && !(on && it.translation));
    const sig = now.map((it) => it.id).join(",") + `@${Math.round(rect.width)}x${Math.round(rect.height)}`;
    if (box.dataset.sig === sig) continue;
    box.dataset.sig = sig;
    box.replaceChildren(...now.map((it) => {
      const [x, y, w, h] = it.box;
      const hit = el("div", { class: "st-hit", "data-id": it.id, tabindex: "0",
        style: `left:${rect.left + x * rect.width}px; top:${rect.top + y * rect.height}px; width:${w * rect.width}px; height:${h * rect.height}px`,
        on: { click: (e) => { e.stopPropagation(); hit.classList.toggle("pinned"); } } }, hitBar(it));
      hit._item = it;
      return hit;
    }));
  }
}

/* the sliding frame: one per video; moving the mouse from one text to another, it moves and changes size
   (like a spotlight going from one to another); on leaving all of them it fades. It appears in place, not from afar. */
let glideHide = 0;
function glideTo(target) {
  const screen = target.closest(".screen") || target.parentElement?.parentElement;
  if (!screen) return;
  let g = screen.querySelector(":scope > .sh-glide");
  if (!g) { g = el("div", { class: "sh-glide", "aria-hidden": "true" }); screen.append(g); }
  clearTimeout(glideHide);
  const sr = screen.getBoundingClientRect(), r = target.getBoundingClientRect();
  const pad = 4;
  const pos = { left: r.left - sr.left - pad, top: r.top - sr.top - pad, width: r.width + pad * 2, height: r.height + pad * 2 };
  const fresh = !g.classList.contains("on");
  if (fresh) g.classList.add("still");  // first time: it appears right there
  for (const [k, v] of Object.entries(pos)) g.style[k] = `${v}px`;
  if (fresh) { g.getBoundingClientRect(); g.classList.remove("still"); }
  g.classList.add("on");
}
function glideOff() {
  clearTimeout(glideHide);
  glideHide = setTimeout(() => document.querySelectorAll(".sh-glide.on").forEach((g) => g.classList.remove("on")), 90);
}
// the pill appears where the mouse is (just below the pointer, or above if it doesn't fit below), always inside the
// video; on entering a text it stays there, so you can reach it without it moving
function placeBar(t, x, y) {
  const bar = t.querySelector(":scope > .sh-bar");
  const screen = t.closest(".screen");
  if (!bar || !screen) return;
  const sr = screen.getBoundingClientRect(), tr = t.getBoundingClientRect();
  const w = bar.offsetWidth || 200, h = bar.offsetHeight || 34, gap = 14, pad = 8;
  let left = Math.max(sr.left + pad, Math.min(sr.right - pad - w, x - 18));
  let top = y + gap;
  if (top + h > sr.bottom - pad) top = y - gap - h;
  top = Math.max(sr.top + pad, top);
  bar.style.left = `${left - tr.left}px`;
  bar.style.top = `${top - tr.top}px`;
}
document.addEventListener("pointerover", (e) => {
  const t = e.target.closest?.(".st-hit, .st-item");
  if (!t) return;
  glideTo(t);
  // only on entering the text (not on moving to its own pill)
  if (!e.relatedTarget || !t.contains(e.relatedTarget)) requestAnimationFrame(() => placeBar(t, e.clientX, e.clientY));
});
document.addEventListener("click", (e) => {
  const t = e.target.closest?.(".st-hit, .st-item");
  if (t && !e.target.closest(".sh-bar")) requestAnimationFrame(() => placeBar(t, e.clientX, e.clientY));
}, true);
document.addEventListener("pointerout", (e) => {
  const from = e.target.closest?.(".st-hit, .st-item");
  const to = e.relatedTarget?.closest?.(".st-hit, .st-item");
  if (from && !to) glideOff();
});
