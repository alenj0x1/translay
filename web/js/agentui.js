/* =====================================================================
   The video's agent (side tab; vt/agentsvc.py on the server).
   It chats about the open video with a local model: it knows what is said, what is seen and how far you
   are. Each [m:ss] in its answers is a button that jumps to that moment. The suggestions change with
   the video; “Generate the summary” asks for the usual summary (web/js/summary.js), which stays on top.
   It is customized in Settings › Agent: name, avatar, color and how it answers.
   ===================================================================== */

state.agent = { messages: [], suggestions: [], pending: null, status: null, video: null, power: "off", model: "" };
const AGENT_STEP = { downloading: () => t("Downloading"), loading: () => t("Loading the model"), thinking: () => t("Preparing the answer"),
  searching: () => t("Searching the video"), reading: () => t("Reading the video"), writing: () => t("Writing") };

const agentName = () => (prefs.agent_name || "").trim() || "Translay";
// how the agent is, according to its model: "sleep" off, "wake" while it is turning on (when tapping Turn on or
// asking with the model off), "" awake
let agentMoodFixed = null;  // the preview: its sample agent is always awake
function agentMood() {
  if (agentMoodFixed !== null) return agentMoodFixed;
  const a = state.agent, st = a.status?.state;
  if (["downloading", "loading"].includes(st) || (a.waking && a.power === "off")) return "wake";
  if (a.power === "off" && !a.pending) return "sleep";
  return "";
}

// the agent's character (web/js/star.js); state: "think" while it thinks, "talk" while it writes
function agentAvatar(state = "") {
  const a = el("span", { class: "ag-avatar star" }, starSvg(agentLook(), null, state));
  if (prefs.agent_color) a.style.setProperty("--ag", prefs.agent_color);
  return a;
}

// the tab carries the agent's name
function agentTabLabel() {
  const b = $('#side-tabs [data-tab="summary"]');
  if (b) b.textContent = agentName();
}

function agentOpen() {
  if (!state.videoId) return;
  if (state.agent.video !== state.videoId) {
    state.agent = { messages: [], suggestions: [], pending: null, status: null, video: state.videoId };
    renderAgent();
  }
  send({ type: "agent_open", video: state.videoId, position: vEn.currentTime || 0 });
}

/* ------------------------------------------------------------ text of the answers
   Simple Markdown, built with nodes (never innerHTML with what the model writes): paragraphs, bullets,
   numbered lists, **bold**, `code`, colored ``` blocks and [m:ss] as buttons. */
const STAMP_RE = /\[(\d{1,2}):(\d{2})(?::(\d{2}))?\]/g;

function inline(text) {
  const frag = document.createDocumentFragment();
  const re = /\*\*([^*]+)\*\*|`([^`]+)`|\[(\d{1,2}):(\d{2})(?::(\d{2}))?\]/g;
  let last = 0;
  for (const m of text.matchAll(re)) {
    frag.append(text.slice(last, m.index));
    if (m[1] != null) frag.append(el("strong", { text: m[1] }));
    else if (m[2] != null) frag.append(el("code", { class: "ag-code", text: m[2] }));
    else {
      const sec = m[5] != null ? +m[3] * 3600 + +m[4] * 60 + +m[5] : +m[3] * 60 + +m[4];
      frag.append(el("button", { type: "button", class: "ag-ts", "data-t": sec, title: t("Go to this moment") }, fmt(sec)));
    }
    last = m.index + m[0].length;
  }
  frag.append(text.slice(last));
  return frag;
}

function richText(text) {
  const box = el("div", { class: "ag-text" });
  const lines = text.replace(/\r/g, "").split("\n");
  let list = null, code = null;
  for (const line of lines) {
    if (/^\s*```/.test(line)) {
      if (code) { box.append(code); code = null; } else { code = el("pre", { class: "codeblk" }); code._t = ""; }
      continue;
    }
    if (code) { code.append(highlight((code.childNodes.length ? "\n" : "") + line)); continue; }
    const item = line.match(/^\s*(?:[-*•]|\d+[.)])\s+(.*)$/);
    if (item) {
      const ordered = /^\s*\d/.test(line);
      if (!list || list.tagName !== (ordered ? "OL" : "UL")) { list = el(ordered ? "ol" : "ul"); box.append(list); }
      list.append(el("li", {}, inline(item[1])));
      continue;
    }
    list = null;
    if (!line.trim()) continue;
    const h = line.match(/^\s*#{1,4}\s+(.*)$/);
    box.append(h ? el("p", { class: "ag-h" }, inline(h[1])) : el("p", {}, inline(line)));
  }
  if (code) box.append(code);  // being written: the block that isn't closed yet
  return box;
}

/* ------------------------------------------------------------ power
   Off: the model takes no memory (it also goes off by itself when idle, after 5 min without questions). The
   suggestions work all the same: tapping one turns it on and it answers. “Turn on” loads it and reads the
   video ahead of time, so the first question is answered right away. */
// the bar (avatar, name, state, turn on and customize); without actions, its buttons are only shown
function agentBarNodes(v) {
  const on = v.power === "on";
  const label = v.busy ? v.statusText : on ? (v.model ? t("On · {model}", { model: v.model }) : t("On")) : t("Off");
  const dot = el("i", { class: "ag-dot " + (v.busy ? "busy" : on ? "on" : "off") });
  // someone who can't turn it on (the view-only guest) doesn't see the button; in the previews it is shown
  const b = v.canPower === false ? null : el("button", { type: "button", class: "btn xs ghost ag-power", disabled: v.busy || null,
    title: on ? t("Turn off and free memory") : t("Turn on and prepare the video"),
    on: v.onPower ? { click: () => v.onPower(!on) } : {} }, icon("power"), on ? t("Turn off") : t("Turn on"));
  const custom = v.custom ? el("button", { type: "button", class: "btn xs ghost icon ag-custom", title: t("Customize the agent"),
    "aria-label": t("Customize the agent"), on: v.onCustom ? { click: v.onCustom } : {} }, icon("brush")) : null;
  return [agentAvatar(v.mood ?? (v.busy ? "think" : "")), el("span", { class: "ag-name", text: agentName() }), el("span", { class: "ag-status" }, dot, label), b, custom]
    .filter(Boolean);  // without buttons: nothing (replaceChildren wrote "null")
}

function renderAgentBar() {
  const a = state.agent;
  $("#ag-bar").replaceChildren(...agentBarNodes({
    mood: agentMood() || (a.pending || (a.status && !["done", undefined].includes(a.status.state)) ? "think" : ""),
    power: a.power, model: a.model, busy: a.power === "busy" || (a.status && !["done", undefined].includes(a.status.state)),
    statusText: agentStatusText(), canPower: canImport(), custom: isOwner(), onCustom: openAgentDlg,
    onPower: (on) => {
      if (on) { a.waking = true; renderAgent(); }  // it wakes up right away, without waiting for the server
      send({ type: "agent_power", video: state.videoId, on, position: vEn.currentTime || 0 });
    } }));
}

function agentColor(node) {
  if (prefs.agent_color) node.style.setProperty("--ag", prefs.agent_color);
  else node.style.removeProperty("--ag");
}

/* ------------------------------------------------------------ preview
   The agent panel (web/js/agentview.js) filled with a sample video: the summary with chapters,
   concepts and resources, two questions and the suggestions. It is in Customize and in Settings › Agent, next
   to the options, and changes with each one (the tone can't be shown without the model). */
const PREVIEW_SUMMARY = {
  overview: t("A short Python course: how to install a package, read a configuration file and check that everything works."),
  takeaways: [t("Install packages with pip inside a virtual environment"), t("Keep the configuration in a separate JSON file")],
  chapters: [{ t: 134, title: t("Install the package"), points: [
    { t: 134, text: t("Open the terminal and install requests with pip") },
    { t: 185, text: t("Check the installed version") }] }],
  points: [],
  terms: [{ t: 210, term: t("Virtual environment"), meaning: t("A folder with its own Python and packages, separate from the system.") }],
  resources: [{ kind: "command", text: "$ pip install requests", t: 140 }, { kind: "link", text: "https://docs.python.org/3/", t: 302 }],
};
i18nTrack(PREVIEW_SUMMARY);  // when the language changes, its texts change too (i18n.js)
const PREVIEW_MESSAGES = [
  { role: "user", content: t("At what minute does it explain how to install the package?") },
  { role: "assistant", content: t("[2:14] It explains it here: open the terminal and type `pip install requests`. Then, at [3:05], it shows how to check that it was installed.") },
  { role: "user", content: t("Which commands are used?") },
  { role: "assistant", content: t("Two, both in the terminal:\n- [2:20] `pip install requests` installs the package.\n- [3:05] `pip show requests` shows the version.\n```\n$ pip install requests\n$ pip show requests\n```") },
];
i18nTrack(PREVIEW_MESSAGES);  // when the language changes, its texts change too (i18n.js)
const PREVIEW_SUGGESTIONS = [{ q: t("What does the load function do?") }, { q: t("What do I still have left to watch?") }];
i18nTrack(PREVIEW_SUGGESTIONS);  // when the language changes, its texts change too (i18n.js)

function agentPreview() {
  const P = agentPanel();
  P.root.classList.add("ag-preview");
  P.root.setAttribute("aria-label", t("Preview"));
  P.root._panel = P;
  P.summary.append(summaryCard(PREVIEW_SUMMARY));
  fillSuggestions(P.suggest, PREVIEW_SUGGESTIONS);
  P.input.readOnly = true;
  P.input.tabIndex = -1;
  P.form.addEventListener("submit", (e) => e.preventDefault());
  fillAgentPreview(P);
  return P.root;
}

// what changes with the customization, on the same panel: it isn't rebuilt, so it doesn't scroll up on a change
function fillAgentPreview(P) {
  agentColor(P.root);
  P.bar.replaceChildren(...agentBarNodes({ power: "on", model: "", custom: true, mood: "" }));
  fillAgentIntro(P.intro, "");
  agentMoodFixed = "";
  try { fillAgentMessages(P.msgs, PREVIEW_MESSAGES, null); } finally { agentMoodFixed = null; }
}

function refreshAgentPreviews() {
  document.querySelectorAll(".ag-preview").forEach((n) => n._panel && fillAgentPreview(n._panel));
}

/* ------------------------------------------------------------ customize without leaving the video
   The same options as Settings › Agent (name, avatar, color and how it answers), with the same
   controls; each change shows instantly in the conversation. The model and where it runs, in “More settings”. */
const AGENT_DLG_KEYS = ["agent_name", "agent_avatar", "agent_color", "agent_tone"];

function renderAgentDlg() {
  const rows = AGENT_DLG_KEYS.map((k) => prefsSchema.find((p) => p.key === k)).filter(Boolean).map((p) =>
    el("div", { class: "set-row" + (p.type === "text" && p.multiline ? " wide" : "") },
      el("div", { class: "set-text" }, el("strong", { text: p.label })),
      el("div", { class: "set-ctl" }, prefControl(p))));
  $("#agent-dlg-rows").replaceChildren(...rows);
  const side = $("#agent-dlg-preview");
  if (side.firstChild) refreshAgentPreviews(); else side.append(agentPreview());  // the same one, not a new one
}

function openAgentDlg() {
  renderAgentDlg();
  const dlg = $("#agent-dlg");
  dlg.showModal();
  dlg.addEventListener("close", () => {
    document.activeElement?.blur?.();  // saves the text that was being typed
    if (dlg.returnValue === "more") { openPrefs("agent"); }
    renderAgent();
  }, { once: true });
}

// when choosing an avatar or a color, the dialog and the conversation are redrawn (the texts save themselves)
$("#agent-dlg-rows").addEventListener("click", (e) => {
  if (e.target.closest("button")) setTimeout(() => { renderAgentDlg(); renderAgent(); });
});
$("#agent-dlg-rows").addEventListener("input", (e) => {
  if (e.target.closest(".pref-text")) setTimeout(renderAgent, 800);
});

/* ------------------------------------------------------------ drawing */
function renderAgent() {
  agentTabLabel();
  const box = $("#summary");
  if (!box) return;
  agentColor(box);  // bubbles, minutes and avatar with the agent's color (the summary's too)
  if (box.hidden) return;
  const a = state.agent;
  renderAgentBar();
  const sc = $("#ag-scroll");
  const intro = $("#ag-intro");
  fillAgentIntro(intro);
  // no conversation or summary: the big agent in the center, with what it can do below
  const empty = !a.messages.length && !a.pending && !$("#ag-summary")?.childElementCount;
  const wasEmpty = sc.classList.contains("is-empty");
  const from = wasEmpty && !empty ? intro.querySelector(".agent-star")?.getBoundingClientRect() : null;
  sc.classList.toggle("is-empty", empty);
  fillAgentMessages($("#ag-msgs"), a.messages, a.pending);
  renderSuggestions();
  syncSendBtn();
  agentStickBottom(sc);
  if (from) agentFly(from, intro);
}

// scrolls to the bottom if the person didn't scroll up to read; marks the movement as the chat's, not theirs
function agentStickBottom(sc = $("#ag-scroll")) {
  if (state.agent.stick === false) return;
  sc.dataset.auto = "1";
  sc.scrollTop = sc.scrollHeight;
  requestAnimationFrame(() => { delete sc.dataset.auto; });
}

// while it writes: only the text of the current answer changes (redrawing the whole conversation with each word
// moved the scroll and didn't let you scroll up to read: it "shook")
function renderPendingText() {
  const a = state.agent;
  const li = $("#ag-msgs .ag-msg.bot.pending");
  if (!li || !a.pending) return false;
  const who = li.querySelector(".ag-who");
  li.replaceChildren(who, richText(a.pending.text), ...[...li.children].filter((x) => x.classList.contains("ag-card")));
  who.querySelector(".agent-star")?.setAttribute("class", "agent-star talk");
  agentStickBottom();
  return true;
}

// the first question: the agent flies from the center to its place in the answer; the one at the start stays put
// away until you scroll back to the top
function agentFly(from, intro) {
  const target = [...document.querySelectorAll("#ag-msgs .ag-msg.bot .ag-avatar")].pop();
  intro.classList.add("dormant");
  if (!target || !from.width || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const to = target.getBoundingClientRect();
  const ghost = el("div", { class: "ag-fly" }, starSvg(agentLook(), null, "think"));
  Object.assign(ghost.style, { left: `${from.left}px`, top: `${from.top}px`, width: `${from.width}px`, height: `${from.height}px` });
  document.body.append(ghost);
  const sc = $("#ag-scroll");
  sc.classList.add("ag-flying");  // the answer may be redrawn while it flies: it is hidden by class, not by node
  const dx = to.left - from.left, dy = to.top - from.top, k = to.width / from.width;
  ghost.animate([{ transform: "none" }, { transform: `translate(${dx}px, ${dy}px) scale(${k})` }],
    { duration: 520, easing: "cubic-bezier(.5, 0, .2, 1)", fill: "forwards" }).onfinish = () => {
    sc.classList.remove("ag-flying");
    ghost.remove();
  };
}

// the send button: stop while it answers (if nothing is typed); if something is, ask (it goes to the queue)
function syncSendBtn() {
  const a = state.agent;
  const busy = !!a.pending && !$("#ag-input").value.trim();
  const sendBtn = $("#ag-send");
  sendBtn.replaceChildren(icon(busy ? "stop" : "up"));
  sendBtn.setAttribute("aria-label", busy ? t("Stop") : t("Ask"));
  sendBtn.title = busy ? t("Stop the answer") : t("Ask (Enter)");
  sendBtn.classList.toggle("stop", busy);
  if (a.pending && !busy) sendBtn.title = t("Ask when it finishes (goes to the queue)");
}

// what the agent can do, as chips: the ones marked true leave the question started in the box
// for you to finish; the others ask when tapped
const AGENT_CAN = [
  ["clock", t("Find a moment"), t("At what minute"), true],
  ["book", t("Explain a concept"), t("Explain to me"), true],
  ["play", t("What I have left"), t("What do I still have left to watch?")],
  ["code", t("Code and commands"), t("What code and commands appear, and what is each one for?")],
  ["cap", t("Review questions"), t("Ask me 3 review questions about what I've already watched.")],
  ["globe", t("What a word means"), t("What does"), true],
];
i18nTrack(AGENT_CAN);  // when the language changes, its texts change too (i18n.js)

function agentCan(q, open) {
  if (!open) { agentAsk(q); return; }
  const f = $("#ag-input");
  f.value = q + " ";
  fitAgentInput();
  f.focus();
  f.setSelectionRange(f.value.length, f.value.length);
}

// the agent at the start of the chat: its big star and its name. It is redrawn only if its looks changed (so it
// doesn't repeat the entrance with each message)
function fillAgentIntro(box, mood = agentMood()) {
  if (!box) return;
  const key = JSON.stringify(agentLook()) + (prefs.agent_color || themeStarColor());
  box.querySelector(".ag-intro-name").textContent = agentName();
  if (box.dataset.key === key) {
    if (box.dataset.mood !== mood) {
      box.dataset.mood = mood;
      box.querySelector(".agent-star")?.setAttribute("class", ("agent-star " + mood).trim());
      // when it turns off (or wakes up) it peeks out whole again with its new gesture, also if it was put away after the
      // first question: before, it stayed hidden and only the "z"s showed
      if (box.classList.contains("dormant") || box.classList.contains("peek")) {
        box.classList.remove("dormant", "peek");
        void box.offsetWidth;
        box.classList.add("peek");
      }
    }
    return;
  }
  box.dataset.key = key;
  box.querySelector(".ag-peek").replaceChildren(starSvg(agentLook()));
  box.dataset.mood = mood;
  box.querySelector(".agent-star")?.setAttribute("class", ("agent-star " + mood).trim());
  box.classList.add("has-star");
  // it was hidden (without a star): it is observed again so it peeks out as soon as it is seen
  // (the previews are filled before entering the page: wait until they are in it)
  let tries = 0;
  const reobserve = () => {
    if (!box.isConnected) { if (++tries < 60) requestAnimationFrame(reobserve); return; }
    agentIntroSeen.unobserve(box);
    agentIntroSeen.observe(box);
  };
  requestAnimationFrame(reobserve);
}
// the conversation (with what it can do if there are no questions yet)
function fillAgentMessages(ol, messages, pending) {
  const frag = document.createDocumentFragment();
  if (!messages.length && !pending && ol.id === "ag-msgs" && !canImport()) {
    // the agent uses the GPU: asking it is for those who can import (the server denies it to the view-only guest)
    frag.append(el("li", { class: "ag-hello" }, el("p", { class: "ag-guest",
      text: t("{agent} answers whoever can import in this library. Sign in to ask it.", { agent: agentName() }) })));
  } else if (!messages.length && !pending) {
    frag.append(el("li", { class: "ag-hello" }, el("div", { class: "ag-can" }, ...AGENT_CAN.map(([ic, label, q, open]) =>
      el("button", { type: "button", class: "ag-chip", title: q, on: { click: () => agentCan(q, open) } }, icon(ic), label)))));
  }
  messages.forEach((m, i) => frag.append(agentMessage(m, i)));
  if (pending) frag.append(agentMessage({ role: "assistant", content: pending.text, pending: true, steps: pending.steps }, -1));
  if (ol.id === "ag-msgs") {
    (state.agent.queue || []).forEach((q, i) => frag.append(el("li", { class: "ag-msg user queued" },
      el("p", { text: q }),
      el("span", { class: "ag-queued" }, icon("clock"), t("Queued"),
        el("button", { type: "button", class: "ag-copy", title: t("Remove from the queue"), "aria-label": t("Remove from the queue"),
          on: { click: () => { state.agent.queue.splice(i, 1); renderAgent(); } } }, icon("x"))))));
  }
  ol.replaceChildren(frag);
}

// the time of a message (the saved ones carry t in seconds)
const msgTime = (t) => (t ? new Date(t * 1000).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" }) : "");

// copy a message: the button shows on mouse hover, next to its time
function msgTools(m) {
  return el("span", { class: "ag-tools" },
    m.t ? el("time", { text: msgTime(m.t) }) : null,
    m.content ? el("button", { type: "button", class: "ag-copy", title: t("Copy"), "aria-label": t("Copy the message"),
      on: { click: () => copyText(m.content, t("Message copied")) } }, icon("copy")) : null);
}

// while it works: each step (search, read, write) with its mark; the current one with the little dots
function agentSteps(steps) {
  if (!steps?.length) return null;
  return el("ol", { class: "ag-steps" }, ...steps.map((s, i) => el("li", { class: i === steps.length - 1 ? "now" : "done" },
    i === steps.length - 1 ? el("i", { class: "ag-dots" }, el("b"), el("b"), el("b")) : icon("check"), s)));
}

/* ------------------------------------------------------------ action cards (vt/agentintents.py) */
function agentCard(c) {
  if (!c) return null;
  if (c.type === "export") {
    const pre = el("pre", { class: "ag-card-pre", text: c.content.split("\n").slice(0, 14).join("\n") + "\n…" });
    const download = () => {
      const a = el("a", { href: URL.createObjectURL(new Blob([c.content], { type: "text/markdown" })), download: c.file || "video.md" });
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 2000);
    };
    return el("div", { class: "ag-card" },
      el("div", { class: "ag-card-head" }, icon("agent"), el("strong", { text: c.title }),
        el("small", { text: t("{n}k characters", { n: Math.round(c.content.length / 1000) || 1 }) })),
      pre,
      el("div", { class: "ag-card-acts" },
        btn(t("Copy"), { icon: "copy", size: "sm", variant: "dark", onClick: () => copyText(c.content, t("Content copied")) }),
        btn(t("Download .md"), { icon: "download", size: "sm", variant: "ghost", onClick: download })));
  }
  if (c.type === "moment") {
    return el("div", { class: "ag-card" },
      el("button", { type: "button", class: "ag-card-moment", on: { click: () => { vEn.currentTime = c.t; if (vEn.paused) togglePlay(); } } },
        el("b", { class: "ag-ts", text: fmt(c.t) }), el("span", { text: c.text || t("Go to this moment") })));
  }
  if (c.type === "alert") {
    const active = state.alerts?.[state.videoId]?.topic === c.topic;
    return el("div", { class: "ag-card" },
      el("div", { class: "ag-card-head" }, icon("bell"), el("strong", { text: t("Alert: {topic}", { topic: c.topic }) }),
        el("small", { text: c.times.length === 1 ? t("1 moment") : t("{n} moments", { n: c.times.length }) })),
      el("div", { class: "ag-card-times" }, ...c.times.map((x) => el("button", { type: "button", class: "ag-ts", title: x.text,
        on: { click: () => { vEn.currentTime = x.t; } } }, fmt(x.t)))),
      el("div", { class: "ag-card-acts" }, active
        ? btn(t("Remove alert"), { icon: "x", size: "sm", variant: "ghost", onClick: () => { setAlert(null); renderAgent(); } })
        : btn(t("Alert me again"), { icon: "bell", size: "sm", variant: "ghost", onClick: () => { setAlert(c); renderAgent(); } })));
  }
  return null;
}

/* ------------------------------------------------------------ the actions: the view carries them out */
function agentAction(a) {
  if (!a) return;
  if (a.type === "seek") { vEn.currentTime = a.t; if (vEn.paused) togglePlay(); }
  else if (a.type === "subs") {
    if (a.value === "off") { setPref("sub_es", false); setPref("sub_orig", false); }
    else { setPref("sub_es", a.value === "es"); setPref("sub_orig", a.value === "en"); }
    applySubs();
  } else if (a.type === "save") {
    const want = a.collection.toLowerCase();
    const c = lib.collections.find((x) => x.kind === "own" && x.name.toLowerCase() === want)
      || lib.collections.find((x) => x.kind === "own" && x.name.toLowerCase().includes(want));
    if (c) { if (!c.items.includes(state.videoId)) send({ type: "coll_toggle", coll: c.id, video: state.videoId, on: true }); toast(t("Saved to “{name}”", { name: c.name }), "ok"); }
    else { send({ type: "coll_create", name: a.collection, video: state.videoId }); toast(t("Collection “{name}” created with this video", { name: a.collection }), "ok"); }
  } else if (a.type === "alert") setAlert(a);
}

/* ------------------------------------------------------------ notices while you watch
   The moments are marked on the progress bar; on reaching each one a notice appears (and a system one if
   notifications are on). One per video, while the tab is open. */
state.alerts = {};
function setAlert(a) {
  if (!state.videoId) return;
  if (a) state.alerts[state.videoId] = { topic: a.topic, times: a.times, fired: new Set() };
  else delete state.alerts[state.videoId];
  drawAlerts();
}
function drawAlerts() {
  let box = $("#t-alerts");
  if (!box) { box = el("div", { class: "t-alerts", id: "t-alerts" }); $("#track")?.append(box); }
  const a = state.alerts[state.videoId];
  const d = vEn.duration || 0;
  box.replaceChildren(...(a && d ? a.times.map((x) => el("i", { style: `left: ${(x.t / d) * 100}%`, title: `${fmt(x.t)} · ${a.topic}` })) : []));
}
vEn.addEventListener("loadedmetadata", drawAlerts);
vEn.addEventListener("timeupdate", () => {
  const a = state.alerts?.[state.videoId];
  if (!a || vEn.paused) return;
  const now = vEn.currentTime;
  const hit = a.times.find((x) => !a.fired.has(x.t) && now >= x.t && now < x.t + 3);
  if (!hit) return;
  a.fired.add(hit.t);
  toast(t("Now: {topic} · {text}", { topic: a.topic, text: hit.text.slice(0, 80) }), "ok");
  if (prefs.notify && document.hidden && typeof notifyUser === "function") notifyUser(t("Now: {topic}", { topic: a.topic }), hit.text.slice(0, 120));
});

function agentMessage(m, i) {
  if (m.role === "user") return el("li", { class: "ag-msg user", "data-i": i }, el("p", {}, inline(m.content)), msgTools(m));
  const body = m.content ? richText(m.content) : !m.pending ? null : el("div", { class: "ag-text" },
    agentSteps(m.steps) || el("p", { class: "ag-wait" }, el("i", { class: "ag-dots" }, el("b"), el("b"), el("b")), agentStatusText()));
  const li = el("li", { class: "ag-msg bot" + (m.pending ? " pending" : ""), "data-i": i },
    el("div", { class: "ag-who" }, agentAvatar(m.pending ? (m.content ? "talk" : agentMood() === "wake" ? "wake" : "think") : agentMood()), el("span", { class: "ag-name", text: agentName() }), m.pending ? null : msgTools(m)),
    body, agentCard(m.card));
  if (!m.pending) {
    // completed: a green check is understood without reading; next to it, the model and how long it took
    const secs = m.stats?.total_s ?? m.s;
    const model = m.stats?.model || (m.model && m.model !== "action" ? (state.agentModels?.models.find((x) => x.key === m.model)?.name || "") : "");
    // stopped: without the check, with the stop mark (what was written up to there stays)
    li.append(el("p", { class: "ag-meta" + (m.fresh ? " fresh" : "") + (m.stopped ? " stopped" : ""), title: m.stopped ? t("Stopped") : t("Done@@finished") },
      el("span", { class: "ag-ok" }, icon(m.stopped ? "stop" : "check")),
      [m.stopped ? t("Stopped") : "", model, secs != null && secs > 0 ? `${Number(secs).toFixed(1)} s` : ""].filter(Boolean).join(" · "),
      // the last stopped one can be continued from where it was left
      m.stopped && i === state.agent.messages.length - 1 && !state.agent.pending
        ? el("button", { type: "button", class: "ag-continue", on: { click: agentContinue } }, icon("play"), t("Continue")) : null));
  }
  return li;
}

function agentStatusText() {
  const s = state.agent.status;
  if (!s || s.state === "done") return t("Thinking");
  const step = AGENT_STEP[s.state]?.() || t("Thinking");
  return s.state === "downloading" ? `${step} ${s.detail} · ${s.pct || 0} %` : s.detail && s.state === "loading" ? `${step} (${s.detail})` : step;
}

// the suggestions; without onPick they are only shown
function fillSuggestions(box, list, onPick) {
  box.replaceChildren(...list.map((s) => el("button", { type: "button", class: "ag-chip" + (s.action ? " action" : ""),
    on: onPick ? { click: () => onPick(s) } : {} }, icon(s.action === "summary" ? "lines" : "spark"), s.q)));
  box.hidden = !list.length;
}

function renderSuggestions() {
  const a = state.agent;
  // “Summarize” only for someone who can request it (the server denies it to the view-only guest)
  const list = a.pending ? [] : (a.suggestions || []).filter((s) => !(s.action === "summary" && (state.summary || state.summaryJob || !canImport())));
  fillSuggestions($("#ag-suggest"), list, (s) => (s.action === "summary" ? requestSummary() : agentAsk(s.q)));
}

/* ------------------------------------------------------------ asking */
function agentAsk(q) {
  q = (q || "").trim();
  if (!q || !state.videoId) return;
  if (state.agent.mention != null) {  // the mentioned moment goes first: "[1:23] what does it say here?"
    q = `[${fmt(state.agent.mention)}] ${q}`;
    state.agent.mention = null;
    renderMention();
  }
  if (state.agent.pending) {  // it is answering: the question waits its turn
    (state.agent.queue ||= []).push(q);
    state.agent.stick = true;
    renderAgent();
    return;
  }
  if (state.agent.power === "off") state.agent.waking = true;  // starts to wake up while the model loads
  const id = Math.random().toString(36).slice(2, 10);
  state.agent.messages.push({ role: "user", content: q, t: Date.now() / 1000 });
  state.agent.pending = { id, text: "", steps: [] };
  state.agent.stick = true;
  send({ type: "agent_ask", video: state.videoId, q, position: vEn.currentTime || 0, id });
  renderAgent();
}

// “Continue”: the stopped answer goes on from where it was left (what was written stays in view meanwhile)
function agentContinue() {
  const a = state.agent;
  const last = a.messages.at(-1);
  if (!last?.stopped || a.pending || !state.videoId) return;
  const id = Math.random().toString(36).slice(2, 10);
  a.messages.pop();
  a.pending = { id, text: last.content || "", steps: [] };
  a.stick = true;
  send({ type: "agent_continue", video: state.videoId, position: vEn.currentTime || 0, id });
  renderAgent();
}

$("#ag-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const f = $("#ag-input");
  // answering and nothing typed: the button stops; with something typed, it queues it
  if (state.agent.pending && !f.value.trim()) {  // stop: it shows instantly, even if the model takes a while to let go
    send({ type: "agent_stop", video: state.videoId });
    const p = state.agent.pending;
    const stopping = t("Stopping");
    if ((p.steps ||= []).at(-1) !== stopping) p.steps.push(stopping);
    renderAgent();
    return;
  }
  agentAsk(f.value);
  f.value = "";
  fitAgentInput();
});
$("#ag-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("#ag-form").requestSubmit(); }
});
function fitAgentInput() {
  const f = $("#ag-input");
  f.style.height = "auto";
  f.style.height = Math.min(140, f.scrollHeight) + "px";
}
$("#ag-input").addEventListener("input", () => { fitAgentInput(); syncSendBtn(); });

/* ------------------------------------------------------------ mentioning a moment
   From the right click on the progress bar: the moment stays as a pill above the box (with its X) and
   the next question is about it. */
function agentMention(t) {
  state.agent.mention = t;
  if (typeof setSide === "function") setSide(true);
  $('#side-tabs [data-tab="summary"]')?.click();
  renderMention();
  $("#ag-input").focus();
}
function renderMention() {
  const form = $("#ag-form");
  let box = form.querySelector(".ag-mention");
  const at = state.agent.mention;
  if (at == null) { box?.remove(); return; }
  if (!box) { box = el("div", { class: "ag-mention" }); form.prepend(box); }
  box.replaceChildren(el("span", { class: "ag-ts", title: t("Go to this moment"), on: { click: () => { vEn.currentTime = at; } } }, fmt(at)),
    el("small", { text: t("Question about this moment") }),
    el("button", { type: "button", class: "ag-copy", title: t("Remove"), "aria-label": t("Remove the moment"),
      on: { click: () => { state.agent.mention = null; renderMention(); } } }, icon("x")));
}

/* ------------------------------------------------------------ dictation
   The microphone records in the browser (opus) until you tap it again (or for a minute); the server
   transcribes it with Translay's Whisper and the text stays in the box, to review before asking. */
const DICTATE_MAX_MS = 60_000;
const dictation = { rec: null, chunks: [], timer: 0, id: "", busy: false };

function dictationUI() {
  const b = $("#ag-mic"), f = $("#ag-input");
  const recording = !!dictation.rec;
  b.classList.toggle("on", recording);
  b.classList.toggle("busy", dictation.busy);
  b.disabled = dictation.busy;
  b.replaceChildren(icon(recording ? "stop" : "mic"));
  b.setAttribute("aria-label", recording ? t("Stop dictating") : t("Dictate"));
  b.title = recording ? t("Stop dictating") : t("Dictate");
  f.placeholder = recording ? t("Listening…")
    : dictation.busy ? t("Transcribing…") : t("Ask about this video");
}

async function startDictation() {
  if (dictation.rec || dictation.busy || !state.videoId) return;
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  } catch {
    toast(t("Couldn't access the microphone. Check the permissions."));
    return;
  }
  const type = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/webm"].find((t) => MediaRecorder.isTypeSupported(t));
  const rec = new MediaRecorder(stream, type ? { mimeType: type, audioBitsPerSecond: 32000 } : {});
  dictation.chunks = [];
  rec.ondataavailable = (e) => { if (e.data.size) dictation.chunks.push(e.data); };
  rec.onstop = async () => {
    stream.getTracks().forEach((t) => t.stop());
    clearTimeout(dictation.timer);
    dictation.rec = null;
    const blob = new Blob(dictation.chunks, { type: rec.mimeType || "audio/webm" });
    if (blob.size < 1000) { dictationUI(); return; }  // a tap without speaking
    dictation.busy = true;
    dictation.id = Math.random().toString(36).slice(2, 10);
    dictationUI();
    const b64 = await new Promise((ok) => {
      const r = new FileReader();
      r.onload = () => ok(String(r.result).split(",")[1] || "");
      r.readAsDataURL(blob);
    });
    send({ type: "agent_dictate", video: state.videoId, audio: b64, id: dictation.id });
  };
  dictation.rec = rec;
  rec.start();
  dictation.timer = setTimeout(stopDictation, DICTATE_MAX_MS);
  dictationUI();
}

function stopDictation() {
  if (dictation.rec && dictation.rec.state !== "inactive") dictation.rec.stop();
}

function dictated(m) {
  if (m.id && m.id !== dictation.id) return;
  dictation.busy = false;
  dictationUI();
  if (m.error) { toast(m.error); return; }
  if (!m.text) { toast(t("No speech detected. Move closer to the microphone and try again.")); return; }
  const f = $("#ag-input");
  f.value = (f.value.trim() ? f.value.trimEnd() + " " : "") + m.text;
  fitAgentInput();
  f.focus();
  f.setSelectionRange(f.value.length, f.value.length);
}

$("#ag-mic").addEventListener("click", () => (dictation.rec ? stopDictation() : startDictation()));
$("#ag-scroll").addEventListener("scroll", () => {
  const sc = $("#ag-scroll");
  if (sc.dataset.auto) return;  // the chat moved it when new text arrived
  state.agent.stick = sc.scrollHeight - sc.scrollTop - sc.clientHeight < 40;  // if you scroll up to read, it doesn't pull you down
});
// scrolling up with the wheel, finger or keyboard lets go of the bottom instantly (without waiting to be 40 px away)
$("#ag-scroll").addEventListener("wheel", (e) => { if (e.deltaY < 0) state.agent.stick = false; }, { passive: true });
$("#ag-scroll").addEventListener("touchmove", () => { const sc = $("#ag-scroll"); if (sc.scrollHeight - sc.scrollTop - sc.clientHeight > 4) state.agent.stick = false; }, { passive: true });
$("#ag-scroll").addEventListener("keydown", (e) => { if (["ArrowUp", "PageUp", "Home"].includes(e.key)) state.agent.stick = false; });

$("#ag-msgs").addEventListener("click", (e) => {
  const b = e.target.closest(".ag-ts");
  if (b) { vEn.currentTime = +b.dataset.t; if (vEn.paused) togglePlay(); }
});

/* ------------------------------------------------------------ from the server */
function agentEvent(m) {
  const a = state.agent;
  if (m.type === "agent_power") {
    a.power = m.state;
    if (m.state !== "off") a.waking = false;
    if (m.model) a.model = m.model;
  } else if (m.type === "agent_chat") {
    if (m.video !== state.videoId) return;
    a.video = m.video;
    a.messages = m.messages || [];
    a.suggestions = m.suggestions || [];
    a.status = m.state;
    a.power = m.power || a.power;
    a.model = m.model || a.model;
  } else if (m.type === "agent_state") {
    a.status = m;
    // the steps of the current answer (search, read, write…), without repeating the last one
    const label = AGENT_STEP[m.state] && m.state !== "done" ? AGENT_STEP[m.state]() + (m.detail && m.state === "reading" ? ` · ${m.detail}` : "") : "";
    if (a.pending && label && a.pending.steps.at(-1) !== label) a.pending.steps.push(label);
  } else if (m.type === "agent_delta") {
    if (!a.pending) a.pending = { id: m.id, text: "" };
    a.pending.text += m.text;
    if (a.pending.text.length > m.text.length && renderPendingText()) return;  // the first word redraws everything
  } else if (m.type === "agent_done") {
    a.messages.push({ role: "assistant", content: m.text, stats: m.stats, card: m.card, t: Date.now() / 1000, fresh: true, stopped: m.stopped,
      model: m.card || m.action ? "action" : undefined });
    a.pending = null;
    a.waking = false;
    agentAction(m.action);  // what it asked to do (go to a moment, subtitles, save, notices)
    a.status = null;
    if (a.queue?.length) setTimeout(() => agentAsk(a.queue.shift()), 400);  // the next one in the queue
    else send({ type: "agent_open", video: state.videoId, position: vEn.currentTime || 0 });  // new suggestions
  } else if (m.type === "agent_dictated") {
    dictated(m);
    return;
  } else if (m.type === "agent_error") {
    a.pending = null;
    a.waking = false;
    a.status = null;
    toast(m.error);
    if (a.queue?.length) setTimeout(() => agentAsk(a.queue.shift()), 400);
  }
  renderAgent();
}

// right-click menu on a message
function agentMsgMenu(li) {
  const m = state.agent.messages[+li.dataset.i];
  if (!m) return null;
  return [
    { label: t("Copy"), icon: "copy", onClick: () => copyText(m.content, t("Text copied")) },
    m.role === "user" && canImport() && { label: t("Ask again"), icon: "reload", onClick: () => agentAsk(m.content) },
    "sep",
    { label: t("Delete the conversation"), icon: "trash", onClick: () => send({ type: "agent_clear", video: state.videoId }) },
    isOwner() && { label: t("Customize the agent…"), icon: "brush", onClick: openAgentDlg },  // the same window as the brush
  ];
}
