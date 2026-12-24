"use strict";
// The people of each video (name and voice) and the library's glossary.
// Shares the global scope with app.js (loaded right after it).

/* ------------------------------------------------------------ people of the video */
const escapeHtml = (t) => String(t).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
// color of person n (1, 2…, in order of appearance): the same in the transcript and in People
function whoClass(n) { return `who-${(n - 1) % 5}`; }
function personName(spk, n) { return state.people.names[String(spk)] || `P${n}`; }

// Each person's name and the voice they use in Spanish (their own cloned one or another person's)
function renderPeople() {
  updateSideTabs();
  const box = $("#people");
  if (box.hidden) return;
  const order = new Map(), count = new Map();
  for (const s of state.segments) {
    if (s.speaker == null) continue;
    if (!order.has(s.speaker)) order.set(s.speaker, order.size + 1);
    count.set(s.speaker, (count.get(s.speaker) || 0) + 1);
  }
  if (box.contains(document.activeElement)) return;  // don't redraw while a name is being typed
  const refs = state.people.refs || {};
  const saved = state.peopleSaved || [];
  const savedUrl = (v) => v?.startsWith("p:") ? saved.find((p) => p.id === v.slice(2))?.url : null;
  const names = el("datalist", { id: "people-names" }, ...saved.map((p) => el("option", { value: p.name })));
  const vname = typeof currentVault === "function" ? (vaultById(state.videoVault) || currentVault()).name : t("the library");
  const rows = [...order].map(([spk, n]) => {
    const key = String(spk);
    const name = el("input", { class: "input", type: "text", maxlength: 60, placeholder: t("Person {n}", { n }), list: "people-names",
      value: state.people.names[key] || "", "aria-label": t("Name of person {n}", { n }) });
    name.addEventListener("change", () => send({ type: "people_set", video: state.videoId, spk: key, name: name.value }));
    name.addEventListener("keydown", (e) => { if (e.key === "Enter") name.blur(); });
    const voice = el("select", { class: "select", "aria-label": t("Voice in {lang}", { lang: langName(targetLang()) }) },
      el("option", { value: "", text: refs[key] ? t("Their own voice") : t("Their voice (no reference yet)") }),
      ...[...order].filter(([o]) => o !== spk && refs[String(o)])
        .map(([o, m]) => el("option", { value: String(o), text: t("{name}'s voice", { name: personName(o, m) }) })),
      saved.length ? el("optgroup", { label: t("Saved in “{name}”", { name: vname }) },
        ...saved.map((p) => el("option", { value: `p:${p.id}`, text: t("{name}'s voice", { name: p.name }) }))) : null);
    voice.value = state.people.voices[key] || "";
    voice.addEventListener("change", () => send({ type: "people_set", video: state.videoId, spk: key, voice: voice.value }));
    const used = state.people.voices[key] || key;
    const usedUrl = savedUrl(used) || refs[used];
    const listen = usedUrl ? previewBtn(usedUrl, t("Listen to the reference voice")) : null;
    // save this person (name and voice) to use them in other videos of the library
    const nm = (state.people.names[key] || "").trim();
    const same = saved.find((p) => p.name.toLowerCase() === nm.toLowerCase() && nm);
    const keep = refs[key] ? btn(same ? t("Update voice") : t("Save"), { icon: "bookmark", size: "xs", variant: "ghost", cls: "owner-only",
      title: t("Save their name and voice in “{name}”", { name: vname }),
      onClick: () => send({ type: "people_save", video: state.videoId, spk: key, name: nm || t("Person {n}", { n }), id: same?.id || "" }) }) : null;
    return el("div", { class: "person" },
      el("span", { class: `chip who ${whoClass(n)}`, text: `P${n}` }),
      el("div", { class: "pfields" }, name, voice),
      el("div", { class: "pmeta" }, el("small", { text: count.get(spk) === 1 ? t("1 phrase") : t("{n} phrases", { n: count.get(spk) }) }),
        el("span", { class: "pacts" }, keep, listen)));
  });
  // the ones saved in the library (to listen to them or forget them)
  const kept = saved.length ? el("div", { class: "people-saved" },
    el("h4", { text: t("Saved in “{name}”", { name: vname }) }),
    ...saved.map((p) => el("div", { class: "psaved" },
      el("span", { text: p.name }),
      el("span", { class: "pacts" },
        previewBtn(p.url, t("Listen to this voice")),
        btn(t("Forget"), { icon: "x", size: "xs", variant: "ghost", cls: "owner-only", onClick: async () => {
          if (await confirmDlg(t("Forget {name}?", { name: p.name }), t("Videos that use this voice will get each person's original voice back when they're processed again."), t("Forget"))) {
            send({ type: "people_forget", id: p.id, vault: state.videoVault });
          }
        } }))))) : null;
  box.replaceChildren(names, ...rows, kept || "");
  if (typeof can === "function" && !can("owner")) {
    for (const x of box.querySelectorAll("input, select")) x.disabled = true;
  }
}

/* ------------------------------------------------------------ glossary */
const GLOSSARY_BLOCK = el("div", { class: "pref glossary", id: "pref-glossary" },
  el("span", { class: "pref-label", text: t("Terms") }), el("div", { class: "pref-ctl" }));
i18nTrack(GLOSSARY_BLOCK);  // when the language changes, its texts change too (i18n.js)
const glossary = { entries: [], dirty: false };

function glossaryUpdate(entries) {
  glossary.entries = entries || [];
  if (!glossary.dirty) renderGlossary(glossary.entries);
}
function renderGlossary(entries) {
  const ctl = GLOSSARY_BLOCK.querySelector(".pref-ctl");
  const rows = el("div", { class: "grows" });
  const addRow = (e = { src: "", dst: "" }) => {
    const src = el("input", { class: "input", type: "text", maxlength: 120, placeholder: t("As in the original"), value: e.src });
    const dst = el("input", { class: "input", type: "text", maxlength: 120, placeholder: t("Untranslated"), value: e.dst });
    const row = el("div", { class: "grow" }, src, el("span", { class: "arrow", text: "→" }), dst,
      btn(t("Remove"), { icon: "x", size: "xs", variant: "ghost", onClick: () => { row.remove(); glossary.dirty = true; } }));
    for (const i of [src, dst]) i.addEventListener("input", () => { glossary.dirty = true; });
    rows.append(row);
    return src;
  };
  for (const e of entries) addRow(e);
  if (!entries.length) addRow();
  const save = btn(t("Save glossary"), { icon: "check", variant: "dark", onClick: () => {
    const items = [...rows.querySelectorAll(".grow")].map((r) => {
      const [a, b] = r.querySelectorAll("input");
      return { src: a.value.trim(), dst: b.value.trim() };
    }).filter((x) => x.src);
    glossary.dirty = false;
    send({ type: "glossary_set", entries: items });
    toast(t("Glossary saved. The affected phrases will be translated again."), "ok");
  } });
  ctl.replaceChildren(rows, el("div", { class: "acts" },
    btn(t("Add term"), { icon: "plus", onClick: () => addRow().focus() }), save),
    el("small", { class: "label", text: t("If the translation is left empty, the term stays as in the original (names, brands, acronyms).") }));
}
renderGlossary([]);
