/* =====================================================================
   Summary of the open video (the side panel's «Summary» tab)
   What it was about and its key points, each with its minute (click: jumps
   there). The server does it (vt/summaries.py): «Summarize» requests it and the progress
   arrives as summary_state; the result, as summary.
   ===================================================================== */

state.summary = null;       // {overview, points: [{t, text}], model, created} of the open video
state.summaryJob = null;    // {state: "queued"|"downloading"|"summarizing"|"error", pct, error}

const SUMMARY_STEP = { "queued": t("Queued"), downloading: t("Downloading the model"), summarizing: t("Summarizing") };
i18nTrack(SUMMARY_STEP);  // when the language changes, its texts change too (i18n.js)

function summaryReady() {
  // the full transcript is summarized: while transcribing, not yet
  const p = lib.videos[state.videoId]?.progress;
  return state.segments.length > 0 && (!p || p.asr >= 0.99);
}

function requestSummary(force = false) {
  if (!state.videoId) return;
  state.summaryJob = { state: "queued", pct: 0, error: "" };
  send({ type: "summarize", video: state.videoId, force });
  renderSummary();
}

function summaryText() {
  const s = state.summary;
  if (!s) return "";
  const out = [s.overview, ""];
  if (s.takeaways?.length) out.push(t("Key ideas"), ...s.takeaways.map((x) => `- ${x}`), "");
  if (s.chapters?.length) for (const ch of s.chapters) out.push(`[${fmtDur(ch.t)}] ${ch.title}`, ...ch.points.map((p) => `  [${fmtDur(p.t)}] ${p.text}`), "");
  else out.push(...s.points.map((p) => `[${fmtDur(p.t)}] ${p.text}`), "");
  if (s.terms?.length) out.push(t("Key concepts"), ...s.terms.map((x) => `- ${x.term}: ${x.meaning}`), "");
  if (s.resources?.length) out.push(t("Resources"), ...s.resources.map((r) => `[${fmtDur(r.t)}] ${r.text}`));
  return out.join("\n").trim();
}

function renderSummary() {
  // the summary is a card at the start of the conversation with the agent (web/js/agentui.js)
  const box = $("#ag-summary");
  if ($("#summary").hidden) return;
  const job = state.summaryJob;
  const s = state.summary;
  const can = canImport();
  if (job && job.state !== "error") {
    const label = `${SUMMARY_STEP[job.state] || t("Summarizing")}${job.state === "queued" ? "" : ` ${job.pct || 0} %`}`;
    box.replaceChildren(el("div", { class: "sum-card busy" }, el("div", { class: "sum-title" }, icon("lines"), label),
      el("div", { class: "sum-row" },
        el("p", { class: "sum-note", text: job.state === "downloading" ? t("Only the first time. After that it works offline.")
          : t("You can keep watching the video.") }),
        can ? btn(t("Cancel"), { icon: "x", variant: "ghost", onClick: () => send({ type: "summary_cancel", video: state.videoId }) }) : null)));
    return;
  }
  if (!s || s.empty) {
    const err = job?.state === "error" ? job.error : "";
    box.replaceChildren(...(err ? [el("div", { class: "sum-card" }, el("div", { class: "sum-title" }, icon("lines"), t("Couldn't summarize")),
      el("div", { class: "sum-row" }, el("p", { class: "sum-note", text: err }),
        can ? btn(t("Try again"), { icon: "reload", variant: "ghost", onClick: () => requestSummary(true) }) : null))] : []));
    return;
  }
  const card = summaryCard(s, box.dataset.closed !== String(s.created));
  card.addEventListener("toggle", () => { box.dataset.closed = card.open ? "" : String(s.created); });
  box.replaceChildren(card);
  box.dataset.shown = String(s.created);
  markSummaryPoint(true);
}

// the summary card (the video's and the one in the agent's previews, with a sample summary)
function summaryCard(s, open = true) {
  return el("details", { class: "sum-card", open: open ? "" : null },
    el("summary", { class: "sum-title" }, icon("lines"), t("Video summary"), icon("chevron")), ...summaryParts(s));
}

// the card's content (also the Settings › Agent preview, with a sample summary)
function summaryParts(s) {
  // version 2 (vt/digest.py): overview, ideas, chapters, concepts and resources; version 1 had only points
  const parts = [el("div", { class: "sum-overview" }, ...s.overview.split(/\n+/).filter(Boolean).map((x) => el("p", { text: x })))];
  if (s.takeaways?.length) {
    parts.push(el("div", { class: "sum-block" }, el("h4", { text: t("Key ideas") }),
      el("ul", { class: "sum-take" }, ...s.takeaways.map((x) => el("li", { text: x })))));
  }
  const point = (p) => el("li", { "data-t": p.t, title: t("Watch from here") }, el("time", { text: fmtDur(p.t) }), el("p", { text: p.text }));
  if (s.chapters?.length) {
    parts.push(el("div", { class: "sum-block" }, el("h4", { text: t("Chapters") }), ...s.chapters.map((ch) =>
      el("div", { class: "sum-chapter" },
        el("button", { type: "button", class: "sum-ch-title", "data-t": ch.t, title: t("Watch from here") },
          el("time", { text: fmtDur(ch.t) }), el("span", { text: ch.title })),
        el("ol", { class: "sum-points" }, ...ch.points.map(point))))));
  } else {
    parts.push(el("ol", { class: "sum-points" }, ...s.points.map(point)));
  }
  if (s.terms?.length) {
    parts.push(el("div", { class: "sum-block" }, el("h4", { text: t("Key concepts") }),
      el("dl", { class: "sum-terms" }, ...s.terms.flatMap((x) => [
        el("dt", {}, el("button", { type: "button", class: "ag-ts", "data-t": x.t, title: t("Go to this moment") }, fmtDur(x.t)), x.term),
        el("dd", { text: x.meaning })]))));
  }
  if (s.resources?.length) {
    parts.push(el("div", { class: "sum-block" }, el("h4", { text: t("Video resources") }), ...s.resources.map((r) => {
      const code = r.kind === "code" || r.kind === "command";
      const body = code ? el("pre", { class: "codeblk" }) : el("p", { class: "sum-res-text", text: r.text });
      if (code) body.append(highlight(r.text));
      return el("div", { class: "sum-res" }, el("button", { type: "button", class: "ag-ts", "data-t": r.t, title: t("Go to this moment") }, fmtDur(r.t)), body);
    })));
  }
  return parts;
}

// the point being watched, marked like the transcript sentence
function markSummaryPoint(force = false) {
  const box = $("#ag-summary");
  if ($("#summary").hidden || !state.summary) return;
  const t = vEn.currentTime || 0;
  const items = box.querySelectorAll(".sum-points li");
  let now = null;
  for (const li of items) if (+li.dataset.t <= t + 0.5) now = li;
  if (!force && now === box._now) return;
  box._now = now;
  for (const li of items) li.classList.toggle("active", li === now);
}
vEn.addEventListener("timeupdate", () => markSummaryPoint());

$("#ag-summary").addEventListener("click", (e) => {
  const li = e.target.closest(".sum-points li[data-t], .sum-ch-title[data-t], .ag-ts[data-t]");
  if (li) vEn.currentTime = +li.dataset.t;
});

// from the server: the open video's summary (on opening it, on finishing or from another tab)
function summaryFromTranscript(m) {
  state.summary = m.summary || null;
  if ("summary_state" in m) state.summaryJob = m.summary_state || null;
  renderSummary();
  renderTimeline();  // the chapters on the seek line (web/js/comments.js)
}
function summaryUpdate(m) {
  if (m.type === "summary") {
    state.summary = m.summary;
    state.summaryJob = null;
    renderSummary();
    renderTimeline();  // arrived while watching: the chapters appear on the line without reloading
    toast(t("Summary ready"), "ok", $("#summary").hidden ? { label: t("View@@action"), onClick: () => setSideTab("summary") } : undefined);
    return;
  }
  const before = state.summaryJob;
  state.summaryJob = m.state || null;
  if (m.state?.state === "error" && before?.state !== "error") toast(m.state.error);
  renderSummary();
}
