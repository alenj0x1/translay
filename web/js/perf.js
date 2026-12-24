"use strict";
// Settings → Performance (vt/perf.py): your computer, the profile, the limits and the notices.
// Uses the globals of app.js (send, prefs, toast, PREF_BLOCKS…).

const perf = { data: null, minutes: 10, timer: null };

const PERF_HW = el("div", { class: "pref perf-pref" }, el("span", { class: "pref-label", text: t("Your computer") }), el("div", { class: "pref-ctl" }));
i18nTrack(PERF_HW);  // when the language changes, its texts change too (i18n.js)
const PERF_PROFILE = el("div", { class: "pref perf-pref" }, el("span", { class: "pref-label", text: t("Profile") }), el("div", { class: "pref-ctl" }));
i18nTrack(PERF_PROFILE);  // when the language changes, its texts change too (i18n.js)
const PERF_LIMITS = el("div", { class: "pref perf-pref" }, el("span", { class: "pref-label", text: t("Limits") }), el("div", { class: "pref-ctl" }));
i18nTrack(PERF_LIMITS);  // when the language changes, its texts change too (i18n.js)
const PERF_ALERTS = el("div", { class: "pref perf-pref" }, el("span", { class: "pref-label", text: t("Alerts") }), el("div", { class: "pref-ctl" }));
i18nTrack(PERF_ALERTS);  // when the language changes, its texts change too (i18n.js)

const gb = (mb) => (mb >= 1024 ? `${(mb / 1024).toLocaleString(LOCALE, { minimumFractionDigits: mb % 1024 ? 1 : 0, maximumFractionDigits: mb % 1024 ? 1 : 0 })} GB` : `${mb} MB`);
const STATE_ICON = { good: "check", limit: "clock", strained: "up", "very-strained": "x" };

function perfStart() {
  if (!can("owner")) return;
  send({ type: "perf_get" });
  clearInterval(perf.timer);
  // while the page is being viewed, the live notices update by themselves
  perf.timer = setInterval(() => {
    if (currentView() === "prefs" && lib.prefSec === "performance") send({ type: "perf_get" });
    else clearInterval(perf.timer);
  }, 6000);
}

function chip(ic, main, sub) {
  return el("div", { class: "hwchip" }, el("span", { class: "hwchip-ic" }, icon(ic)),
    el("div", {}, el("strong", { text: main, title: main }), sub ? el("small", { text: sub }) : null));
}

function renderPerf() {
  const d = perf.data;
  if (!d) return;
  const hw = d.hardware;
  const g = hw.gpu;
  // ---------------------------------------------------------------- computer
  PERF_HW.querySelector(".pref-ctl").replaceChildren(el("div", { class: "hwchips" },
    chip("monitor", g ? g.name.replace(/^NVIDIA (GeForce )?/, "") : t("No NVIDIA GPU"),
      g ? (g.unified ? t("{total} of unified memory · {free} free", { total: gb(g.vram_total_mb), free: gb(g.vram_free_mb || 0) })
        : t("{total} of VRAM · {free} free", { total: gb(g.vram_total_mb), free: gb(g.vram_free_mb || 0) }) + (g.temp_c ? ` · ${g.temp_c}\u00a0°C` : ""))
        : t("The CPU is used")),
    chip("library", t("{size} of RAM", { size: gb(hw.ram.total_mb || 0) }), t("{size} free now", { size: gb(hw.ram.available_mb || 0) })),
    chip("spark", hw.cpu.name.replace(/\(R\)|\(TM\)|CPU|@.*$/g, "").replace(/\s+/g, " ").trim(),
      t("{cores} cores · {threads} threads", { cores: hw.cpu.cores, threads: hw.cpu.usable_threads }))));

  // ---------------------------------------------------------------- profile
  const rec = d.profiles.find((p) => p.id === d.recommended);
  const card = (id, title, p, extra) => {
    const on = d.choice === id;
    const b = el("button", { type: "button", class: "pcard" + (on ? " on" : ""),
      on: { click: () => send({ type: "perf_set", profile: id }) } },
      el("div", { class: "pcard-head" }, el("strong", { text: title }),
        p ? el("span", { class: `pstate ${p.state}` }, icon(STATE_ICON[p.state]), p.state_label) : null),
      el("p", { text: extra || p.desc }),
      p ? el("div", { class: "pcard-facts" },
        el("span", {}, icon("clock"), p.speed ? t("{min} min of video → ~{time}", { min: perf.minutes, time: fmtMinutes(perfMinutes(d, p)) }) : "—"),
        el("span", {}, icon(p.live ? "play" : "x"), p.live ? (p.wait_s ? t("Live, starts in ~{s} s", { s: Math.ceil(p.wait_s) }) : t("Live")) : t("Queue only")),
        el("span", {}, icon(p.voice ? "speaker" : "comment"), p.voice ? t("With {lang} voice", { lang: langName(targetLang()) }) : t("Subtitles only"))) : null,
      d.active === id ? el("span", { class: "pcard-tag", text: t("In use") }) : null);
    return b;
  };
  const cards = [card("auto", t("Automatic"), rec, t("Chosen automatically for your computer. Current: “{name}”.", { name: rec.name })),
    ...d.profiles.map((p) => card(p.id, p.name, p))];
  const restart = d.wanted !== d.active
    ? el("div", { class: "perf-apply" }, el("span", { text: t("To use “{name}” Translay needs to restart (other models are loaded).", { name: d.profiles.find((p) => p.id === d.wanted).name }) }),
      btn(t("Restart now"), { icon: "reload", variant: "dark", size: "sm",
        onClick: () => send({ type: "perf_plan", profile: d.choice }) }))  // first, what needs to be downloaded (perfPlan)
    : null;
  const mins = el("select", { class: "select", "aria-label": t("Video length") },
    ...[5, 10, 30, 60, 120].map((n) => el("option", { value: n, text: t("{n} min", { n }), selected: n === perf.minutes })));
  mins.addEventListener("change", () => { perf.minutes = Number(mins.value); renderPerf(); });
  PERF_PROFILE.querySelector(".pref-ctl").replaceChildren(...[
    el("div", { class: "perf-calc" }, el("span", { text: t("Times for a video of") }), mins),
    el("div", { class: "pcards" }, ...cards), restart,
    Object.keys(d.cli || {}).length ? el("small", { class: "label", text: t("Set from the command line: {list} (takes priority over the profile).", { list: Object.entries(d.cli).map(([k, v]) => `${k} ${v}`).join(", ") }) }) : null].filter(Boolean));

  // ---------------------------------------------------------------- limits
  const limitRow = (key, title, desc, total, fmt, opts) => {
    const sel = el("select", { class: "select", "aria-label": title },
      el("option", { value: 0, text: t("No limit"), selected: !d.limits[key] }),
      ...opts.filter((n) => n && (!total || n < total)).map((n) => el("option", { value: n, text: fmt(n), selected: d.limits[key] === n })));
    sel.addEventListener("change", () => send({ type: "perf_set", [key]: Number(sel.value) }));
    return el("div", { class: "set-row" },
      el("div", { class: "set-text" }, el("strong", { text: title }), el("p", { text: desc })),
      el("div", { class: "set-ctl" }, sel));
  };
  const opt = (k) => (prefsSchema.find((p) => p.key === k)?.options || []).map(([v]) => v);
  // while the card usage is being dragged it isn't redrawn (it would let go); with the keyboard, it keeps focus
  const slider = perf.level?.querySelector(".rg");
  const focused = slider && document.activeElement === slider;
  if (!slider?.isConnected || !slider.classList.contains("drag")) PERF_LIMITS.querySelector(".pref-ctl").replaceChildren(el("div", { class: "set-rows" }, ...[
    gpuLevelRow(d),
    g ? limitRow("vram_mb", "VRAM", t("GPU memory Translay can use (total: {total}). The automatic profile picks compatible models.", { total: gb(g.vram_total_mb) }),
      g.vram_total_mb, gb, opt("limit_vram_mb")) : null,
    limitRow("ram_mb", "RAM", t("Memory limit for Translay and its voice process (total: {total}). Any excess is paged to disk.", { total: gb(hw.ram.total_mb || 0) }),
      hw.ram.total_mb, gb, opt("limit_ram_mb")),
    limitRow("threads", t("CPU threads"), t("Threads Translay can use (total: {total}). The rest stay free for other programs.", { total: hw.cpu.threads }),
      hw.cpu.threads + 1, (n) => (n === 1 ? t("1 thread") : t("{n} threads", { n })), opt("limit_threads"))].filter(Boolean)));
  if (focused) perf.level.querySelector(".rg").focus({ preventScroll: true });

  // ---------------------------------------------------------------- notices
  const al = d.alerts || [];
  PERF_ALERTS.querySelector(".pref-ctl").replaceChildren(al.length
    ? el("div", { class: "alerts" }, ...al.map((a) => el("div", { class: `alert ${a.level}` },
      icon(a.level === "bad" ? "x" : a.level === "info" ? "reload" : "clock"), el("span", { text: a.text }))))
    : el("div", { class: "alert ok" }, icon("check"), el("span", { text: d.live.tts_count
      ? t("All good. Voice takes ~{s} s per sentence.", { s: d.live.tts_p50 }) : t("All good for this computer.") })));
}

// how long a profile takes with a video of perf.minutes, according to the usage chosen for the card
function perfMinutes(d, p, level = d.gpu_level) {
  return perf.minutes / (p.speed * (level ? d.gpu_levels[level].speed : 1)) + (p.minutes_per_10 - 10 / p.speed);
}

// Graphics card usage: the slider and what each level implies, which changes while dragging
function gpuLevelRow(d) {
  if (!d.gpu_level) return null;
  const p = d.profiles.find((x) => x.id === d.active) || d.profiles[0];
  const names = { 1: t("Minimum"), 2: t("Low"), 3: t("Balanced"), 4: t("High"), 5: t("Maximum") };
  const how = {
    1: t("It pauses between steps, except for the video you're watching."),
    2: t("It works without pauses, without raising the speed."),
    3: t("It raises the speed and lowers it at {n} °C.", { n: d.gpu_levels[3].top }),
    4: t("It raises the speed and lowers it at {n} °C.", { n: d.gpu_levels[4].top }),
    5: t("It keeps the highest speed all the time."),
  };
  const bar = el("i");
  const load = el("strong"), time = el("strong"), temp = el("strong"), text = el("p", { class: "gl-how" });
  const slider = rangeRow({ ...prefsSchema.find((x) => x.key === "gpu_level"), names, onShow: (x) => {
    const g = d.gpu_levels[x];
    bar.style.width = `${g.load}%`;
    load.textContent = `~${g.load} %`;
    time.textContent = `~${fmtMinutes(perfMinutes(d, p, x))}`;
    temp.textContent = `${g.temp}–${g.peak} °C`;
    text.textContent = how[x];
  } });
  const fact = (ic, label, value, extra) => el("div", { class: "gl-fact" }, el("span", {}, icon(ic), label), value, extra);
  perf.level = el("div", { class: "set-row gpu-level" },
    el("div", { class: "set-text" }, el("strong", { text: t("Graphics card use") }), text),
    el("div", { class: "set-ctl" }, slider),
    el("div", { class: "gl-facts" },
      fact("spark", t("Capacity in use"), load, el("div", { class: "gl-bar" }, bar)),
      fact("clock", t("{n} min of video", { n: perf.minutes }), time),
      fact("sun", t("Temperature"), temp)),
    el("small", { class: "gl-note", text: t("Estimates measured on an RTX 4060. They vary with your card and its cooling.") }));
  return perf.level;
}

function fmtMinutes(m) {
  if (m < 1) return t("less than 1 min");
  if (m < 90) return `${Math.round(m)} min`;
  return `${(m / 60).toLocaleString(LOCALE, { minimumFractionDigits: 1, maximumFractionDigits: 1 })} h`;
}

// messages from the server (web/js/app.js · onMessage)
function perfUpdate(m) {
  perf.data = m;
  if (currentView() === "prefs" && lib.prefSec === "performance") renderPerf();
}
function restarting() {
  toast(t("Restarting Translay. It will be available in a few seconds."), "warn");
}

// On restarting with another profile (vt/modelset.py · plan): if it lacks models (or, in the desktop app, the
// voice engine), it says beforehand what gets downloaded and how much it weighs; and what the new profile doesn't use can be deleted.
async function perfPlan(m) {
  const needVoiceEnv = DESKTOP && m.voice_env;
  const down = m.missing_bytes + (needVoiceEnv ? m.voice_env_bytes : 0);
  if (!down && !m.unused_bytes) {
    if (await confirmDlg(t("Restart Translay?"), t("Processing in progress will resume automatically. It takes a few seconds."), t("Restart"))) {
      send({ type: "server_restart" });
    }
    return;
  }
  const dlg = $("#plan-dlg");
  $("#plan-title").textContent = t("Switch to “{name}”", { name: m.name });
  $("#plan-sub").textContent = down
    ? (m.missing.length + (needVoiceEnv ? 1 : 0) === 1
      ? t("{size} will be downloaded and Translay restarts when done. Anything in progress resumes on its own.", { size: fmtBytes(down) })
      : t("{size} will be downloaded and Translay restarts when done. Anything in progress resumes on its own.@@plural", { size: fmtBytes(down) }))
    : t("Translay restarts with this profile's models. Processing in progress will resume automatically.");
  const row = (ic, title, detail, bytes) => el("div", { class: "trow st-row" }, el("span", { class: "trow-ic" }, icon(ic)),
    el("div", { class: "vinfo" }, el("strong", { text: title }), detail ? el("small", { text: detail }) : null),
    el("div", { class: "vacts" }, el("span", { class: "st-size", text: fmtBytes(bytes) })));
  $("#plan-list").replaceChildren(...[
    needVoiceEnv ? row("speaker", t("Voice engine"), t("Installed only once, for dubbing"), m.voice_env_bytes) : null,
    ...m.missing.map((x) => row("download", x.label, x.purpose, x.bytes))].filter(Boolean));
  $("#plan-list").hidden = !down;
  $("#plan-prune-row").hidden = !m.unused_bytes;
  $("#plan-prune").checked = false;
  $("#plan-prune-text").textContent = m.unused.length === 1
    ? t("Delete the model this profile doesn't use ({size})", { size: fmtBytes(m.unused_bytes) })
    : t("Delete the {n} models this profile doesn't use ({size})", { n: m.unused.length, size: fmtBytes(m.unused_bytes) });
  $("#plan-ok").textContent = down ? t("Download and restart") : t("Restart");
  dlg.returnValue = "";
  dlg.showModal();
  await new Promise((r) => dlg.addEventListener("close", r, { once: true }));
  if (dlg.returnValue !== "ok") return;
  const prune = $("#plan-prune").checked;
  if (needVoiceEnv) {  // the desktop app installs the voice engine and reopens Translay
    send({ type: "perf_prune", on: prune });
    setTimeout(() => desktopCall("reinstall", { voice: true }), 300);
    return;
  }
  send({ type: "server_restart", prune });
}

