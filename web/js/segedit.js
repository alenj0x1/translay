"use strict";
// Sentence editor (vt/session_edit.py): fix a sentence's translation right in the transcript, redo its
// voice and choose among three takes. Opens by double-clicking the translation or with right click «Edit translation»;
// owner only. Shares the global scope with app.js.
//   state.segEdit = { seg, draft, busy, takes: [{url, dur}], pick }

state.segEdit = null;
const canEditSeg = () => !!(isOwner() && state.translates && state.videoId);
const hasVoice = () => !!state.voice && state.voice !== "none";

function openSegEdit(id) {
  const s = state.segments.find((x) => x.id === id);
  if (!s || !canEditSeg()) return;
  state.editing = null;  // one box at a time (comment or translation)
  state.segEdit = { seg: id, video: state.videoId, draft: s.translation || "", busy: false, takes: [], pick: null };
  renderTranscript();
  focusSegEdit(true);
}

function closeSegEdit() {
  if (!state.segEdit) return;
  state.segEdit = null;
  renderTranscript();
}

function focusSegEdit(selectAll) {
  const ta = $("#transcript .seditor textarea");
  if (!ta) return;
  ta.focus();
  if (selectAll) ta.select();
  else ta.setSelectionRange(ta.value.length, ta.value.length);
}

// Redo voice: saves the text (if changed) and asks for three takes in the same request, so they come from the new text
function redoSegVoice() {
  const ed = state.segEdit;
  const text = ed.draft.trim();
  if (!text || ed.video !== state.videoId) return;
  ed.busy = hasVoice();
  ed.takes = [];
  ed.pick = null;
  send({ type: "seg_edit", video: state.videoId, seg: ed.seg, translation: text, takes: hasVoice() ? 3 : 0 });
  if (!hasVoice()) state.segEdit = null;  // without a voice engine only the text is saved
  renderTranscript();
}

function playTake(k) {
  const ed = state.segEdit;
  const take = ed?.takes[k];
  if (!take) return;
  ed.pick = k;
  segEditAudio.src = take.url;
  segEditAudio.play().catch(() => {});
  send({ type: "seg_take", video: state.videoId, seg: ed.seg, k });
  renderTranscript();
}
const segEditAudio = new Audio();

function segEditTakes(m) {
  const ed = state.segEdit;
  if (!ed || ed.seg !== m.id || ed.video !== state.videoId) return;
  ed.busy = false;
  ed.takes = m.items || [];
  ed.pick = ed.takes.length ? 0 : null;  // the first take already plays as the sentence's voice
  renderTranscript();
}

// The box inside the sentence row (renderTranscript appends it below the translation)
function segEditor(s) {
  const ed = state.segEdit;
  const ta = el("textarea", { class: "area", rows: 2, maxlength: 600, "aria-label": t("Translation") });
  ta.value = ed.draft;
  ta.addEventListener("input", () => { ed.draft = ta.value; });
  ta.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.preventDefault(); closeSegEdit(); }
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); redoSegVoice(); }
  });
  const takes = el("div", { class: "stakes" });
  if (ed.busy) {
    takes.append(el("span", { class: "stakes-busy", text: t("Generating takes…") }));
  } else {
    ed.takes.forEach((tk, k) => takes.append(
      el("button", { type: "button", class: "btn xs ghost take" + (ed.pick === k ? " on" : ""),
        on: { click: () => playTake(k) } }, icon("play"), t("Take {n}", { n: k + 1 }))));
  }
  const acts = el("div", { class: "cacts" },
    btn(ed.takes.length ? t("Close") : t("Cancel"), { variant: "ghost", size: "xs", onClick: closeSegEdit }),
    btn(hasVoice() ? t("Redo voice") : t("Save"), { icon: hasVoice() ? "reload" : "check", variant: "dark", size: "xs",
      disabled: ed.busy, onClick: redoSegVoice }));
  return el("div", { class: "seditor", on: { click: (e) => e.stopPropagation() } }, ta,
    ed.takes.length || ed.busy ? takes : null, acts);
}

$("#transcript").addEventListener("dblclick", (e) => {
  const li = e.target.closest("li[data-id]");
  if (!li || e.target.closest(".notes, .seditor") || !canEditSeg()) return;
  const cells = li.querySelectorAll(":scope > .cell");
  if (e.target.closest(".cell") !== cells[cells.length - 1]) return;  // the translation, not the original
  e.preventDefault();
  getSelection()?.removeAllRanges();
  openSegEdit(Number(li.dataset.id));
});
