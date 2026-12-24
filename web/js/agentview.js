/* =====================================================================
   The agent panel as a component (web/js/agentui.js fills it).
   agentPanel() builds its parts: bar, summary, conversation, suggestions and the box to ask.
   The video's tab and the previews (Customize, Settings › Agent) come from this same
   function and are filled with fillAgentPanel(): what you see in the preview is the real panel,
   with sample data, not a look-alike copy.
   ===================================================================== */

// what every agent panel does (the video's tab and the previews in Customize and Settings):
// the agent at the start peeks out every time it comes back into view (on opening and on scrolling to the top)…
const agentIntroSeen = new IntersectionObserver((entries) => {
  for (const e of entries) {
    if (e.isIntersecting && e.intersectionRatio >= 0.6) {
      e.target.classList.remove("peek");
      void e.target.offsetWidth;  // restarts the animation
      e.target.classList.add("peek");
    } else if (!e.isIntersecting) {
      e.target.classList.remove("peek", "dormant");  // on scrolling up again, it peeks out again
    }
  }
}, { threshold: [0, 0.6] });
// …and when tapped, it gives a little hop and two hearts come out, with whatever face it has (asleep, thinking…):
// in the bar, at the start and in its answers
function agentBoop(e) {
  const star = e.target.closest(".agent-star");
  if (!star) return;
  clearTimeout(star._joy);
  star.classList.remove("joy");
  void star.getBoundingClientRect();  // restarts the animation if tapped repeatedly
  star.classList.add("joy");
  star._joy = setTimeout(() => star.classList.remove("joy"), 1400);
}

function agentPanel() {
  const bar = el("div", { class: "ag-bar" });
  const summary = el("div", { class: "summary" });
  const msgs = el("ol", { class: "ag-msgs" });
  // at the very top, the agent: hidden behind an edge, it peeks out on opening the chat and on scrolling up again (agentui.js)
  const intro = el("div", { class: "ag-intro" }, el("div", { class: "ag-peek" }), el("strong", { class: "ag-intro-name" }));
  const scroll = el("div", { class: "ag-scroll" }, intro, summary, msgs);
  const suggest = el("div", { class: "ag-suggest" });
  const input = el("textarea", { class: "area", rows: "1", maxlength: "2000", placeholder: t("Ask about this video"),
    "aria-label": t("Question") });
  // dictation: only where the browser allows recording (this computer, or a secure connection)
  const mic = el("button", { class: "ic ag-mic", type: "button", "aria-label": t("Dictate"), title: t("Dictate"),
    hidden: !(navigator.mediaDevices?.getUserMedia && window.MediaRecorder) || null }, icon("mic"));
  const sendBtn = el("button", { class: "ic", type: "submit", "aria-label": t("Ask"), title: t("Ask (Enter)") }, icon("up"));
  const form = el("form", { class: "ag-compose" }, input, mic, sendBtn);
  const root = el("div", { class: "agent" }, bar, scroll, suggest, form);
  agentIntroSeen.observe(intro);
  root.addEventListener("click", agentBoop);
  return { root, bar, scroll, intro, summary, msgs, suggest, form, input, mic, send: sendBtn };
}

// the video's tab: the same panel, with the ids the rest of the app uses
(() => {
  const P = agentPanel();
  const ids = { bar: "ag-bar", scroll: "ag-scroll", intro: "ag-intro", summary: "ag-summary", msgs: "ag-msgs", suggest: "ag-suggest",
    form: "ag-form", input: "ag-input", mic: "ag-mic", send: "ag-send" };
  for (const [k, id] of Object.entries(ids)) P[k].id = id;
  $("#summary").replaceChildren(...P.root.children);
  $("#summary").addEventListener("click", agentBoop);
})();
