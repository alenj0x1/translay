"use strict";
// Access (vt/auth.py), API (vt/api.py) and webhooks (vt/webhooks.py):
//   · sign-in (the owner from another computer, or a library with a password)
//   · guest view: without what a guest can't do (body.guest / body.can-import)
//   · Settings → Access and API: password, local network, per-library access, keys and webhooks
// Uses the globals from app.js, library.js and vaults.js.

state.access = { owner: true, perms: {}, local: true };
state.admin = null;
const LIB_PATH = (location.pathname.match(/^\/b\/([a-z0-9-]+)/) || [])[1] || "";

// can this be done in the open library?  "owner" | "import"
function can(kind) {
  const a = state.access;
  if (a.owner) return true;
  if (kind === "owner") return false;
  const p = a.perms[vaults.current];
  return p === "import" || p === "write";
}
// Can this message be requested from the server? The same rule as vt/session.py › _allowed, with the lists the server
// sends (owner_only, import_only): what isn't allowed isn't even sent, so nobody sees "You don't have permission…" for
// something they didn't ask for. Import actions are measured in the open
// library (the server looks at the video's; it's the same).
function mayRequest(obj) {
  const a = state.access, t = obj?.type || "";
  if (t === "open" && obj.ephemeral) return !!(a.owner && a.local);  // live captions: the owner on this computer
  if (a.owner || !a.owner_only) return true;  // owner, or the lists aren't here yet (the server decides)
  if (a.owner_only.includes(t) || (a.owner_prefixes || []).some((p) => t.startsWith(p)) || t === "server_restart"
    || (t.startsWith("vault_") && t !== "vault_open")) return false;
  if (t === "vault_open") return !!a.perms[obj.id];
  if (a.import_only.includes(t)) return can("import");
  return true;
}
function applyCan() {
  document.body.classList.toggle("guest", !state.access.owner);
  document.body.classList.toggle("can-import", can("import"));
}

function authUpdate(m) {
  state.access = m;
  applyCan();
  const none = !m.owner && !Object.keys(m.perms || {}).length;
  $("#login-btn").hidden = m.owner || none;
  if (none) showLogin(m);
  else hideLogin();
  if (m.owner) send({ type: "admin_get" });
  else if (currentView() === "prefs") setView("library");  // Settings is owner-only
}

/* ------------------------------------------------------------ sign-in */
let loginFor = "";  // "" = owner · id = library with a password
function showLogin(m, asOwner = false) {
  const lockVault = !asOwner && m.asked && m.asked_mode === "password";
  loginFor = lockVault ? m.asked : "";
  $("#login-title").textContent = lockVault ? m.asked_name : t("Sign in");
  $("#login-sub").textContent = lockVault ? t("This library requires a password.")
    : m.owner_set ? t("Owner password.")
    : m.asked && m.asked_mode === "private" ? t("This library is private.")
    : t("To sign in from another device you need an owner password. Set it in Settings → Access & API on the computer where the app runs.");
  $("#login-form").hidden = !lockVault && !m.owner_set;
  $("#login-err").textContent = "";
  $("#login-pw").value = "";
  const pub = (m.public || []).filter((v) => v.id !== m.asked);
  $("#login-public").replaceChildren(...(pub.length ? [el("h4", { text: t("Public libraries") }),
    ...pub.map((v) => el("a", { class: "vitem", href: `/b/${v.id}` }, vaultBadge(v), el("span", { class: "vname", text: v.name })))] : []));
  $("#login-owner").hidden = !lockVault || !m.owner_set;
  $("#login-back").hidden = !(state.access.owner || Object.keys(state.access.perms || {}).length);
  document.body.classList.add("locked");
  $("#login").hidden = false;
  if (!$("#login-form").hidden) $("#login-pw").focus();
}
function hideLogin() {
  document.body.classList.remove("locked");
  $("#login").hidden = true;
}
$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const r = await fetch("/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password: $("#login-pw").value, vault: loginFor }) });
  if (r.ok) return location.reload();
  $("#login-err").textContent = t("Wrong password");
  $("#login-pw").select();
});
$("#login-owner").addEventListener("click", () => showLogin(state.access, true));
$("#login-back").addEventListener("click", hideLogin);
$("#login-btn").addEventListener("click", () => showLogin({ ...state.access, asked: null }, true));

/* ------------------------------------------------------------ utilities */
const fill = (box, ...kids) => box.replaceChildren(...kids.filter(Boolean));
function copyAccess(text, what = t("Copied")) {  // (copyText is the context menu's)
  const done = () => toast(`${what}.`, "ok");
  if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text).then(done);
  const ta = el("textarea", { style: "position:fixed;opacity:0" });
  ta.value = text;
  document.body.append(ta);
  ta.select();
  document.execCommand("copy");
  ta.remove();
  done();
}
const copyBtn = (text, label = t("Copy"), what = t("Copied")) =>
  btn(label, { icon: "copy", size: "xs", variant: "ghost", onClick: () => copyAccess(text, what) });
const segsOf = (opts, cur, pick) => el("div", { class: "segs" }, ...opts.map(([v, lbl]) =>
  el("button", { type: "button", class: "seg" + (cur === v ? " on" : ""), on: { click: () => pick(v) } }, lbl)));
const ago = (ts) => {
  if (!ts) return t("never");
  const s = Date.now() / 1000 - ts;
  return s < 90 ? t("just now") : s < 3600 ? t("{n} min ago", { n: Math.round(s / 60) })
    : s < 86400 ? t("{n} h ago", { n: Math.round(s / 3600) })
    : new Date(ts * 1000).toLocaleDateString(LOCALE, { day: "numeric", month: "short" });
};
function baseUrl() {
  const a = state.admin;
  return a && a.network && a.urls.length && ["localhost", "127.0.0.1"].includes(location.hostname) ? a.urls[0] : location.origin;
}

/* ------------------------------------------------------------ Settings → Access and API */
const accBlock = (id, label) => el("div", { class: "pref acc", id }, el("span", { class: "pref-label", text: label }), el("div", { class: "pref-ctl" }));
const ACC = {
  owner: accBlock("pref-acc-owner", t("Owner password")),
  net: accBlock("pref-acc-net", t("Access from other computers")),
  libs: accBlock("pref-acc-libs", t("Access to each library")),
  keys: accBlock("pref-acc-keys", t("API keys")),
  hooks: accBlock("pref-acc-hooks", "Webhooks"),
};
i18nTrack(ACC);  // when the language changes, its texts change too (i18n.js)
const ACC_NAV = [["owner", t("Password")], ["net", t("Other devices")], ["libs", t("Libraries")], ["keys", t("API keys")], ["hooks", "Webhooks"]];
i18nTrack(ACC_NAV);  // when the language changes, its texts change too (i18n.js)
const accDraft = { pw: {}, key: null, hook: null, newToken: null };

function adminUpdate(m) {
  state.admin = m;
  renderAdmin();
}
function renderAdmin() {
  if (!state.admin) return;
  for (const [k, fn] of [["owner", renderAccOwner], ["net", renderAccNet], ["libs", renderAccLibs], ["keys", renderAccKeys], ["hooks", renderAccHooks]]) {
    if (ACC[k].contains(document.activeElement) && document.activeElement.matches("input, textarea")) continue;  // don't erase what is being typed
    fn(ACC[k].querySelector(".pref-ctl"));
  }
}

function renderAccOwner(ctl) {
  const a = state.admin;
  const pw = el("input", { class: "input", type: "password", placeholder: a.owner_set ? t("New password") : t("Password (min. 6)"),
    autocomplete: "new-password", minlength: 6 });
  const form = el("form", { class: "inline-form", on: { submit: (e) => {
    e.preventDefault();
    if (pw.value.length < 6) return toast(t("The password must be at least 6 characters."), "warn");
    send({ type: "admin_owner_pw", password: pw.value });
    toast(t("Owner password saved"), "ok");
  } } }, pw, btn(a.owner_set ? t("Change") : t("Save"), { type: "submit", icon: "check", variant: "dark" }));
  fill(ctl, 
    el("small", { class: "label", text: a.owner_set ? t("Not asked on this computer. Asked on other devices.")
      : t("Without a password, only this computer has owner access.") }),
    form,
    el("div", { class: "acts" },
      a.owner_set ? btn(t("Remove password"), { icon: "x", variant: "ghost", onClick: async () => {
        if (await confirmDlg(t("Remove the owner password?"), t("Owner access from other devices will no longer be possible."), t("Remove"))) {
          send({ type: "admin_owner_pw", password: "" });
        }
      } }) : null,
      !state.access.local ? btn(t("Sign out"), { icon: "external", variant: "ghost", onClick: async () => {
        await fetch("/api/auth/logout", { method: "POST" });
        location.reload();
      } }) : null));
}

function renderAccNet(ctl) {
  const a = state.admin;
  fill(ctl, 
    segsOf([[true, t("Yes")], [false, t("No")]], a.network, (on) => send({ type: "admin_network", on })),
    a.network ? el("div", { class: "acc-urls" }, ...(a.urls.length ? a.urls.map((u) => el("div", { class: "acc-url" },
      el("code", { text: u }), copyBtn(u, t("Copy"), t("Address copied"))))
      : [el("small", { class: "label", text: t("No local network found.") })])) : null,
    el("small", { class: "label", text: a.network
      ? t("Computers and phones on your network can connect with this address. To reach it from the internet, use a tunnel (e.g., Cloudflare Tunnel) to port {port}.", { port: a.port })
      : t("Only this computer can open the app.") }));
}

// one row per library (chosen 2026-11-14): its pattern peeking in from the corner, the name and, on the right, the
// access in a dropdown (private, password-protected or public and, if not private, whether guests only view or
// import). Below, only when needed: the password and the link to share
const ACC_MODE_ICON = { private: "lock", password: "key", public: "globe" };
function renderAccLibs(ctl) {
  const modes = [["private", t("Private")], ["password", t("Password-protected")], ["public", t("Public")]];
  const perms = [["view", t("View only")], ["import", t("View and import")]];
  fill(ctl, el("div", { class: "acc-libs" }, ...vaults.list.map((v) => {
    const acc = v.access || { mode: "private", perm: "view" };
    const draft = accDraft.pw[v.id] || { mode: acc.mode, perm: acc.perm };
    const apply = (mode, perm, password = "") => {
      if (mode === "password" && !acc.has_pw && !password) {  // the password first
        accDraft.pw[v.id] = { mode, perm };
        return renderAccLibs(ctl);
      }
      delete accDraft.pw[v.id];
      send({ type: "admin_vault_access", id: v.id, mode, perm, password });
    };
    const pw = el("input", { class: "input", type: "password", autocomplete: "new-password",
      placeholder: acc.has_pw ? t("Change the password") : t("Library password") });
    const link = `${baseUrl()}/b/${v.id}`;
    const modeName = Object.fromEntries(modes)[draft.mode];
    const permName = draft.mode !== "private" ? Object.fromEntries(perms)[draft.perm] : "";
    const pick = btn([modeName, permName].filter(Boolean).join(" · "), { icon: ACC_MODE_ICON[draft.mode] || "lock", size: "sm", cls: "acc-pick",
      onClick: (e) => openMenu([
        ...modes.map(([k, name]) => ({ label: name, icon: ACC_MODE_ICON[k], check: draft.mode === k, onClick: () => apply(k, draft.perm) })),
        draft.mode !== "private" && "sep",
        ...(draft.mode !== "private" ? perms.map(([k, name]) => ({ label: name, check: draft.perm === k, onClick: () => apply(draft.mode, k) })) : []),
      ].filter(Boolean), e.currentTarget.getBoundingClientRect()) });
    const extra = [
      draft.mode === "password" ? el("form", { class: "inline-form", on: { submit: (e) => {
        e.preventDefault();
        if (!pw.value) return pw.focus();
        apply("password", draft.perm, pw.value);
        toast(t("Password for “{name}” saved", { name: v.name }), "ok");
      } } }, pw, btn(acc.has_pw ? t("Change") : t("Save"), { type: "submit", icon: "check" })) : null,
      draft.mode !== "private" && acc.mode === draft.mode
        ? el("div", { class: "acc-url" }, el("code", { text: link }), copyBtn(link, t("Copy link"), t("Link copied"))) : null,
    ].filter(Boolean);
    const n = v.count ?? 0;
    return el("div", { class: "acc-lib" },
      el("div", { class: "acc-lib-row" },
        vaultAscii(v, 44, 7, "corner"),
        vaultBadge(v, "md"),
        el("div", { class: "vinfo" }, el("strong", { text: v.name }), el("small", { text: n === 1 ? t("1 video") : t("{n} videos", { n }) })),
        pick),
      extra.length ? el("div", { class: "acc-lib-extra" }, ...extra) : null);
  })));
}

function renderAccKeys(ctl) {
  const a = state.admin;
  const name = el("input", { class: "input", type: "text", placeholder: t("Name (e.g. n8n, my script)"), maxlength: 60 });
  const scope = el("select", { class: "select", "data-deco": "vault" }, el("option", { value: "all", text: t("All libraries") }),
    ...vaults.list.map((v) => el("option", { value: v.id, text: v.name })));
  const d = accDraft.key ||= { perm: "read" };
  const rows = a.keys.map((k) => el("div", { class: "acc-row" },
    el("div", { class: "vinfo" }, el("strong", { text: k.name }),
      el("small", { text: `${k.scope === "all" ? t("all") : vaultById(k.scope)?.name || k.scope} · ${k.perm === "read" ? t("read") : k.perm === "write" ? t("write") : k.perm} · ${t("used {when}", { when: ago(k.used) })}` }),
      el("code", { text: k.hint })),
    btn(t("Revoke"), { icon: "trash", size: "xs", variant: "danger", onClick: async () => {
      if (await confirmDlg(t("Revoke the key “{name}”?", { name: k.name }), t("Apps and scripts that use it will stop working."), t("Revoke"))) send({ type: "admin_key_revoke", id: k.id });
    } })));
  fill(ctl, 
    accDraft.newToken ? el("div", { class: "acc-token" },
      el("small", { class: "label", text: t("Copy it now. It won't be shown again.") }),
      el("div", { class: "acc-url" }, el("code", { text: accDraft.newToken }), copyBtn(accDraft.newToken, t("Copy"), t("Key copied")),
        btn(t("Done"), { size: "xs", icon: "check", onClick: () => { accDraft.newToken = null; renderAccKeys(ctl); } }))) : null,
    rows.length ? el("div", { class: "vrows" }, ...rows) : emptyState("lock", t("No API keys"),
      t("Create one so your scripts or n8n can read the library or import videos.")),
    el("form", { class: "acc-form", on: { submit: (e) => {
      e.preventDefault();
      send({ type: "admin_key_create", name: name.value || t("Key"), scope: scope.value, perm: d.perm });
    } } }, name, scope, segsOf([["read", t("Read")], ["write", t("Write")]], d.perm, (perm) => { d.perm = perm; renderAccKeys(ctl); }),
      btn(t("Create key"), { type: "submit", icon: "plus", variant: "dark" })),
    el("small", { class: "label" }, t("Use it as {header}.", { header: "Authorization: Bearer vt_…" }), " ",
      el("a", { href: "/api.html", target: "_blank", text: t("API documentation") })));
}
function keyCreated(m) {
  accDraft.newToken = m.token;
  renderAccKeys(ACC.keys.querySelector(".pref-ctl"));
}

function renderAccHooks(ctl) {
  const a = state.admin;
  const cat = a.catalog || {};
  const rows = a.hooks.map((h) => el("div", { class: "acc-row" + (h.active ? "" : " off") },
    el("div", { class: "vinfo" },
      el("strong", { text: h.name }),
      el("small", { text: `${h.vault === "all" ? t("all libraries") : vaultById(h.vault)?.name || h.vault} · `
        + (h.events.length ? (h.events.length === 1 ? t("1 event") : t("{n} events", { n: h.events.length })) : t("all events"))
        + (h.active ? "" : ` · ${t("paused")}`) }),
      el("code", { text: h.url })),
    el("div", { class: "vacts" },
      btn(t("Test"), { size: "xs", icon: "spark", onClick: () => { send({ type: "admin_hook_test", id: h.id }); toast(t("Test webhook sent"), "ok"); } }),
      copyBtn(h.secret, t("Secret"), t("Secret copied")),
      btn(t("Edit"), { size: "xs", icon: "pencil", variant: "ghost", onClick: () => { accDraft.hook = { ...h }; renderAccHooks(ctl); } }),
      btn(t("Remove"), { size: "xs", icon: "trash", variant: "danger", onClick: async () => {
        if (await confirmDlg(t("Remove the webhook “{name}”?", { name: h.name }), "", t("Remove"))) send({ type: "admin_hook_remove", id: h.id });
      } }))));
  const log = (a.log || []).slice(0, 8);
  fill(ctl, 
    rows.length ? el("div", { class: "vrows" }, ...rows) : accDraft.hook ? null : emptyState("external", t("No webhooks"),
      t("Notify other apps when a video is imported, translated or exported.")),
    accDraft.hook ? hookForm(ctl, cat) : el("div", { class: "acts" },
      btn(t("Add webhook"), { icon: "plus", variant: "dark", onClick: () => { accDraft.hook = { events: [], vault: "all", active: true }; renderAccHooks(ctl); } })),
    log.length ? el("div", { class: "acc-log" }, el("h4", { text: t("Latest deliveries") }), ...log.map((x) => el("div", { class: "acc-logrow" + (x.ok ? "" : " bad") },
      el("span", { text: new Date(x.time * 1000).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit", second: "2-digit" }) }),
      el("span", { text: x.event }),
      el("span", { text: x.ok ? `${x.status}` : `${x.status || t("no response")}${x.attempt > 1 ? ` · ${t("attempt {n}", { n: x.attempt })}` : ""}`, title: x.error || "" })))) : null,
    el("small", { class: "label" }, t("Each notice is a signed JSON POST ({header}, HMAC with the secret).", { header: "X-VT-Signature: sha256=…" }), " ",
      el("a", { href: "/api.html#webhooks", target: "_blank", text: t("How to verify it") })));
}
function hookForm(ctl, cat) {
  const h = accDraft.hook;
  const name = el("input", { class: "input", type: "text", placeholder: t("Name"), maxlength: 60, value: h.name || "" });
  const url = el("input", { class: "input", type: "url", placeholder: "https://…", value: h.url || "", required: true });
  const scope = el("select", { class: "select", "data-deco": "vault" }, el("option", { value: "all", text: t("All libraries") }),
    ...vaults.list.map((v) => el("option", { value: v.id, text: v.name })));
  scope.value = h.vault || "all";
  const all = el("input", { class: "check", type: "checkbox", checked: !h.events.length });
  const boxes = Object.entries(cat).map(([k, t]) => {
    const c = el("input", { class: "check", type: "checkbox", value: k, checked: h.events.includes(k) });
    c.addEventListener("change", () => { all.checked = false; });
    return el("label", { class: "acc-ev" }, c, el("span", { text: t }), el("code", { text: k }));
  });
  all.addEventListener("change", () => { if (all.checked) for (const b of boxes) b.querySelector("input").checked = false; });
  const active = el("input", { class: "check", type: "checkbox", checked: h.active !== false });
  // a webhook from before 1.20 keeps receiving the old names until someone chooses to change them (vt/webhooks.py)
  const english = h.id && h.names !== "en" ? el("input", { class: "check", type: "checkbox" }) : null;
  return el("form", { class: "acc-hook", on: { submit: (e) => {
    e.preventDefault();
    const events = all.checked ? [] : boxes.map((b) => b.querySelector("input")).filter((c) => c.checked).map((c) => c.value);
    send({ type: "admin_hook_save", hook: { id: h.id, name: name.value, url: url.value, vault: scope.value, events, active: active.checked, ...(english?.checked ? { names: "en" } : {}) } });
    accDraft.hook = null;
  } } },
    el("div", { class: "acc-form" }, name, url, scope),
    el("label", { class: "acc-ev all" }, all, el("span", { text: t("All events") })),
    el("div", { class: "acc-evs" }, ...boxes),
    el("label", { class: "acc-ev all" }, active, el("span", { text: t("Active") })),
    english ? el("label", { class: "acc-ev all" }, english, el("span", { text: t("Receive event names in English") })) : null,
    el("div", { class: "acts" },
      btn(t("Save webhook"), { type: "submit", icon: "check", variant: "dark" }),
      btn(t("Cancel"), { variant: "ghost", onClick: () => { accDraft.hook = null; renderAccHooks(ctl); } })));
}
function hooksLog(m) {
  if (!state.admin) return;
  state.admin.log = m.log;
  if (!ACC.hooks.contains(document.activeElement)) renderAccHooks(ACC.hooks.querySelector(".pref-ctl"));
}
